"""Spans around model work name the step and count tokens, and never carry text."""

# ruff: noqa: F811

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from atlas.config import get_settings
from atlas.ingestion.embeddings import make_embedder
from atlas.observability.spans import span
from atlas.rag.llm import FakeLLM
from test_answers import ask, doc_ready, org  # noqa: F401  (org is a fixture)

OURS = ("embed.query", "embed.documents", "search.index", "rerank", "model.call")


@pytest.fixture
def spans(client):  # type: ignore[no-untyped-def]
    """Depends on `client` so the app has set the tracer provider up."""
    exporter = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))  # type: ignore[attr-defined]
    return exporter


def ours(spans):  # type: ignore[no-untyped-def]
    return [s for s in spans.get_finished_spans() if s.name in OURS]


def everything_on(span_):  # type: ignore[no-untyped-def]
    events = [(e.name, dict(e.attributes or {})) for e in span_.events]
    return f"{span_.name} {dict(span_.attributes or {})} {events} {span_.status.description}"


async def test_the_steps_of_an_answer_are_traced_without_text(engine, runtime, org, spans) -> None:  # type: ignore[no-untyped-def]
    await doc_ready(engine, runtime, org)
    await ask(org["kim"], org["tenant"])
    made = ours(spans)
    assert {s.name for s in made} >= {"embed.documents", "embed.query", "search.index", "rerank"}
    call = next(s for s in made if s.name == "model.call")
    assert call.attributes["model"] == "fake-1" and call.attributes["completion_tokens"] > 0
    seen = " ".join(everything_on(s) for s in made).lower()
    for word in ("annual", "leave", "staff", "25 days"):
        assert word not in seen


async def test_a_failure_leaves_a_code_and_no_message(engine, runtime, org, spans) -> None:  # type: ignore[no-untyped-def]
    await doc_ready(engine, runtime, org)
    runtime.llm = FakeLLM(fail_after=0)
    await ask(org["kim"], org["tenant"])
    call = next(s for s in ours(spans) if s.name == "model.call")
    assert call.attributes["error.code"] == "llm_failed" and not call.events

    with pytest.raises(ValueError), span("rerank"):
        raise ValueError("a secret from a document")
    last = ours(spans)[-1]
    assert last.attributes["error.code"] == "ValueError"
    assert "secret" not in everything_on(last) and not last.events


def test_prefixes_change_the_index_model_id() -> None:
    base = get_settings().model_copy(update={"embedding_provider": "hash"})
    plain = make_embedder(base).model_id
    query = make_embedder(base.model_copy(update={"embedding_query_prefix": "query: "}))
    passage = make_embedder(base.model_copy(update={"embedding_passage_prefix": "query: "}))
    assert len({plain, query.model_id, passage.model_id}) == 3
    assert plain == f"hash-{base.embedding_dimension}"
