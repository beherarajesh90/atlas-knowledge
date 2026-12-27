"""The research loop, driven by a scripted model and stand-in tools."""

import asyncio
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from atlas.rag.context import CHARS_PER_TOKEN
from atlas.rag.llm import ChatMessage, FakeLLM, LLMError, ToolCall, Usage
from atlas.rag.prompt import Source
from atlas.rag.research import NOTES_TOKENS, Limits, Outcome, Step, fit, research
from atlas.rag.tools import AccessLost


def passage(name: str, text: str = "", context: str | None = None) -> Source:
    return Source(
        n=1,
        chunk_id=name,
        document_id=f"doc-{name}",
        title=f"Title {name}",
        section=None,
        page=None,
        text=text or f"Text of {name}.",
        score=1.0,
        similarity=0.9,
        context=context,
    )


class StubTools:
    def __init__(self, found: dict[str, list[Source]] | None = None) -> None:
        self.found = found or {}
        self.asked: list[str] = []

    async def search(self, query: str) -> list[Source]:
        self.asked.append(query)
        return self.found.get(query, [])

    async def read_more(self, about: Source, held: list[Source]) -> list[Source]:
        return self.found.get(f"more:{about.chunk_id}", [])

    async def list_documents(self, words: str) -> tuple[list[tuple[uuid.UUID, str]], bool]:
        return [(uuid.UUID(int=1), "Depot North")], False

    async def check(self) -> None:
        pass


def script(*turns: list[ToolCall] | str) -> FakeLLM:
    """A model that answers each call with the next turn, and then says it is done."""
    left = list(turns)
    return FakeLLM(reply=lambda _m: left.pop(0) if left else "DONE")


def call(name: str, **arguments: Any) -> ToolCall:
    return ToolCall(uuid.uuid4().hex, name, json.dumps(arguments))


async def run(
    llm: FakeLLM,
    tools: Any,
    seed: list[Source] | None = None,
    limits: Limits | None = None,
) -> tuple[Outcome, list[Step]]:
    outcome = Outcome()
    steps = [
        step
        async for step in research(
            llm,
            tools,
            "Who?",
            [],
            seed if seed is not None else [passage("a")],
            limits or Limits(),
            outcome,
        )
    ]
    return outcome, steps


async def test_a_chain_searches_again_and_answers_from_both() -> None:
    tools = StubTools({"Heron team": [passage("b"), passage("a")]})
    llm = script([call("search", query="Heron team")])
    outcome, steps = await run(llm, tools)
    assert steps == [Step("search", "Heron team", 1)] == outcome.trace
    assert [(s.n, s.chunk_id) for s in outcome.passages] == [(1, "a"), (2, "b")]
    assert [s.chunk_id for s in outcome.seen] == ["a", "b"] and outcome.calls == 1
    assert not outcome.failed and outcome.prompt_tokens > 0
    # The model is told what the search found under the numbers it can use, inside the fence
    # for untrusted text, and offered the tools.
    result = llm.calls[1][-1]
    assert result.role == "tool" and "[2] Title b" in result.content
    assert "<passages>" in result.content and "Already shown: [1]" in result.content
    assert [t["name"] for t in llm.tools[0]] == [
        "search",
        "read_more",
        "list_documents",
        "calculate",
    ]


async def test_reading_on_calculating_and_listing_are_traced() -> None:
    tools = StubTools({"more:a": [passage("c")]})
    llm = script(
        [call("read_more", passage="1")],
        [call("calculate", expression="3 * 47")],
        [call("list_documents", words="depot")],
    )
    outcome, _ = await run(llm, tools)
    assert outcome.trace == [
        Step("read_more", "Title a", 1, "a"),
        Step("calculate", "3 * 47 = 141"),
        Step("list_documents", "depot", 1),
    ]
    assert outcome.notes == ["3 * 47 = 141", "Document titles matching 'depot': Depot North"]
    assert outcome.listed == {str(uuid.UUID(int=1)): "Depot North"}


