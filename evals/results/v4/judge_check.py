"""Can the judge tell? Change one figure in correct answers and count how many it rejects.

The new figure appears in none of the passages, so this is the easy case. Run from the repository
root with the llm_* settings pointing at the judge's provider:

    python evals/results/v4/judge_check.py evals/results/v4/calibration-answers-mistral-small.json
"""

import asyncio
import json
import random
import re
import sys
from typing import Any

from atlas.config import get_settings
from atlas.evaluation.judge import judge
from atlas.rag.llm import make_llm

SAMPLE = 25


def falsify(row: dict[str, Any]) -> str | None:
    """Change one figure to a number no passage in front of the model contains."""
    used = set(re.findall(r"\d+", " ".join(p["text"] for p in row["sources"])))
    body = re.sub(r"\[\d+(?:, ?\d+)*\]", "", row["text"])
    found = re.search(r"(?<![\w-])\d+(?:\.\d+)?(?![\w-])", body)
    if not found:
        return None
    start = int(float(found.group())) + 7
    new = next(str(n) for n in range(start, 10**6) if str(n) not in used)
    return body[: found.start()] + new + body[found.end() :]


async def main(path: str) -> None:
    with open(path, encoding="utf-8") as f:
        rows = json.load(f)["cases"]
    good = [
        r
        for r in rows
        if r["status"] == "complete"
        and r["passed"]
        and re.search(r"\d", re.sub(r"\[\d+\]", "", r["text"]))
    ]
    random.Random(7).shuffle(good)
    pairs = [(r, wrong) for r in good if (wrong := falsify(r))][:SAMPLE]
    llm = make_llm(get_settings(), "deepseek/deepseek-v3.2")
    got = await asyncio.gather(
        *(judge(llm, r["question"], wrong, r["sources"], r["earlier"]) for r, wrong in pairs)
    )
    caught = sum(bool(v) and not v["supported"] for v in got)
    print(f"made-up wrong figures: {len(pairs)} caught: {caught} no verdict: {got.count(None)}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
