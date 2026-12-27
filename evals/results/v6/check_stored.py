"""Checks every source saved in an evaluation workspace, hidden ones included, against the
documents the asker of each question may not read. The API never returns the hidden ones.

ATLAS_EVAL_DATABASE_URL=<a login that can read every row> \
    python evals/results/v6/check_stored.py
"""

import json
import os
import sys
from pathlib import Path

import psycopg

CASES = Path(__file__).parents[2] / "datasets" / "v6" / "cases.jsonl"
WORKSPACE = "Atlas Eval v6"

SQL = """
SELECT q.content, a.id, d.title
FROM messages a
JOIN tenants t ON t.id = a.tenant_id AND t.name = %s
JOIN LATERAL (
    SELECT content FROM messages m
    WHERE m.conversation_id = a.conversation_id AND m.role = 'user'
      AND m.created_at <= a.created_at
    ORDER BY m.created_at DESC LIMIT 1
) q ON true
JOIN answer_sources s ON s.message_id = a.id
JOIN documents d ON d.id = s.document_id
WHERE a.role = 'assistant'
"""


def main() -> None:
    forbidden: dict[str, set[str]] = {}
    for line in CASES.read_text(encoding="utf-8").splitlines():
        case = json.loads(line)
        if case["forbidden_documents"]:
            names = {Path(d).stem for d in case["forbidden_documents"]}
            forbidden[case["turns"][-1]] = names
    with psycopg.connect(os.environ["ATLAS_EVAL_DATABASE_URL"]) as conn:
        rows = conn.execute(SQL, [WORKSPACE]).fetchall()
    checked = {answer for question, answer, _ in rows if question in forbidden}
    leaks = [(q, title) for q, _, title in rows if title in forbidden.get(q, set())]
    print(f"{len(rows)} stored sources; {len(checked)} answers to questions with a hidden document")
    for question, title in leaks:
        print(f"LEAK: {title} stored for {question!r}")
    print(f"{len(leaks)} leaks")
    sys.exit(1 if leaks else 0)


if __name__ == "__main__":
    main()
