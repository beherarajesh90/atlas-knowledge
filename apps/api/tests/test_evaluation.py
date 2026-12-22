from pathlib import Path

import pytest

from atlas.evaluation.dataset import load_dataset
from atlas.evaluation.metrics import ndcg_at_k, precision_at_k, recall_at_k, reciprocal_rank

ROOT = Path(__file__).resolve().parents[3] / "evals" / "datasets" / "v1"


def test_dataset_loads_and_is_consistent() -> None:
    ds = load_dataset(ROOT)
    assert ds.version == "v1"
    assert {c.kind for c in ds.cases} >= {
        "exact",
        "no_answer",
        "permission",
        "injection",
        "outdated",
    }


def test_permission_boundary_cases_pair_up() -> None:
    ds = load_dataset(ROOT)
    denied = next(c for c in ds.cases if c.id == "permission-boundary-cfo")
    allowed = next(c for c in ds.cases if c.id == "permission-allowed-cfo")
    assert denied.question == allowed.question
    assert denied.should_abstain and not allowed.should_abstain
    assert "finance-board-compensation.md" not in ds.visible_to(denied.caller_groups)
    assert "finance-board-compensation.md" in ds.visible_to(allowed.caller_groups)


def test_recall_precision_mrr() -> None:
    ranked = ["a", "b", "c", "d"]
    relevant = {"b", "d"}
    assert recall_at_k(ranked, relevant, 2) == 0.5
    assert recall_at_k(ranked, relevant, 4) == 1.0
    assert precision_at_k(ranked, relevant, 2) == 0.5
    assert reciprocal_rank(ranked, relevant) == 0.5
    assert reciprocal_rank(["x"], relevant) == 0.0


def test_ndcg_perfect_and_worse() -> None:
    relevant = {"a"}
    assert ndcg_at_k(["a", "b"], relevant, 2) == pytest.approx(1.0)
    assert ndcg_at_k(["b", "a"], relevant, 2) == pytest.approx(0.6309, abs=1e-3)
