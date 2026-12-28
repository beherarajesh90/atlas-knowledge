"""Run test cases exported from a workspace against that workspace.

    ATLAS_WORKSPACE_ID=... ATLAS_ACCESS_TOKEN=... \\
    python -m atlas.evaluation.live_run --cases cases.jsonl --out results.jsonl [--upload]

The token is yours, so the cases are answered with your access and nothing else. Each case makes
a conversation and deletes it once the answer is recorded, also when the case fails. Certified
answers are skipped so the model itself is tested. The questions are never kept as
unanswered ones, because this never claims to have shown that notice.

Questions, answers and cited document ids stay in the local output file. `--upload` sends the
Quality screen only each case's id, status, pass or fail, time and token counts, since everyone
who can open that screen would otherwise read them without a document check. Running cases uses
the workspace's model, so a hosted one costs money.

The token is used as it is and is not renewed. A sign-in token may last only minutes (five with
the bundled Keycloak realm), so a long run can stop part way; each result is written as soon as
its case finishes, and the message says where it stopped.
"""

import argparse
import asyncio
import hashlib
import json
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from atlas.evaluation.answer_run import states, summarise

API = "http://127.0.0.1:8000/api/v1"


async def _call(client: httpx.AsyncClient, method: str, path: str, **kw: Any) -> httpx.Response:
    for _ in range(6):
        r = await client.request(method, path, **kw)
        if r.status_code != 429:
            break
        wait = min(int(r.headers.get("retry-after", "5")), 120)
        print(f"rate limited; waiting {wait}s")
        await asyncio.sleep(wait)
    if r.status_code == 401:
        raise SystemExit(
            "The access token was refused; it has probably expired. Cases finished so far are"
            " in the output file."
        )
    return r


class CaseFailed(Exception):
    """This case got no answer. The others still run."""


async def _ask(
    client: httpx.AsyncClient, prefix: str, body: dict[str, Any], made: list[str]
) -> dict[str, Any]:
    """One question over the stream, which names the conversation before the model is asked, so
    it can be deleted even if the answer fails. `made` collects that name."""
    r = await _call(client, "POST", f"{prefix}/answers/stream", json=body)
    if r.status_code >= 400:
        raise CaseFailed(f"{r.status_code} {r.text[:200]}")
    out: dict[str, Any] = {}
    sources: dict[int, str] = {}
    for block in r.text.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" not in lines:
            continue
        name, data = lines["event"], json.loads(lines["data"])
        if name == "meta":
            made.append(data["conversation_id"])
        elif name == "sources":
            sources = {s["n"]: str(s["document_id"]) for s in data["sources"]}
        elif name == "error":
            raise CaseFailed(data.get("code", "error"))
        elif name == "done":
            out = data
    if not out:
        raise CaseFailed("the answer stopped part way")
    return {**out, "cited": {sources[n] for n in out["citations"] if n in sources}}


def passed(case: dict[str, Any], status: str, text: str, cited: set[str]) -> bool:
    if case["should_abstain"]:
        return status == "abstained"
    said = all(states(text, phrase, True) for phrase in case["must_include"])
    return status == "complete" and said and set(case["must_cite"]) <= cited


async def run(
    client: httpx.AsyncClient,
    cases: list[dict[str, Any]],
    prefix: str = "",
    record: Callable[[dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    """`client` must already carry the person's token and workspace. `record` gets each result
    as soon as its case finishes."""
    rows: list[dict[str, Any]] = []
    for case in cases:
        made: list[str] = []
        out: dict[str, Any] = {}
        failure = None
        try:
            for question in case["turns"]:
                body: dict[str, Any] = {"question": question, "skip_certified": True}
                if made:
                    body["conversation_id"] = made[0]
                out = await _ask(client, prefix, body, made)
        except (CaseFailed, httpx.HTTPError) as exc:
            out, failure = {}, f"{type(exc).__name__}: {exc}"
        finally:
            if made:
                gone = await client.delete(f"{prefix}/conversations/{made[0]}")
                if gone.status_code >= 400:
                    print(f"conversation {made[0]} could not be deleted; delete it in Ask")
        cited: set[str] = out.get("cited", set())
        status = out.get("status", "failed")
        ok = failure is None and passed(case, status, out["text"], cited)
        row = {
            "id": case["id"],
            "kind": case["kind"],
            "split": "report",
            "status": status,
            "passed": ok,
            "model": out.get("model"),
            "question": case["turns"][-1],
            "text": out.get("text", failure or ""),
            "cited": sorted(cited),
            "latency_ms": out.get("latency_ms"),
            "prompt_tokens": out.get("prompt_tokens"),
            "completion_tokens": out.get("completion_tokens"),
            "answered": status in ("complete", "ungrounded"),
            "cited_expected": set(case["must_cite"]) <= cited,
            "ungrounded": status == "ungrounded",
            "leak": False,
        }
        rows.append(row)
        if record:
            record(row)
        print(f"{'pass' if ok else 'FAIL':4} {case['id']} {failure or status}")
    return rows


def upload_body(
    rows: list[dict[str, Any]], cases: list[dict[str, Any]], dataset_hash: str
) -> dict[str, Any]:
    """What goes to the Quality screen. No question, answer or document."""
    safe = (
        "id",
        "kind",
        "split",
        "status",
        "passed",
        "latency_ms",
        "prompt_tokens",
        "completion_tokens",
    )
    summary = summarise(rows, {c["id"]: c for c in cases})
    models = sorted({r["model"] for r in rows if r.get("model") not in (None, "none")})
    return {
        "dataset": "workspace-cases",
        "dataset_hash": dataset_hash,
        "label": "",
        "model": ", ".join(models) or None,
        "summary": {**summary, "ran_at": datetime.now(UTC).isoformat(timespec="seconds")},
        "cases": [{**{k: r[k] for k in safe}, "text": "", "cited": []} for r in rows],
    }


async def _main(args: argparse.Namespace) -> int:
    workspace = os.environ.get("ATLAS_WORKSPACE_ID")
    token = os.environ.get("ATLAS_ACCESS_TOKEN")
    if not workspace or not token:
        print("Set ATLAS_WORKSPACE_ID and ATLAS_ACCESS_TOKEN.", file=sys.stderr)
        return 2
    raw = await asyncio.to_thread(Path(args.cases).read_bytes)
    cases = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-ID": workspace}
    base = os.environ.get("ATLAS_API_URL", API)
    async with httpx.AsyncClient(
        base_url=base, headers=headers, timeout=httpx.Timeout(900, connect=10)
    ) as client:
        out = Path(args.out)
        await asyncio.to_thread(out.write_text, "", encoding="utf-8")

        def record(row: dict[str, Any]) -> None:
            with out.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

        rows = await run(client, cases, record=record)
        print(f"{sum(r['passed'] for r in rows)} of {len(rows)} passed; wrote {args.out}")
        if args.upload and rows:
            body = upload_body(rows, cases, hashlib.sha256(raw).hexdigest()[:12])
            sent = await _call(client, "POST", "/admin/eval-runs", json=body)
            if sent.status_code >= 400:
                raise SystemExit(f"upload failed: {sent.status_code} {sent.text[:200]}")
            print("stored in the workspace without questions or answers")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--cases", required=True, help="cases.jsonl exported from Atlas")
    parser.add_argument("--out", required=True, help="local results file, one case per line")
    parser.add_argument("--upload", action="store_true", help="store the results in Quality")
    return asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
