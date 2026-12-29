"""Language model providers behind one small interface.

A provider streams text, and any tools it wants to use, and ends with a `Usage`. Three backends:

- `FakeLLM` is deterministic and scriptable, so tests and CI need no model.
- `OllamaLLM` uses Ollama's native chat API. Thinking is switched off per request (Qwen3 models
  otherwise spend most of their time reasoning) and the context size is set explicitly, so a long
  prompt is not silently cut off.
- `OpenAICompatLLM` speaks the OpenAI chat protocol, which covers OpenRouter and most hosts.

Timeouts are separate: connecting is quick, the first token can take a minute when a local model
is cold, and a whole answer has a hard ceiling. The upstream request is closed when the caller
stops iterating, so a client that disconnects does not leave the model working.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from atlas.config import Settings
from atlas.observability.spans import traced_stream


@dataclass(frozen=True)
class ToolCall:
    """The model asking for a tool. `arguments` is the JSON text it wrote, not yet trusted."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class ChatMessage:
    role: str  # "system", "user", "assistant" or "tool"
    content: str
    tool_calls: tuple[ToolCall, ...] = ()  # what an assistant turn asked for
    tool_call_id: str = ""  # on a "tool" turn: the call it answers
    tool_name: str = ""


# A tool as the model is told about it: name, description and a JSON schema of its parameters.
ToolSpec = dict[str, Any]


