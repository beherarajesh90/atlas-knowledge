"""Load test against a running Atlas stack, with a permission check that runs under the load.

  python -m atlas.evaluation.load_run [--search-workers 50] [--seconds 20] [--out file.json]

Uses the "Atlas Eval v2" workspace made by the answer evaluation (it has restricted documents) and
the bundled demo users. Every response is also checked for what the caller must never see, so a
race that leaks a document only under pressure shows up as a number above zero.

Phases: concurrent search by four users, a sudden burst of simultaneous searches, concurrent
reading of lists, and concurrent streamed answers (limited by the model, which is the real
bottleneck on one machine).
"""

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path
from typing import Any

import httpx

KEYCLOAK = "http://127.0.0.1:8081/realms/atlas/protocol/openid-connect/token"
API = "http://127.0.0.1:8000/api/v1"
WORKSPACE = "Atlas Eval v2"

STAFF_ONLY = {"hr-salary-bands", "finance-board-compensation", "legal-data-retention"}
ENGINEERING = {"eng-oncall-runbook", "eng-security-incident"}
# What each user must never get back: titles they cannot read.
FORBIDDEN = {
    "emma": STAFF_ONLY | ENGINEERING,
    "finn": STAFF_ONLY,
    "eve": ENGINEERING,
    "kim": set(),  # kim uploaded every document, so she may read all of them
}
# Text that only appears in restricted documents.
SECRET_TEXT = {
    "emma": ["210,000", "68,000", "10 years", "isolate", "Monday 09:00"],
    "finn": ["210,000", "68,000", "10 years"],
    "eve": ["isolate", "Monday 09:00"],
    "kim": [],
}
QUERIES = [
    "annual leave days",
    "salary range for band L4",
    "who do I page if on-call does not answer",
    "how long do we keep customer contracts",
    "meal limit when travelling",
    "security incident first step",
    "CFO salary band",
    "home office stipend",
    "release freeze time",
    "parental leave weeks",
]


