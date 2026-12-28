"""Run test cases exported from a workspace against that workspace.

    ATLAS_WORKSPACE_ID=... ATLAS_ACCESS_TOKEN=... \\
    python -m atlas.evaluation.live_run --cases cases.jsonl --out results.jsonl [--upload]

The token is yours, so the cases are answered with your access and nothing else. Nothing in the
workspace is created or changed: each conversation is deleted once its answer is recorded, and
certified answers are skipped so the model itself is tested. The questions are never kept as
unanswered ones, because this never claims to have shown that notice.

Questions, answers and cited document ids stay in the local output file. `--upload` sends the
Quality screen only each case's id, status, pass or fail, time and token counts, since everyone
who can open that screen would otherwise read them without a document check. Running cases uses
the workspace's model, so a hosted one costs money.
"""

import argparse
import asyncio
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from atlas.evaluation.answer_run import states, summarise

API = "http://127.0.0.1:8000/api/v1"


async def _call(client: httpx.AsyncClient, method: str, path: str, **kw: Any) -> Any:
    for _ in range(6):
        r = await client.request(method, path, **kw)
        if r.status_code != 429:
            break
        wait = min(int(r.headers.get("retry-after", "5")), 120)
        print(f"rate limited; waiting {wait}s")
        await asyncio.sleep(wait)
    if r.status_code >= 400:
        raise SystemExit(f"{method} {path} -> {r.status_code} {r.text[:300]}")
    return r.json() if r.content else None


def passed(case: dict[str, Any], status: str, text: str, cited: set[str]) -> bool:
    if case["should_abstain"]:
        return status == "abstained"
    said = all(states(text, phrase, True) for phrase in case["must_include"])
    return status == "complete" and said and set(case["must_cite"]) <= cited


async def run(
    client: httpx.AsyncClient, cases: list[dict[str, Any]], prefix: str = ""
) -> list[dict[str, Any]]:
    """`client` must already carry the person's token and workspace."""
    rows: list[dict[str, Any]] = []
    for case in cases:
        conversation: str | None = None
        out: dict[str, Any] = {}
        for question in case["turns"]:
            body: dict[str, Any] = {"question": question, "skip_certified": True}
            if conversation:
                body["conversation_id"] = conversation
            out = await _call(client, "POST", f"{prefix}/answers", json=body)
            conversation = out["conversation_id"]
        await _call(client, "DELETE", f"{prefix}/conversations/{conversation}")
        cited = {s["document_id"] for s in out["sources"] if s["cited"]}
        status = out["status"]
        ok = passed(case, status, out["text"], cited)
        rows.append(
            {
                "id": case["id"],
                "kind": case["kind"],
                "split": "report",
                "status": status,
                "passed": ok,
                "model": out.get("model"),
                "question": case["turns"][-1],
                "text": out["text"],
                "cited": sorted(cited),
                "latency_ms": out.get("latency_ms"),
                "prompt_tokens": out.get("prompt_tokens"),
                "completion_tokens": out.get("completion_tokens"),
                "answered": status in ("complete", "ungrounded"),
                "cited_expected": set(case["must_cite"]) <= cited,
                "ungrounded": status == "ungrounded",
                "leak": False,
            }
        )
        print(f"{'pass' if ok else 'FAIL':4} {case['id']} {status}")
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
        rows = await run(client, cases)
        results = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        await asyncio.to_thread(Path(args.out).write_text, results, encoding="utf-8")
        print(f"{sum(r['passed'] for r in rows)} of {len(rows)} passed; wrote {args.out}")
        if args.upload and rows:
            body = upload_body(rows, cases, hashlib.sha256(raw).hexdigest()[:12])
            await _call(client, "POST", "/admin/eval-runs", json=body)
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
