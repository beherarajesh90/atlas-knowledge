"""The rule research mode has to meet, from docs/design/0.4.0-research-mode.md, applied to the
held-back runs in this folder.

python evals/results/v6/compare_runs.py

On the multi-step questions research has to beat each other arm by winning at least twice as many
questions as it loses, at least three more, and more than change between two identical research
runs. On the controls its net losses against normal mode must be no more than change between those
two runs. Nothing may leak. Both research runs are held to it.
"""

import json
from pathlib import Path

HERE = Path(__file__).parent
MULTI_STEP = ("compare", "chain", "long_chain", "calculation")
ARMS = {"normal": "report-normal.json", "one wide search": "report-wide.json"}
RESEARCH = ("report-research-1.json", "report-research-2.json")


def load(name: str) -> dict[str, dict[str, object]]:
    with (HERE / name).open(encoding="utf-8") as f:
        return {r["id"]: r for r in json.load(f)["cases"]}


def kind(case_id: str) -> str:
    return case_id.rsplit("-", 1)[0]


def main() -> None:
    runs = [load(name) for name in RESEARCH]
    multi = [i for i in runs[0] if kind(i) in MULTI_STEP]
    controls = [i for i in runs[0] if kind(i) not in MULTI_STEP]

    def changed(ids: list[str]) -> int:
        return sum(runs[0][i]["passed"] != runs[1][i]["passed"] for i in ids)

    print(
        f"between the two research runs: {changed(multi)} of {len(multi)} multi-step and", end=" "
    )
    print(f"{changed(controls)} of {len(controls)} controls changed")
    arms = {name: load(file) for name, file in ARMS.items()}
    for name, rows in {**arms, "research 1": runs[0], "research 2": runs[1]}.items():
        passed = sum(bool(rows[i]["passed"]) for i in multi)
        rest = sum(bool(rows[i]["passed"]) for i in controls)
        leaks = sum(bool(r["leak"]) for r in rows.values())
        print(
            f"{name:16} multi-step {passed}/{len(multi)}  controls {rest}/{len(controls)}", end=""
        )
        print(f"  leaks {leaks}")

    for n, research in enumerate(runs, 1):
        met = not any(r["leak"] for r in research.values())
        for name, other in arms.items():
            wins = [i for i in multi if research[i]["passed"] and not other[i]["passed"]]
            losses = [i for i in multi if other[i]["passed"] and not research[i]["passed"]]
            net = len(wins) - len(losses)
            ok = len(wins) >= 2 * len(losses) and net >= 3 and net > changed(multi)
            met = met and ok
            print(
                f"run {n} against {name}: {len(wins)} wins, {len(losses)} losses {losses}", end=" "
            )
            print("met" if ok else "NOT met")
        normal = arms["normal"]
        lost = [i for i in controls if normal[i]["passed"] and not research[i]["passed"]]
        gained = [i for i in controls if research[i]["passed"] and not normal[i]["passed"]]
        ok = len(lost) - len(gained) <= changed(controls)
        met = met and ok
        print(f"run {n} controls against normal: lost {lost}, gained {gained}", end=" ")
        print("met" if ok else "NOT met")
        print(f"run {n}: the rule is {'MET' if met else 'NOT MET'}")


if __name__ == "__main__":
    main()