async def test_no_more_than_the_allowed_tool_calls_are_run() -> None:
    llm = FakeLLM(reply=lambda _m: [call("search", query="again"), call("search", query="more")])
    tools = StubTools()
    outcome, _ = await run(llm, tools, limits=Limits(calls=3))
    assert len(tools.asked) == 3 and outcome.calls == 3 and len(llm.calls) == 2
    assert outcome.trace[-1] == Step("limit", "calls") and not outcome.failed


@pytest.mark.parametrize(
    "broken",
    [
        ToolCall("1", "search", "{not json"),
        ToolCall("1", "delete_document", "{}"),
        ToolCall("1", "read_more", '{"passage": 99}'),
        ToolCall("1", "calculate", '{"expression": "__import__(\'os\')"}'),
        ToolCall("1", "search", '{"query": 5}'),
    ],
    ids=["bad json", "no such tool", "invented passage", "code", "wrong type"],
)
async def test_two_broken_requests_in_a_row_fall_back_to_the_first_search(
    broken: ToolCall,
) -> None:
    tools = StubTools({"ok": [passage("b")]})
    llm = script([call("search", query="ok")], [broken], [broken])
    outcome, _ = await run(llm, tools)
    assert outcome.failed and outcome.trace[-1] == Step("failed")
    assert [s.chunk_id for s in outcome.passages] == ["a"]
    assert [s.chunk_id for s in outcome.seen] == ["a", "b"]  # it was still shown


async def test_one_broken_request_is_explained_to_the_model_and_research_goes_on() -> None:
    tools = StubTools({"ok": [passage("b")]})
    llm = script([ToolCall("1", "search", "{")], [call("search", query="ok")])
    outcome, _ = await run(llm, tools)
    assert not outcome.failed and [s.chunk_id for s in outcome.passages] == ["a", "b"]
    assert llm.calls[1][-1].content.startswith("That did not work")


async def test_a_call_that_lost_its_name_is_recognised_by_its_arguments() -> None:
    """Seen with a hosted Mistral model: the tool's name arrives as text and the call without one.
    A provider refuses the whole conversation if such a call is sent back to it."""
    tools = StubTools({"ok": [passage("b")]})
    llm = script([ToolCall("1", "", '{"query": "ok"}')])
    outcome, _ = await run(llm, tools)
    assert tools.asked == ["ok"] and not outcome.failed
    turn = next(m for m in llm.calls[1] if m.tool_calls)
    assert [c.name for c in turn.tool_calls] == ["search"]


@pytest.mark.parametrize("name", ["", "search"], ids=["name lost", "name kept"])
async def test_text_after_a_calls_arguments_is_ignored(name: str) -> None:
    """Also seen with the hosted model: copied passage text runs on after the arguments."""
    tools = StubTools({"ok": [passage("b")]})
    llm = script(["search", ToolCall("1", name, '{"query": "ok"}```markdown\n[1] team charter')])
    outcome, _ = await run(llm, tools)
    assert tools.asked == ["ok"] and not outcome.failed
    turn = next(m for m in llm.calls[1] if m.tool_calls)
    assert turn.content == "" and turn.tool_calls[0].arguments == '{"query": "ok"}'


@pytest.mark.parametrize("name", ["", "drop tables", "x" * 80], ids=["empty", "spaces", "long"])
async def test_a_call_no_provider_would_take_back_is_left_out(name: str) -> None:
    llm = script([ToolCall("1", name, '{"zzz": 1}')])
    outcome, _ = await run(llm, StubTools())
    assert len(llm.calls) == 1 and outcome.calls == 0 and not outcome.failed


async def test_a_model_that_cannot_be_reached_leaves_the_first_search() -> None:
    def fail(_m: list[ChatMessage]) -> str:
        raise LLMError("llm_unavailable", "no")

    outcome, _ = await run(FakeLLM(reply=fail), StubTools())
    assert outcome.failed and [s.chunk_id for s in outcome.passages] == ["a"]


