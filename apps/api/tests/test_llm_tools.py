"""Tool calling: what each adapter sends, and what it makes of the reply."""

import json
from typing import Any

import httpx

from atlas.config import Settings
from atlas.rag.llm import ChatMessage, FakeLLM, OllamaLLM, OpenAICompatLLM, ToolCall, Usage

TOOL = {
    "name": "search",
    "description": "Search the documents.",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
}
HISTORY = [
    ChatMessage("user", "Who looks after Gatekey?"),
    ChatMessage("assistant", "", tool_calls=(ToolCall("a1", "search", '{"query": "Gatekey"}'),)),
    ChatMessage("tool", "Gatekey is looked after by Heron.", tool_call_id="a1", tool_name="search"),
]


def settings() -> Settings:
    return Settings(_env_file=None, llm_model="m", llm_base_url="http://model")  # type: ignore[call-arg]


async def run(llm: Any, tools: list[dict[str, Any]]) -> list[Any]:
    return [item async for item in llm.stream(HISTORY, tools)]


async def test_openai_tool_calls_arrive_in_pieces_and_are_put_together() -> None:
    sent: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        deltas = [
            {"index": 0, "id": "c1", "function": {"name": "search", "arguments": '{"que'}},
            {"index": 1, "id": "c2", "function": {"name": "search", "arguments": ""}},
            {"index": 0, "function": {"arguments": 'ry": "Heron"}'}},
            {"index": 1, "function": {"arguments": '{"query": "Wren"}'}},
        ]
        lines = [
            f"data: {json.dumps({'choices': [{'delta': {'tool_calls': [d]}}]})}" for d in deltas
        ]
        lines.append(f"data: {json.dumps({'choices': [], 'usage': {'prompt_tokens': 7}})}")
        lines.append("data: [DONE]")
        return httpx.Response(200, text="\n\n".join(lines))

    got = await run(OpenAICompatLLM(settings(), httpx.MockTransport(handler)), [TOOL])
    assert got[:2] == [
        ToolCall("c1", "search", '{"query": "Heron"}'),
        ToolCall("c2", "search", '{"query": "Wren"}'),
    ]
    assert isinstance(got[2], Usage) and got[2].prompt_tokens == 7
    assert sent["tools"] == [{"type": "function", "function": TOOL}]
    assert sent["messages"][1]["tool_calls"] == [
        {
            "id": "a1",
            "type": "function",
            "function": {"name": "search", "arguments": '{"query": "Gatekey"}'},
        }
    ]
    assert sent["messages"][2] == {
        "role": "tool",
        "content": "Gatekey is looked after by Heron.",
        "tool_call_id": "a1",
    }


async def test_ollama_tool_calls_are_read_and_sent_in_its_own_shape() -> None:
    sent: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        call = {"function": {"name": "search", "arguments": {"query": "Heron"}}}
        lines = [
            json.dumps({"message": {"content": "", "tool_calls": [call]}, "done": False}),
            json.dumps({"message": {"content": ""}, "done": True, "prompt_eval_count": 5}),
        ]
        return httpx.Response(200, text="\n".join(lines))

    got = await run(OllamaLLM(settings(), httpx.MockTransport(handler)), [TOOL])
    assert got[0] == ToolCall("call_1", "search", '{"query": "Heron"}')
    assert isinstance(got[1], Usage) and got[1].prompt_tokens == 5
    assert sent["tools"] == [{"type": "function", "function": TOOL}]
    # Ollama takes the arguments as an object, and names the tool instead of numbering the call.
    assert sent["messages"][1]["tool_calls"] == [
        {"function": {"name": "search", "arguments": {"query": "Gatekey"}}}
    ]
    assert sent["messages"][2] == {
        "role": "tool",
        "content": "Gatekey is looked after by Heron.",
        "tool_name": "search",
    }


async def test_arguments_that_are_not_an_object_are_not_sent_back() -> None:
    sent: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        return httpx.Response(200, text="data: [DONE]")

    turn = ChatMessage("assistant", "", tool_calls=(ToolCall("a1", "search", "{not json"),))
    llm = OpenAICompatLLM(settings(), httpx.MockTransport(handler))
    [item async for item in llm.stream([turn], [TOOL])]
    assert sent["messages"][0]["tool_calls"][0]["function"]["arguments"] == "{}"


async def test_a_request_without_tools_does_not_mention_them() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, text=json.dumps({"message": {"content": "hi"}, "done": True}))

    llm = OllamaLLM(settings(), httpx.MockTransport(handler))
    [item async for item in llm.stream([ChatMessage("user", "hi")])]
    assert "tools" not in sent[0]
    assert sent[0]["messages"] == [{"role": "user", "content": "hi"}]


async def test_the_fake_model_can_be_scripted_to_call_a_tool() -> None:
    llm = FakeLLM(reply=lambda m: [ToolCall("1", "search", "{}")])
    got = await run(llm, [TOOL])
    assert got[0] == ToolCall("1", "search", "{}") and isinstance(got[1], Usage)
    assert llm.tools == [[TOOL]]
