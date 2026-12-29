"""OpenTelemetry setup. Exports only when an OTLP endpoint is configured."""

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from atlas import __version__
from atlas.config import Settings


def setup_provider(settings: Settings) -> TracerProvider:
    """Used by the API and the worker."""
    resource = Resource.create(
        {
            "service.name": settings.otel_service_name,
            "service.version": __version__,
            "deployment.environment": settings.environment,
        }
    )
    provider = TracerProvider(resource=resource)
    if settings.otel_endpoint:
        exporter = OTLPSpanExporter(endpoint=f"{settings.otel_endpoint.rstrip('/')}/v1/traces")
        provider.add_span_processor(BatchSpanProcessor(exporter))
    # The global provider can be set once per process. create_app() may run more than once in tests.
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        trace.set_tracer_provider(provider)
    return provider


def setup_tracing(app: FastAPI, settings: Settings) -> None:
    provider = setup_provider(settings)
    # Liveness is excluded from traces. Readiness stays in: the Phase 0 exit check uses it.
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls="health/live")