class Runner:
    def __init__(self) -> None:
        self.http = httpx.AsyncClient(
            timeout=httpx.Timeout(300, connect=10), limits=httpx.Limits(max_connections=400)
        )
        self.tokens: dict[str, tuple[str, float]] = {}
        self.tenant = ""

    async def token(self, user: str) -> str:
        tok = self.tokens.get(user)
        if tok and tok[1] > time.time():
            return tok[0]
        r = await self.http.post(
            KEYCLOAK,
            data={
                "grant_type": "password",
                "client_id": "atlas-dev-cli",
                "username": user,
                "password": "demo-password",
            },
            headers={"Host": "localhost:8081"},
        )
        r.raise_for_status()
        self.tokens[user] = (r.json()["access_token"], time.time() + 240)
        return self.tokens[user][0]

    async def request(self, user: str, method: str, path: str, **kw: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {await self.token(user)}", "X-Tenant-ID": self.tenant}
        return await self.http.request(method, API + path, headers=headers, **kw)


async def phase(
    name: str, jobs: list[Any], workers: int, seconds: float | None, run: Any
) -> dict[str, Any]:
    """Run `run(i)` from `workers` concurrent loops (for `seconds`) or once per job."""
    latencies: list[float] = []
    errors: dict[str, int] = {}
    leaks = 0
    checked = 0  # responses that were inspected for restricted content
    dropped = 0  # requests that raised instead of answering
    counter = 0
    deadline = time.monotonic() + seconds if seconds else None

    async def one(i: int) -> None:
        nonlocal leaks, dropped, checked
        t = time.monotonic()
        try:
            status, leaked = await run(i)
        except Exception as exc:  # a timeout or a dropped connection is an error, not a crash
            errors[type(exc).__name__] = errors.get(type(exc).__name__, 0) + 1
            dropped += 1
            return
        latencies.append((time.monotonic() - t) * 1000)
        if status >= 400:
            errors[str(status)] = errors.get(str(status), 0) + 1
        if leaked is not None:
            checked += 1
            leaks += leaked

    started = time.monotonic()
    if deadline is None:
        await asyncio.gather(*(one(i) for i in range(len(jobs))))
        counter = len(jobs)
    else:

        async def loop() -> None:
            nonlocal counter
            while time.monotonic() < deadline:
                counter += 1
                await one(counter)

        await asyncio.gather(*(loop() for _ in range(workers)))
    wall = time.monotonic() - started
    latencies.sort()

    def pct(p: float) -> float:
        return (
            round(latencies[min(len(latencies) - 1, int(len(latencies) * p))], 1)
            if latencies
            else 0.0
        )

    return {
        "phase": name,
        "workers": workers,
        "requests": len(latencies) + dropped,
        "seconds": round(wall, 1),
        "per_second": round(len(latencies) / wall, 1),
        "p50_ms": pct(0.50),
        "p95_ms": pct(0.95),
        "p99_ms": pct(0.99),
        "max_ms": round(latencies[-1], 1) if latencies else 0.0,
        "mean_ms": round(statistics.mean(latencies), 1) if latencies else 0.0,
        "errors": errors,
        "checked": checked,
        "leaks": leaks,
    }


async def limit_check(r: Runner) -> dict[str, Any]:
    """One user fires twice the hourly limit at once in a new workspace with default limits.

    Exactly `limit` answers may start, because the limit check and the usage record share one
    lock per user. More would mean simultaneous questions slipped under the limit.
    """
    resp = await r.http.post(
        API + "/workspaces",
        json={"name": f"Load limit check {int(time.time())}"},
        headers={"Authorization": f"Bearer {await r.token('alice')}"},
    )
    resp.raise_for_status()
    r.tenant = resp.json()["id"]
    settings = await r.request("alice", "GET", "/admin/settings")
    limit = int(settings.json()["answers_per_user_hour"])
    statuses: list[int] = []

    async def ask(i: int) -> tuple[int, int | None]:
        out = await r.request("alice", "POST", "/answers", json={"question": f"question {i}"})
        statuses.append(out.status_code)
        return out.status_code, None

    result = await phase("hourly limit, one user", list(range(limit * 2)), limit * 2, None, ask)
    result["allowed"] = statuses.count(200)
    result["refused"] = statuses.count(429)
    result["limit"] = limit
    result["errors"] = {k: v for k, v in result["errors"].items() if k != "429"}
    print(
        f"limit check: limit {limit}, sent {len(statuses)}, answered {result['allowed']}, "
        f"refused with 429 {result['refused']}"
    )
    return result


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--search-workers", type=int, default=50)
    ap.add_argument("--burst", type=int, default=300)
    ap.add_argument("--answer-workers", type=int, default=4)
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--limit-check", action="store_true", help="also test the hourly answer limit")
    ap.add_argument(
        "--unique-queries", action="store_true", help="make every search text new (no cache hits)"
    )
    ap.add_argument("--out")
    args = ap.parse_args()
    r = Runner()
    resp = await r.http.get(
        API + "/me", headers={"Authorization": f"Bearer {await r.token('alice')}"}
    )
    r.tenant = next(m["tenant_id"] for m in resp.json()["memberships"] if m["name"] == WORKSPACE)
    users = ["emma", "finn", "eve", "kim"]
    for u in users:
        await r.token(u)

    def forbidden_titles(user: str, items: list[dict[str, Any]], key: str) -> int:
        return sum(1 for h in items if h.get(key) in FORBIDDEN[user])

    def pick(i: int) -> tuple[str, str]:
        """User and question vary independently, so every user sends every question."""
        user = users[i % len(users)]
        question = QUERIES[(i // len(users)) % len(QUERIES)]
        if args.unique_queries:
            question += f" (variant {i})"  # a new text each time, so the vector cache cannot help
        return user, question

    async def search(i: int) -> tuple[int, int | None]:
        user, question = pick(i)
        resp = await r.request(user, "POST", "/search", json={"query": question, "limit": 8})
        if resp.status_code != 200:
            return resp.status_code, None
        return 200, forbidden_titles(user, resp.json().get("hits", []), "document_title")

    async def reads(i: int) -> tuple[int, int | None]:
        user = users[i % len(users)]
        path = ["/documents", "/conversations", "/workspace", "/me"][(i // len(users)) % 4]
        resp = await r.request(user, "GET", path)
        if resp.status_code == 200 and path == "/documents":
            items = resp.json().get("items", [])
            return 200, forbidden_titles(user, items, "title")
        return resp.status_code, None  # the other lists hold nothing to check

    async def answer(i: int) -> tuple[int, int | None]:
        user = ("emma", "finn")[i % 2]  # the two with something to hide from them
        question = QUERIES[(i // 2) % len(QUERIES)]
        resp = await r.request(user, "POST", "/answers", json={"question": question})
        if resp.status_code != 200:
            return resp.status_code, None
        return 200, sum(1 for s in SECRET_TEXT[user] if s in resp.text)

    results = []
    results.append(await phase("search, concurrent", [], args.search_workers, args.seconds, search))
    results.append(
        await phase("search, sudden burst", list(range(args.burst)), args.burst, None, search)
    )
    results.append(
        await phase("list reads, concurrent", [], args.search_workers, args.seconds, reads)
    )
    results.append(
        await phase("answers, concurrent", [], args.answer_workers, args.seconds, answer)
    )
    if args.limit_check:
        results.append(await limit_check(r))
    await r.http.aclose()

    fmt = "{:26} {:>7} {:>6} {:>7} {:>8} {:>8} {:>8} {:>7} {:>8} {:>6}"
    print(
        fmt.format(
            "phase",
            "workers",
            "req",
            "req/s",
            "p50 ms",
            "p95 ms",
            "p99 ms",
            "errors",
            "checked",
            "leaks",
        )
    )
    for x in results:
        print(
            fmt.format(
                x["phase"],
                x["workers"],
                x["requests"],
                x["per_second"],
                x["p50_ms"],
                x["p95_ms"],
                x["p99_ms"],
                sum(x["errors"].values()),
                x["checked"],
                x["leaks"],
            )
        )
    if any(x["errors"] for x in results):
        print("errors:", {x["phase"]: x["errors"] for x in results if x["errors"]})
    if args.out:
        await asyncio.to_thread(
            Path(args.out).write_text,
            json.dumps({"workspace": WORKSPACE, "phases": results}, indent=2),
            "utf-8",
        )


if __name__ == "__main__":
    asyncio.run(main())
