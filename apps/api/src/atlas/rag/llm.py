"""Language model providers behind one small interface.

A provider streams text and ends with a `Usage`. Three backends:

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
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Protocol

import httpx

from atlas.config import Settings


@dataclass(frozen=True)
class ChatMessage:
    role: str  # "system", "user" or "assistant"
    content: str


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

    def stream(self, messages: list[ChatMessage]) -> AsyncIterator[str | Usage]: ...


async def collect(llm: LLM, messages: list[ChatMessage]) -> tuple[str, Usage]:
    text: list[str] = []
    usage = Usage()
    async for item in llm.stream(messages):
        if isinstance(item, Usage):
            usage = item
        else:
            text.append(item)
    return "".join(text), usage


class FakeLLM:
    """Scriptable model for tests. `reply` maps the prompt to the full answer text."""

    def __init__(
        self,
        reply: Callable[[list[ChatMessage]], str] | None = None,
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

    async def stream(self, messages: list[ChatMessage]) -> AsyncIterator[str | Usage]:
        self.calls.append(messages)
        text = self._reply(messages)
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


def _quote_first_passage(messages: list[ChatMessage]) -> str:
    """Default fake: answers with the first numbered passage, cited."""
    body = messages[-1].content
    marker = body.find("[1]")
    if marker < 0:
        return "NO_ANSWER"
    lines = [x.strip() for x in body[marker + 3 :].strip().splitlines() if x.strip()]
    line = lines[1] if len(lines) > 1 else lines[0]  # the first line is the title
    return f"{line[:200]} [1]"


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

    async def stream(self, messages: list[ChatMessage]) -> AsyncIterator[str | Usage]:
        body = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": True,
            "think": False,
            "keep_alive": self._keep_alive,
            "options": self._options,
        }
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
                piece = (item.get("message") or {}).get("content")
                if piece:
                    yield piece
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

    async def stream(self, messages: list[ChatMessage]) -> AsyncIterator[str | Usage]:
        body = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": 0,
            "max_tokens": self._max_tokens,
        }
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
                    piece = (choice.get("delta") or {}).get("content")
                    if piece:
                        yield piece
                if item.get("usage"):
                    u = item["usage"]
                    cost = u.get("cost")
                    usage = Usage(
                        u.get("prompt_tokens"),
                        u.get("completion_tokens"),
                        float(cost) if isinstance(cost, int | float) else None,
                    )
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