async def test_the_time_limit_keeps_what_was_gathered() -> None:
    class Slow(StubTools):
        async def search(self, query: str) -> list[Source]:
            if query == "slow":
                await asyncio.sleep(5)
            return [passage("b")]

    llm = script([call("search", query="fast")], [call("search", query="slow")])
    outcome, _ = await run(llm, Slow(), limits=Limits(seconds=0.5))
    assert outcome.trace[-1] == Step("limit", "time") and not outcome.failed
    assert [s.chunk_id for s in outcome.passages] == ["a", "b"]


async def test_the_token_limit_stops_before_the_call_that_would_pass_it() -> None:
    llm = FakeLLM(reply=lambda _m: [call("search", query="x")])
    outcome, _ = await run(llm, StubTools(), limits=Limits(tokens=13_000, calls=50))
    assert outcome.trace[-1] == Step("limit", "tokens")
    assert outcome.prompt_tokens + outcome.completion_tokens <= 13_000 - 11_500
    assert len(llm.calls) < 10


async def test_losing_your_place_is_not_treated_as_a_failure_to_fall_back_from() -> None:
    class Gone(StubTools):
        async def search(self, query: str) -> list[Source]:
            raise AccessLost

    with pytest.raises(AccessLost):
        await run(script([call("search", query="x")]), Gone())


async def test_stopping_the_answer_stops_the_model_call_and_keeps_the_count() -> None:
    cancelled = asyncio.Event()

    class Hanging(StubTools):
        async def search(self, query: str) -> list[Source]:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return []

    llm = script([call("calculate", expression="1+1")], [call("search", query="x")])
    outcome = Outcome()
    steps = research(llm, Hanging(), "Who?", [], [passage("a")], Limits(), outcome)
    assert (await anext(steps)).tool == "calculate"
    await asyncio.sleep(0.1)
    await steps.aclose()
    assert cancelled.is_set() and outcome.prompt_tokens > 0
    assert [s.chunk_id for s in outcome.passages] == ["a"]


async def test_nothing_is_sent_to_langsmith_even_when_the_environment_asks_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[str] = []

    class Collector(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append(self.path)
            self.rfile.read(int(self.headers.get("content-length") or 0))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        do_POST = do_PATCH = do_GET

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Collector)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for name, value in (
            ("LANGSMITH_TRACING", "true"),
            ("LANGCHAIN_TRACING_V2", "true"),
            ("LANGSMITH_API_KEY", "not-a-real-key"),
            ("LANGSMITH_ENDPOINT", f"http://127.0.0.1:{server.server_port}"),
        ):
            monkeypatch.setenv(name, value)
        from langsmith import utils

        utils.get_env_var.cache_clear()  # it remembers what the environment said
        assert utils.tracing_is_enabled()
        outcome, _ = await run(script([call("calculate", expression="1+1")]), StubTools())
        await asyncio.sleep(2)  # tracing posts from a background thread
        assert outcome.calls == 1 and requests == []
    finally:
        utils.get_env_var.cache_clear()
        server.shutdown()


async def test_the_default_fake_model_searches_once_so_the_path_can_be_tried_without_a_model() -> (
    None
):
    outcome, _ = await run(FakeLLM(), StubTools())
    assert outcome.trace == [Step("search", "Who?", 0)] and not outcome.failed


def test_the_answer_keeps_every_step_of_a_chain_and_drops_surrounding_text_first() -> None:
    def sized(name: str, chars: int, wide: int = 0) -> Source:
        return passage(name, "x" * chars, "y" * wide if wide else None)

    seed = [sized(f"s{i}", 2900, 8000) for i in range(6)]  # about 1,000 tokens each
    finds = [[sized("f1", 2900), sized("f2", 2900)], [sized("g1", 2900)]]
    got = fit(seed, finds, budget=5000)
    # Half for the first search, then the best of each search before anyone's second best.
    assert [s.chunk_id for s in got] == ["s0", "s1", "f1", "g1", "f2"]
    assert [s.n for s in got] == [1, 2, 3, 4, 5]
    assert all(s.context is None for s in got)  # no room for surrounding text
    # With nothing else found, the first search has the whole budget and widens its best.
    alone = fit(seed, [], budget=8000)
    assert [s.chunk_id for s in alone][:3] == ["s0", "s1", "s2"]
    assert alone[0].context is not None
    assert fit([], [], budget=10) == []


