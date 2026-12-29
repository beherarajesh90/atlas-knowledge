"""Spans for the steps that cost time or money: embedding, search, reranking and model calls.

They carry names, counts and time, never text. An exception is not recorded on a span, because
its message can quote what was being worked on; only a short error code is.

A span here is never made "current": model replies are streamed, and a current span held across
the pieces of a stream can't be released correctly.
"""

import contextlib
from collections.abc import AsyncIterator, Iterator
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

tracer = trace.get_tracer("atlas")


@contextlib.contextmanager
def span(name: str, **attributes: str | int) -> Iterator[Span]:
    current = tracer.start_span(name, attributes=attributes)
    try:
        yield current
    except Exception as exc:
        code = getattr(exc, "code", None)
        current.set_attribute("error.code", code if isinstance(code, str) else type(exc).__name__)
        current.set_status(Status(StatusCode.ERROR))
        raise
    finally:
        current.end()


async def traced_stream(llm: Any, *args: Any) -> AsyncIterator[Any]:
    """`llm.stream(*args)` inside a span that records the model and the tokens it reports."""
    with span("model.call", model=llm.model) as current:
        async for item in llm.stream(*args):
            for name in ("prompt_tokens", "completion_tokens"):
                count = getattr(item, name, None)
                if isinstance(count, int):
                    current.set_attribute(name, count)
            yield item
