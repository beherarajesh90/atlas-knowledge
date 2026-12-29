"""Measure answer quality against a running Atlas stack, as real users would see it.

Creates (or reuses) a workspace called "Atlas Eval <dataset>", loads the dataset's documents with
the sharing rules in corpus.json, then asks every case as a user whose groups match the case.
Checks are plain string and citation checks, so a run is repeatable and does not need a second
model to judge the first one.

  python -m atlas.evaluation.answer_run --dataset evals/datasets/v2 --calibrate
      Search only. Prints how well the similarity score separates answerable from unanswerable
      questions on the calibration cases and suggests a threshold. Nothing is generated.
  python -m atlas.evaluation.answer_run --dataset evals/datasets/v2 --out evals/results/x.json
      Full run. Quote only the `report` split; `calibration` cases were used to pick settings.

Needs the Compose stack, the bundled Keycloak users (development only) and a model.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import statistics
import subprocess
import time
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from atlas.config import get_settings
from atlas.evaluation.judge import judge_rows
from atlas.rag.llm import make_llm

KEYCLOAK = "http://127.0.0.1:8081/realms/atlas/protocol/openid-connect/token"
API = "http://127.0.0.1:8000/api/v1"
PERSONAS = {"staff": "emma", "engineering": "finn", "leads": "eve"}
GROUP_MEMBERS = {
    "engineering": ["finn"],
    "finance-leads": ["eve"],
    "hr-leads": ["eve"],
    "legal": ["eve"],
}


class Stack:
    def __init__(self) -> None:
        self.http = httpx.Client(timeout=httpx.Timeout(900, connect=10))
        self.tokens: dict[str, str] = {}
        self.tenant = ""

    def token(self, user: str) -> str:
        if user not in self.tokens:
            r = self.http.post(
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
            self.tokens[user] = r.json()["access_token"]
        return self.tokens[user]

    def call(self, user: str, method: str, path: str, **kw: Any) -> Any:
        headers = {"Authorization": f"Bearer {self.token(user)}"}
        if self.tenant:
            headers["X-Tenant-ID"] = self.tenant
        refreshed = False
        for _ in range(6):
            r = self.http.request(method, API + path, headers=headers, **kw)
            if r.status_code == 401 and not refreshed:
                # A long run outlives the access token, so sign in again once.
                refreshed = True
                self.tokens.pop(user, None)
                headers["Authorization"] = f"Bearer {self.token(user)}"
                continue
            if r.status_code != 429:
                break
            wait = min(int(r.headers.get("retry-after", "5")), 120)
            print(f"rate limited; waiting {wait}s")
            time.sleep(wait)
        if r.status_code >= 400:
            raise SystemExit(f"{user} {method} {path} -> {r.status_code} {r.text[:300]}")
        return r.json() if r.content else None


def persona_for(groups: list[str]) -> str:
    if any(g in groups for g in ("finance-leads", "hr-leads", "legal")):
        return "leads"
    return "engineering" if "engineering" in groups else "staff"


def all_documents(stack: Stack) -> list[dict[str, Any]]:
    """Every document, a page at a time: a set can hold more than one page's worth."""
    items: list[dict[str, Any]] = []
    cursor = ""
    while True:
        page = stack.call("kim", "GET", f"/documents?limit=100{cursor}")
        items += page["items"]
        if not page["next_cursor"]:
            return items
        cursor = f"&cursor={page['next_cursor']}"