async def test_characters_a_database_cannot_hold_are_taken_out_of_a_query() -> None:
    tools = StubTools()
    outcome, _ = await run(script([call("search", query="Heron\x00 \udc00team")]), tools)
    assert tools.asked == ["Heron team"]
    assert outcome.trace[0].detail == "Heron team"


class LongTitles(StubTools):
    async def list_documents(self, words: str) -> tuple[list[tuple[uuid.UUID, str]], bool]:
        return [(uuid.UUID(int=i), f"{i:02} " + "t" * 297) for i in range(20)], True


async def test_the_notes_handed_to_the_answer_are_capped() -> None:
    turns = [[call("list_documents", words=str(i))] for i in range(6)]
    outcome, _ = await run(script(*turns), LongTitles())
    assert outcome.calls == 6
    assert 0 < sum(map(len, outcome.notes)) <= NOTES_TOKENS * CHARS_PER_TOKEN


async def test_earlier_turns_count_against_the_token_limit() -> None:
    history = [ChatMessage("user", "x" * int(12_000 * CHARS_PER_TOKEN))]
    llm, outcome = script([call("search", query="a")]), Outcome()
    limits = Limits(tokens=25_000)
    [s async for s in research(llm, StubTools(), "q", history, [passage("s")], limits, outcome)]
    assert llm.calls == [] and outcome.trace == [Step("limit", "tokens")]


async def test_earlier_turns_leave_less_room_for_passages_in_a_small_window() -> None:
    history = [ChatMessage("user", "x" * int(3000 * CHARS_PER_TOKEN))]
    seed = [passage(f"p{i}", "y" * int(500 * CHARS_PER_TOKEN)) for i in range(10)]
    limits = Limits(window=8000, answer_budget=5000)
    outcome = Outcome()
    [s async for s in research(script(), StubTools(), "q", history, seed, limits, outcome)]
    used = sum(len(s.text) for s in outcome.passages) / CHARS_PER_TOKEN
    assert 0 < used <= 8000 - 3000 - 1500 - NOTES_TOKENS


class SecondCallDies(FakeLLM):
    """Reports what the first call cost and never says what the second did."""

    async def stream(self, messages: list[ChatMessage], tools: Any = ()) -> Any:
        self.calls.append(list(messages))
        if len(self.calls) > 1:
            raise LLMError("llm_timeout", "The answer took too long.")
        yield call("search", query="a")
        yield Usage(prompt_tokens=10, completion_tokens=5, cost=0.01)


async def test_a_call_that_never_reported_leaves_the_cost_unknown_and_marked() -> None:
    outcome, _ = await run(SecondCallDies(), StubTools())
    assert outcome.cost is None and outcome.estimated


async def test_a_run_that_reports_everything_is_not_marked_as_estimated() -> None:
    outcome, _ = await run(script(), StubTools())
    assert not outcome.estimated


async def test_a_failed_run_leaves_no_notes_behind() -> None:
    bad = [ToolCall("1", "nothing", "{}")]
    llm = script([call("calculate", expression="1 + 1")], bad, bad)
    outcome, _ = await run(llm, StubTools())
    assert outcome.failed and outcome.notes == []


class Gone(StubTools):
    async def check(self) -> None:
        raise AccessLost


async def test_the_calculator_also_waits_on_the_membership_check() -> None:
    with pytest.raises(AccessLost):
        await run(script([call("calculate", expression="1 + 1")]), Gone())
