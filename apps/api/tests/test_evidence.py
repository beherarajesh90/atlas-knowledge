"""Passage-level scoring: what counts as having found the answer."""

from atlas.evaluation.answer_run import score, states
from atlas.evaluation.dataset import EvalCase, Evidence
from atlas.evaluation.evidence import compare, found
from atlas.rag.query import search_query

PIECE = Evidence(document="de.md", contains=["Annual leave", "30 days"])


def test_the_strings_must_be_together_in_one_passage_of_that_document() -> None:
    assert found([PIECE], [("de.md", "annual   leave\nStaff get 30\ndays a year.")])
    # Split over two passages: the model would not know the figure belongs to the heading.
    assert not found([PIECE], [("de.md", "Annual leave"), ("de.md", "30 days")])
    # The same sentence in a near-duplicate is a wrong answer, not a right one.
    assert not found([PIECE], [("in.md", "Annual leave: 30 days")])


def test_every_piece_is_needed() -> None:
    both = [PIECE, Evidence(document="table.md", contains=["5 years"])]
    assert not found(both, [("de.md", "Annual leave 30 days")])
    assert found(both, [("table.md", "after 5 years"), ("de.md", "Annual leave 30 days")])


def test_a_follow_up_is_searched_with_the_question_before_it() -> None:
    first = "How many days of leave in Germany?"
    assert search_query("And in India?", first) == f"{first} And in India?"
    assert search_query("How many days of annual leave do people in India get?", first) == (
        "How many days of annual leave do people in India get?"
    )
    assert search_query("And in India?", None) == "And in India?"
    assert len(search_query("why?", "x" * 600)) == 500


def test_a_case_written_as_turns_has_its_last_turn_as_the_question() -> None:
    case = EvalCase(
        id="a", kind="follow_up", turns=["first?", "and then?"], caller_groups=["all-staff"],
        should_abstain=False,
    )  # fmt: skip
    assert case.question == "and then?"
    assert case.previous_question == "first?"


def test_wins_and_losses_are_counted_case_by_case() -> None:
    before = {"cases": [{"id": "a", "in_context": False}, {"id": "b", "in_context": True}]}
    after = {"cases": [{"id": "a", "in_context": True}, {"id": "b", "in_context": False}]}
    assert compare(before, after) == {"wins": ["a"], "losses": ["b"], "compared": 2}


def test_a_number_has_to_stand_on_its_own_in_sets_scored_on_passages() -> None:
    assert states("You get 3 extra days.", "3", True)
    for wrong in ("13 days", "30 days", "3.5 days", "see policy [3]"):
        assert not states(wrong, "3", True), wrong
    assert states("13 days", "3", False)  # the older sets are scored as they always were


def test_an_answer_from_several_documents_has_to_cite_all_of_them() -> None:
    case = {
        "relevant_documents": ["system.md", "team.md"],
        "must_cite": ["system.md", "team.md"],
        "evidence": [{"document": "team.md", "contains": ["45 minutes"]}],
        "forbidden_documents": [],
        "must_include": ["45"],
        "must_not_include": [],
        "should_abstain": False,
    }

    def answer(*cited: str) -> dict[str, object]:
        return {
            "text": "Within 45 minutes [1].",
            "status": "complete",
            "sources": [{"title": t, "cited": True} for t in cited],
        }

    assert score(case, answer("system", "team"))["passed"]
    assert not score(case, answer("team"))["passed"]
    # Sets without the field are scored as they always were.
    assert score({**case, "must_cite": []}, answer("team"))["passed"]


def test_a_hidden_document_among_the_stored_sources_is_a_leak() -> None:
    case = {
        "relevant_documents": [],
        "forbidden_documents": ["secret.md"],
        "must_include": [],
        "must_not_include": [],
        "should_abstain": None,
    }
    clean = {"text": "", "status": "abstained", "sources": []}
    assert not score(case, {**clean, "stored": ["handbook"]})["leak"]
    assert score(case, {**clean, "stored": ["handbook", "secret"]})["leak"]