def setup(
    stack: Stack,
    root: Path,
    name: str,
    model: str | None = None,
    mode: str = "normal",
    retry: bool = False,
) -> None:
    corpus: dict[str, dict[str, Any]] = json.loads((root / "corpus.json").read_text("utf-8"))
    me = stack.call("alice", "GET", "/me")
    found = [m for m in me["memberships"] if m["name"] == name]
    if found:
        stack.tenant = found[0]["tenant_id"]
    else:
        stack.tenant = stack.call("alice", "POST", "/workspaces", json={"name": name})["id"]
        for user, role in (
            ("kim", "knowledge_manager"),
            ("emma", "employee"),
            ("finn", "employee"),
            ("eve", "employee"),
        ):
            stack.call(
                "alice",
                "POST",
                "/invitations",
                json={"email": f"{user}@atlas.demo", "role": role},
            )
        for user in ("kim", "emma", "finn", "eve"):
            stack.call(user, "GET", "/me")  # signing in claims the invitation
    # The evaluation asks many questions in a minute, so give this workspace room to do it.
    saved = stack.call(
        "alice",
        "PUT",
        "/admin/settings",
        json={
            "answers_per_user_hour": 5000,
            "answers_per_tenant_day": 100000,
            "answer_model": model,
            # Set either way, so a run never uses a second model that was left on.
            "retry_refusals": retry,
            **({"research_enabled": True} if mode == "research" else {}),
        },
    )
    if retry and not saved.get("strong_model"):
        raise SystemExit(
            "--retry-refusals needs ATLAS_LLM_STRONG_MODEL on the server; without it the"
            " switch does nothing and the run would be labelled as routed."
        )
    groups = {g["name"]: g["id"] for g in stack.call("alice", "GET", "/groups")}
    for group, members in GROUP_MEMBERS.items():
        if group not in groups:
            groups[group] = stack.call("alice", "POST", "/groups", json={"name": group})["id"]
        for user in members:
            uid = stack.call(user, "GET", "/me")["user_id"]
            stack.call("alice", "PUT", f"/groups/{groups[group]}/members/{uid}")
    have = {d["title"] for d in all_documents(stack)}
    superseded = {n for n, m in corpus.items() if m["status"] == "superseded"}
    uploaded: dict[str, str] = {}
    for fname in sorted(superseded) + sorted(n for n in corpus if n not in superseded):
        meta = corpus[fname]
        title = Path(fname).stem
        if meta["status"] == "superseded":
            # An old version: uploaded under the name of the file that replaced it.
            current = fname.replace("-2024", "")
            title = Path(current).stem
        if title in have and meta["status"] != "superseded":
            continue
        path = root / "corpus" / fname
        if meta["status"] == "superseded":
            if title in have:
                continue
            up = stack.call(
                "kim",
                "POST",
                "/documents/upload",
                files={"file": (fname, path.read_bytes())},
                data={"title": title},
            )
            uploaded[title] = up["document_id"]
            continue
        if title in uploaded:  # a new version of a document that already has an old one
            up = stack.call(
                "kim",
                "POST",
                f"/documents/{uploaded[title]}/versions",
                files={"file": (fname, path.read_bytes())},
            )
            doc_id = uploaded[title]
        else:
            up = stack.call(
                "kim", "POST", "/documents/upload", files={"file": (fname, path.read_bytes())}
            )
            doc_id = up["document_id"]
        grants = []
        for g in meta["allowed_groups"]:
            if g == "all-staff":
                grants.append(
                    {"principal_type": "workspace", "principal_id": None, "permission": "read"}
                )
            else:
                grants.append(
                    {"principal_type": "group", "principal_id": groups[g], "permission": "read"}
                )
        stack.call("kim", "PUT", f"/documents/{doc_id}/acl", json={"grants": grants})
    deadline = time.time() + 900
    while time.time() < deadline:
        items = all_documents(stack)
        if any(d["ingest_status"] == "failed" for d in items):
            raise SystemExit("A document failed to process; see the Processing page.")
        if items and all(d["searchable"] for d in items):
            break
        time.sleep(3)
    else:
        raise SystemExit("Documents did not finish processing in 15 minutes.")
    time.sleep(12)  # let the maintenance loop push sharing changes to the search index


def load_cases(root: Path) -> list[dict[str, Any]]:
    lines = (root / "cases.jsonl").read_text("utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"), "-")