def _functions(tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    return [{"type": "function", "function": t} for t in tools]


@dataclass
class Usage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost: float | None = None  # dollars, when the provider reports it


class LLMError(Exception):
    """The model could not produce an answer. `code` is stable and safe to show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class LLM(Protocol):
    model: str

    def stream(
        self, messages: list[ChatMessage], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[str | ToolCall | Usage]: ...


async def collect(llm: LLM, messages: list[ChatMessage]) -> tuple[str, Usage]:
    text: list[str] = []
    usage = Usage()
    async for item in traced_stream(llm, messages):
        if isinstance(item, Usage):
            usage = item
        elif isinstance(item, str):
            text.append(item)
    return "".join(text), usage


class FakeLLM:
    """Scriptable model for tests. `reply` maps the prompt to the full answer text."""

    def __init__(
        self,
        reply: Callable[[list[ChatMessage]], str | list[ToolCall]] | None = None,
        *,
        chunk: int = 12,
        delay: float = 0.0,
        fail_after: int | None = None,
        model: str = "fake-1",
    ) -> None:
        self.model = model
        self._reply = reply or _quote_first_passage
        self._chunk = chunk
        self._delay = delay
        self._fail_after = fail_after
        self.calls: list[list[ChatMessage]] = []
        self.tools: list[list[ToolSpec]] = []  # what was offered on each call

    async def stream(
        self, messages: list[ChatMessage], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[str | ToolCall | Usage]:
        self.calls.append(list(messages))
        self.tools.append(list(tools))
        reply = self._reply(messages)
        if tools and self._reply is _quote_first_passage:
            reply = _one_search(messages)
        calls, text = (reply, "") if isinstance(reply, list) else ([], reply)
        for call in calls:
            if self._delay:
                await asyncio.sleep(self._delay)
            yield call
        sent = 0
        for i in range(0, len(text), self._chunk):
            if self._delay:
                await asyncio.sleep(self._delay)
            piece = text[i : i + self._chunk]
            if self._fail_after is not None and sent + len(piece) > self._fail_after:
                raise LLMError("llm_failed", "The model stopped responding.")
            sent += len(piece)
            yield piece
        yield Usage(
            prompt_tokens=sum(len(m.content) for m in messages) // 4, completion_tokens=sent // 4
        )


# A test puts this word in a question to get a refusal. The search can't be relied on for that with
# the hash embedder, which finds something for almost any words.
UNANSWERABLE = "atlasnoanswer"


def _quote_first_passage(messages: list[ChatMessage]) -> str:
    """Default fake: answers with the first numbered passage, cited."""
    body = messages[-1].content
    marker = body.find("[1]")
    if marker < 0 or UNANSWERABLE in body:
        return "NO_ANSWER"
    lines = [x.strip() for x in body[marker + 3 :].strip().splitlines() if x.strip()]
    line = lines[1] if len(lines) > 1 else lines[0]  # the first line is the title
    return f"{line[:200]} [1]"


def _one_search(messages: list[ChatMessage]) -> str | list[ToolCall]:
    """Default fake in research mode: searches the question once, then is done, so that the whole
    path can be exercised without a model."""
    if any(m.role == "tool" for m in messages):
        return "DONE"
    asked = messages[-1].content.partition("<question>")[2].partition("</question>")[0].strip()
    return [ToolCall("fake-1", "search", json.dumps({"query": asked}))]


class _Timeouts:
    def __init__(self, settings: Settings) -> None:
        self.connect = settings.llm_connect_timeout
        self.first_token = settings.llm_first_token_timeout
        self.idle = settings.llm_idle_timeout
        self.total = settings.llm_total_timeout


async def _lines(
    client: httpx.AsyncClient, request: httpx.Request, t: _Timeouts
) -> AsyncIterator[str]:
    """Response lines with a longer wait for the first one than for the rest."""
    try:
        response = await client.send(request, stream=True)
    except httpx.ConnectError as exc:
        raise LLMError("llm_unavailable", "The language model is not reachable.") from exc
    except httpx.TimeoutException as exc:
        raise LLMError("llm_timeout", "The language model did not respond in time.") from exc
    except httpx.HTTPError as exc:
        raise LLMError("llm_failed", "The connection to the model failed.") from exc
    try:
        if response.status_code != 200:
            raise LLMError(
                "llm_unavailable", f"The language model returned {response.status_code}."
            )
        iterator = response.aiter_lines().__aiter__()
        wait = t.first_token
        while True:
            try:
                line = await asyncio.wait_for(iterator.__anext__(), wait)
            except StopAsyncIteration:
                return
            except (TimeoutError, httpx.TimeoutException) as exc:
                raise LLMError("llm_timeout", "The language model stopped responding.") from exc
            except httpx.TransportError as exc:
                raise LLMError("llm_failed", "The connection to the model was lost.") from exc
            wait = t.idle
            if line:
                yield line
    finally:
        await response.aclose()


def _object(arguments: str) -> dict[str, Any]:
    """Arguments as an object, for providers that want one. Broken ones become empty."""
    try:
        value = json.loads(arguments)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


class OllamaLLM:
    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._transport = transport
        self.model = settings.llm_model
        self._base = settings.llm_base_url.rstrip("/")
        self._t = _Timeouts(settings)
        self._options = {
            "temperature": 0,
            "num_ctx": settings.llm_num_ctx,
            "num_predict": settings.llm_max_tokens,
        }
        self._keep_alive = settings.llm_keep_alive

    @staticmethod
    def _message(m: ChatMessage) -> dict[str, Any]:
        out: dict[str, Any] = {"role": m.role, "content": m.content}
        if m.tool_calls:
            out["tool_calls"] = [
                {"function": {"name": c.name, "arguments": _object(c.arguments)}}
                for c in m.tool_calls
            ]
        if m.tool_name:
            out["tool_name"] = m.tool_name
        return out

    async def stream(
        self, messages: list[ChatMessage], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[str | ToolCall | Usage]:
        body = {
            "model": self.model,
            "messages": [self._message(m) for m in messages],
            "stream": True,
            "think": False,
            "keep_alive": self._keep_alive,
            "options": self._options,
        }
        if tools:
            body["tools"] = _functions(tools)
        asked = 0
        timeout = httpx.Timeout(
            connect=self._t.connect, read=self._t.first_token, write=10.0, pool=5.0
        )
        async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
            request = client.build_request("POST", f"{self._base}/api/chat", json=body)
            deadline = time.monotonic() + self._t.total
            async for line in _lines(client, request, self._t):
                if time.monotonic() > deadline:
                    raise LLMError("llm_timeout", "The answer took too long.")
                try:
                    item = json.loads(line)
                except ValueError as exc:
                    raise LLMError("llm_failed", "The model sent an unreadable reply.") from exc
                if item.get("error"):
                    raise LLMError("llm_failed", "The model reported an error.")
                message = item.get("message") or {}
                piece = message.get("content")
                if piece:
                    yield piece
                for call in message.get("tool_calls") or []:
                    function = call.get("function") or {}
                    asked += 1
                    yield ToolCall(
                        f"call_{asked}",
                        str(function.get("name") or ""),
                        json.dumps(function.get("arguments") or {}),
                    )
                if item.get("done"):
                    yield Usage(item.get("prompt_eval_count"), item.get("eval_count"))
                    return


class OpenAICompatLLM:
    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._transport = transport
        self.model = settings.llm_model
        self._base = settings.llm_base_url.rstrip("/")
        self._key = settings.llm_remote_api_key
        self._t = _Timeouts(settings)
        self._max_tokens = settings.llm_max_tokens

    @staticmethod
    def _message(m: ChatMessage) -> dict[str, Any]:
        out: dict[str, Any] = {"role": m.role, "content": m.content}
        if m.tool_calls:
            out["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    # Only a proper object goes back: providers refuse anything else.
                    "function": {"name": c.name, "arguments": json.dumps(_object(c.arguments))},
                }
                for c in m.tool_calls
            ]
        if m.tool_call_id:
            out["tool_call_id"] = m.tool_call_id
        return out

    async def stream(
        self, messages: list[ChatMessage], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[str | ToolCall | Usage]:
        body = {
            "model": self.model,
            "messages": [self._message(m) for m in messages],
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": 0,
            "max_tokens": self._max_tokens,
        }
        if tools:
            body["tools"] = _functions(tools)
        calls: dict[int, dict[str, str]] = {}  # by index: each arrives in pieces
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        timeout = httpx.Timeout(
            connect=self._t.connect, read=self._t.first_token, write=10.0, pool=5.0
        )
        usage = Usage()
        async with httpx.AsyncClient(
            timeout=timeout, headers=headers, transport=self._transport
        ) as client:
            request = client.build_request("POST", f"{self._base}/chat/completions", json=body)
            deadline = time.monotonic() + self._t.total
            async for line in _lines(client, request, self._t):
                if time.monotonic() > deadline:
                    raise LLMError("llm_timeout", "The answer took too long.")
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    item = json.loads(payload)
                except ValueError as exc:
                    raise LLMError("llm_failed", "The model sent an unreadable reply.") from exc
                if item.get("error"):
                    raise LLMError("llm_failed", "The model reported an error.")
                for choice in item.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        yield piece
                    for part in delta.get("tool_calls") or []:
                        call = calls.setdefault(
                            int(part.get("index") or 0), {"id": "", "name": "", "arguments": ""}
                        )
                        function = part.get("function") or {}
                        call["id"] = call["id"] or str(part.get("id") or "")
                        call["name"] += str(function.get("name") or "")
                        call["arguments"] += str(function.get("arguments") or "")
                if item.get("usage"):
                    u = item["usage"]
                    cost = u.get("cost")
                    usage = Usage(
                        u.get("prompt_tokens"),
                        u.get("completion_tokens"),
                        float(cost) if isinstance(cost, int | float) else None,
                    )
        for index, call in sorted(calls.items()):
            yield ToolCall(call["id"] or f"call_{index + 1}", call["name"], call["arguments"])
        yield usage


def make_llm(settings: Settings, model: str | None = None) -> LLM:
    if model and model != settings.llm_model:
        settings = settings.model_copy(update={"llm_model": model})
    provider = settings.llm_provider
    if provider == "fake":
        return FakeLLM()
    if provider == "ollama":
        return OllamaLLM(settings)
    if provider == "openai":
        return OpenAICompatLLM(settings)
    raise ValueError(f"Unknown LLM provider: {provider}")
