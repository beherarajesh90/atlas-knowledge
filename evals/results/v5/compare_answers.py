"""Wins and losses between answer runs, against the majority of the three baseline runs.

python evals/results/v5/compare_answers.py <run.json> [<earlier-run.json>]
"""

import collections
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent


def passed(path: Path) -> dict[str, bool]:
    with path.open(encoding="utf-8") as f:
        return {r["id"]: r["passed"] for r in json.load(f)["cases"]}


def baseline() -> dict[str, bool]:
    runs = [passed(HERE / f"baseline-answers-{n}.json") for n in (1, 2, 3)]
    return {i: sum(r[i] for r in runs) >= 2 for i in runs[0]}


def main() -> None:
    after = passed(Path(sys.argv[1]))
    before = passed(Path(sys.argv[2])) if len(sys.argv) > 2 else baseline()
    wins = [i for i in after if after[i] and not before[i]]
    losses = [i for i in after if before[i] and not after[i]]
    by_kind: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0, 0])
    for i in after:
        row = by_kind[i.rsplit("-", 1)[0]]
        row[0] += before[i]
        row[1] += after[i]
        row[2] += 1
    print(f"passed {sum(before.values())} -> {sum(after.values())} of {len(after)}", end="; ")
    print(f"wins {len(wins)} losses {len(losses)} {losses}")
    print(" ".join(f"{k} {b}>{a}/{n}" for k, (b, a, n) in by_kind.items() if a != b))


if __name__ == "__main__":
    main()