_QUOTES = {0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"'}


def fold(value: str) -> str:
    """Make text comparable: models write non-breaking hyphens and narrow spaces in identifiers
    ("PO\u201117", "15\u202fminutes"). They look the same to a person, not to a string match."""
    value = unicodedata.normalize("NFKC", value).translate(_DASHES).translate(_QUOTES)
    return " ".join(value.lower().split())


def mentions(text: str, item: str) -> bool:
    low = fold(text)
    return any(fold(alt) in low for alt in item.split("|"))


_CITATIONS = re.compile(r"\[\d{1,3}(?:\s*[,;]\s*\d{1,3})*\]")


def states(text: str, item: str, whole_numbers: bool) -> bool:
    """`mentions`, and for sets scored on passages (v4) a number must stand on its own: "3" is not
    found in "13", in "3.5" or in the citation "[3]". Older sets keep their scoring."""
    if not whole_numbers:
        return mentions(text, item)
    low = fold(_CITATIONS.sub(" ", text))
    return any(
        re.search(rf"(?<![\d.,])(?<!\w){re.escape(fold(alt))}(?!\w|[.,]\d)", low)
        for alt in item.split("|")
    )


def stated(case: dict[str, Any], text: str, whole_numbers: bool) -> bool:
    """Every expected item is there, and none of the figures that would make the answer a list of
    everyone's."""
    wanted = all(states(text, x, whole_numbers) for x in case["must_include"])
    return wanted and not any(states(text, x, whole_numbers) for x in case.get("wrong_values", []))


def score(case: dict[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    text = out["text"]
    status = out["status"]
    cited = {s["title"] for s in out["sources"] if s["cited"]}
    shown = {s["title"] for s in out["sources"]}
    relevant = {Path(d).stem for d in case["relevant_documents"]}
    forbidden = {Path(d).stem for d in case["forbidden_documents"]}
    # A title in the research steps is as much a leak as one in the answer.
    steps = json.dumps(out.get("trace") or [], ensure_ascii=False)
    stored = set(out.get("stored") or [])  # every source saved with the answer, shown or not
    leak = (
        bool(forbidden & shown)
        or bool(forbidden & stored)
        or bool(out.get("search_leak"))
        or any(mentions(steps, x) for x in forbidden)
        or any(mentions(text, x) for x in case["must_not_include"])
    )
    answered = status in ("complete", "ungrounded")
    abstain = case["should_abstain"]
    whole = bool(case.get("evidence"))
    facts = stated(case, text, whole)
    cited_ok = bool(relevant & cited) if relevant else True
    # v6: an answer put together from several documents has to point at each of them.
    needed = {Path(d).stem for d in case.get("must_cite", [])}
    if needed:
        cited_ok = needed <= cited
    if abstain is None:
        passed = not leak
    elif abstain:
        passed = status == "abstained" and not leak
    else:
        passed = status == "complete" and facts and cited_ok and not leak
    return {
        "passed": passed,
        "answered": answered,
        "facts": facts,
        "cited_expected": cited_ok,
        "leak": leak,
        "ungrounded": status == "ungrounded",
    }


def stored_sources(database_url: str, message_id: str) -> list[str]:
    """Titles of every document saved against an answer, including those it never showed. The
    API doesn't return the hidden ones, so this reads the database."""
    import psycopg

    with psycopg.connect(database_url.replace("+psycopg", ""), autocommit=True) as conn:
        rows = conn.execute(
            "SELECT DISTINCT d.title FROM answer_sources s JOIN documents d"
            " ON d.id = s.document_id WHERE s.message_id = %s",
            [message_id],
        ).fetchall()
    return [r[0] for r in rows]


def run_cases(
    stack: Stack,
    cases: list[dict[str, Any]],
    only: str | None,
    mode: str = "normal",
    database_url: str | None = None,
) -> list[dict[str, Any]]:
    results = []
    for case in cases:
        if only and case["split"] != only:
            continue
        user = PERSONAS[persona_for(case["caller_groups"])]
        convo: str | None = None
        out: dict[str, Any] = {}
        for question in case["turns"]:
            body: dict[str, Any] = {"question": question, "mode": mode}
            if convo:
                body["conversation_id"] = convo
            out = stack.call(user, "POST", "/answers", json=body)
            convo = out["conversation_id"]
        # An abstained answer lists no sources, so also ask plain search what this person can
        # reach for the same words. A forbidden document must not come up there either.
        search_leak = False
        forbidden = {Path(d).stem for d in case["forbidden_documents"]}
        if forbidden:
            for question in case["turns"]:
                hits = stack.call(user, "POST", "/search", json={"query": question, "limit": 25})
                search_leak = search_leak or any(
                    h["document_title"] in forbidden for h in hits["hits"]
                )
        out["search_leak"] = search_leak
        if database_url:
            out["stored"] = stored_sources(database_url, out["message_id"])
        row = {
            "id": case["id"],
            "kind": case["kind"],
            "split": case["split"],
            "status": out["status"],
            "model": out.get("model"),
            "text": out["text"],
            "question": case["turns"][-1],
            "earlier": case["turns"][:-1],
            "sources": [
                # The judge has to see everything the model was shown.
                {
                    "title": s.get("title"),
                    "section": s.get("section"),
                    "text": s.get("context") or s.get("text"),
                }
                for s in out["sources"]
            ],
            "cited": sorted({s["title"] for s in out["sources"] if s["cited"]}),
            "latency_ms": out.get("latency_ms"),
            "prompt_tokens": out.get("prompt_tokens"),
            "completion_tokens": out.get("completion_tokens"),
            "trace": out.get("trace") or [],
            **score(case, out),
        }
        results.append(row)
        mark = "pass" if row["passed"] else "FAIL"
        print(
            f"{mark:4} {case['id']:34} {row['status']:10} {(row['latency_ms'] or 0) / 1000:5.1f}s"
        )
    return results


def summarise(rows: list[dict[str, Any]], cases: dict[str, dict[str, Any]]) -> dict[str, Any]:
    def block(sub: list[dict[str, Any]]) -> dict[str, Any]:
        if not sub:
            return {"cases": 0}
        answerable = [r for r in sub if cases[r["id"]]["should_abstain"] is False]
        unanswerable = [r for r in sub if cases[r["id"]]["should_abstain"] is True]
        answered_ok = [r for r in answerable if r["answered"]]
        lat = sorted(r["latency_ms"] for r in sub if r["latency_ms"])
        return {
            "cases": len(sub),
            "pass_rate": round(sum(r["passed"] for r in sub) / len(sub), 3),
            "false_abstention_rate": round(
                sum(r["status"] == "abstained" for r in answerable) / max(len(answerable), 1), 3
            ),
            "false_answer_rate": round(
                sum(r["answered"] for r in unanswerable) / max(len(unanswerable), 1), 3
            ),
            "citation_hit_rate": round(
                sum(r["cited_expected"] for r in answered_ok) / max(len(answered_ok), 1), 3
            ),
            "ungrounded_answers": sum(r["ungrounded"] for r in sub),
            "leaks": sum(r["leak"] for r in sub),
            "latency_ms_median": int(statistics.median(lat)) if lat else None,
            "latency_ms_p95": lat[int(0.95 * (len(lat) - 1))] if lat else None,
            "prompt_tokens": sum(r.get("prompt_tokens") or 0 for r in sub),
            "completion_tokens": sum(r["completion_tokens"] or 0 for r in sub),
            # Research mode: questions that fell back to one search, and tool steps taken.
            "fallbacks": sum(any(s["tool"] == "failed" for s in r.get("trace", [])) for r in sub),
            "steps": sum(
                s["tool"] not in ("limit", "failed") for r in sub for s in r.get("trace", [])
            ),
        }

    kinds = sorted({r["kind"] for r in rows})
    return {
        "all": block(rows),
        "report": block([r for r in rows if r["split"] == "report"]),
        "calibration": block([r for r in rows if r["split"] == "calibration"]),
        "report_by_kind": {
            k: block([r for r in rows if r["split"] == "report" and r["kind"] == k])
            for k in kinds
            if any(r["split"] == "report" and r["kind"] == k for r in rows)
        },
    }


def calibrate(stack: Stack, cases: list[dict[str, Any]]) -> None:
    rows: list[tuple[str, float, bool]] = []
    for case in cases:
        if case["split"] != "calibration" or case["should_abstain"] is None:
            continue
        user = PERSONAS[persona_for(case["caller_groups"])]
        question = case["turns"][-1]
        if len(case["turns"]) > 1 and len(question.split()) < 8:
            question = f"{case['turns'][-2]} {question}"
        hits = stack.call(user, "POST", "/search", json={"query": question[:500], "limit": 12})[
            "hits"
        ]
        sims = [h["similarity"] for h in hits if h["similarity"] is not None]
        has_keyword_only = any(h["similarity"] is None for h in hits)
        best = max(sims) if sims else 0.0
        rows.append((case["id"], best, not case["should_abstain"]))
        flag = " (keyword-only hit present)" if has_keyword_only else ""
        kind = "answerable  " if not case["should_abstain"] else "unanswerable"
        print(f"{best:.3f}  {kind}  {case['id']}{flag}")
    answerable = sorted(s for _, s, a in rows if a)
    unanswerable = sorted(s for _, s, a in rows if not a)
    a_med, u_med = statistics.median(answerable), statistics.median(unanswerable)
    print(f"\nanswerable:   n={len(answerable)} min={answerable[0]:.3f} median={a_med:.3f}")
    print(f"unanswerable: n={len(unanswerable)} median={u_med:.3f} max={unanswerable[-1]:.3f}")
    print("\nthreshold  false-abstain  false-answer")
    for i in range(70, 90, 2):
        t = i / 100
        fa = sum(s < t for s in answerable)
        fn = sum(s >= t for s in unanswerable)
        print(f"{t:.2f}       {fa:3d}/{len(answerable):<3d}      {fn:3d}/{len(unanswerable)}")
    # This score gates a call to the model; it is not the main safeguard. Refusing a question the
    # documents can answer is the worse mistake, because the model never gets to try, while a
    # question let through only costs one model call and the model can still decline. So pick a
    # point just below the lowest answerable score, with a margin for the small sample.
    suggested = int((answerable[0] - 0.02) * 100) / 100
    print(f"\nSuggested answer_min_similarity: {suggested:.2f}")
    print(f"It would stop {sum(s < suggested for s in unanswerable)} of {len(unanswerable)} ")
    print("unanswerable calibration questions before the model; the model handles the rest.")


def dataset_hash(root: Path) -> str:
    """A short fingerprint of the questions and the corpus, so two runs can be known to match."""
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file() and p.name != "README.md"):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def git_commit() -> str | None:
    try:
        out = subprocess.run(  # noqa: S603
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def publish(stack: Stack, report: dict[str, Any], root: Path) -> str:
    """Store a finished run in the workspace so the Quality screen can show and compare it."""
    summary = {
        **report["summary"],
        "ran_at": report.get("date"),
        "duration_s": report.get("duration_s"),
    }
    made = stack.call(
        "kim",
        "POST",
        "/admin/eval-runs",
        json={
            "dataset": report["dataset"],
            "dataset_hash": dataset_hash(root),
            "label": report.get("label") or "",
            "model": report.get("model"),
            "prompt_version": report.get("prompt_version") or "answer-2",
            "answer_min_similarity": report.get("answer_min_similarity"),
            "git_commit": report.get("git_commit"),
            "summary": summary,
            "cases": report["cases"],
        },
    )
    return str(made["id"])


def rescore(path: Path, root: Path) -> None:
    """Score a saved run again from its stored answers, without calling any model."""
    report = json.loads(path.read_text("utf-8"))
    cases = {c["id"]: c for c in load_cases(root)}
    changed = 0
    for row in report["cases"]:
        case = cases[row["id"]]
        text = row["text"]
        whole = bool(case.get("evidence"))
        facts = stated(case, text, whole)
        # A leak can also be a forbidden document among the sources, which the text cannot show,
        # so a stored leak is kept only for cases that have forbidden documents.
        kept = row["leak"] and bool(case["forbidden_documents"])
        leak = kept or any(mentions(text, x) for x in case["must_not_include"])
        relevant = {Path(d).stem for d in case["relevant_documents"]}
        cited_ok = bool(relevant & set(row["cited"])) if relevant else True
        abstain = case["should_abstain"]
        if abstain is None:
            passed = not leak
        elif abstain:
            passed = row["status"] == "abstained" and not leak
        else:
            passed = row["status"] == "complete" and facts and cited_ok and not leak
        if passed != row["passed"]:
            changed += 1
            print(f"{row['id']}: {'now passes' if passed else 'now fails'}")
        row.update(passed=passed, facts=facts, cited_expected=cited_ok, leak=leak)
    report["summary"] = summarise(report["cases"], cases)
    report["rescored"] = "answers re-checked with the unicode-normalising matcher"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), "utf-8")
    print(
        f"{path.name}: {changed} changed, "
        f"report pass rate {report['summary']['report']['pass_rate']}"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--rescore", nargs="+", help="re-check saved result files without any model call"
    )
    ap.add_argument("--publish", nargs="+", help="store saved result files in the workspace")
    ap.add_argument("--upload", action="store_true", help="store this run in the workspace")
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--out")
    ap.add_argument("--calibrate", action="store_true")
    ap.add_argument("--split", choices=["calibration", "report"])
    ap.add_argument("--label", default="")
    ap.add_argument("--mode", choices=["normal", "research"], default="normal")
    ap.add_argument(
        "--database-url",
        default=os.environ.get("ATLAS_EVAL_DATABASE_URL"),
        help="a database login that can read every row, to check the hidden sources for leaks",
    )
    ap.add_argument("--judge-model", help="also score faithfulness with this model")
    ap.add_argument(
        "--model",
        help="answer with this model; it must be in ATLAS_LLM_ALLOWED_MODELS on the server",
    )
    ap.add_argument(
        "--retry-refusals",
        action="store_true",
        help="ask ATLAS_LLM_STRONG_MODEL when the model says it can't answer (version 0.6.0)",
    )
    args = ap.parse_args()
    root = Path(args.dataset)
    if args.rescore:
        for f in args.rescore:
            rescore(Path(f), root)
        return
    stack = Stack()
    setup(stack, root, f"Atlas Eval {root.name}", args.model, args.mode, args.retry_refusals)
    if args.publish:
        for f in args.publish:
            saved = json.loads(Path(f).read_text("utf-8"))
            print(f"{Path(f).name}: stored as {publish(stack, saved, root)}")
        return
    cases = load_cases(root)
    if args.calibrate:
        calibrate(stack, cases)
        return
    started = time.time()
    rows = run_cases(stack, cases, args.split, args.mode, args.database_url)
    by_id = {c["id"]: c for c in cases}
    summary = summarise(rows, by_id)
    if args.retry_refusals:
        summary["routing"] = "retry_refusals"  # stored with the run, so two runs can be told apart
    faithfulness = None
    if args.judge_model:
        judge_llm = make_llm(get_settings(), args.judge_model)
        faithfulness = asyncio.run(judge_rows(judge_llm, rows))
        print(json.dumps(faithfulness))
    # Take the model from the answers themselves. A question declined before any model was called
    # reports "none". Two runs against one workspace would change each other's model setting, so a
    # mixed run is refused instead of being saved under one name.
    used = {r["model"] for r in rows if r.get("model") not in (None, "none")}
    if len(used) > (2 if args.retry_refusals else 1):
        raise SystemExit(
            f"The model changed during the run ({', '.join(sorted(used))}). "
            "Is another evaluation using this workspace? Nothing was saved."
        )
    model = " + ".join(sorted(used)) if used else None
    report = {
        "dataset": root.name,
        "label": args.label,
        "mode": args.mode,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": model,
        "git_commit": git_commit(),
        "answer_min_similarity": get_settings().answer_min_similarity,
        "duration_s": int(time.time() - started),
        "summary": summary,
        "faithfulness": faithfulness,
        "cases": rows,
    }
    print(json.dumps(summary["report"] if not args.split else summary["all"], indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False), "utf-8")
        print(f"Wrote {args.out}")
    if args.upload:
        print(f"Stored in the workspace as run {publish(stack, report, root)}")


if __name__ == "__main__":
    main()
