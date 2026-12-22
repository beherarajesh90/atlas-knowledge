# ADR 0007: OpenTelemetry first, Langfuse optional

Status: accepted (2026-12-22)

Decision: structured JSON logs with request and trace IDs; OpenTelemetry traces from the API and worker to Jaeger in the default stack; Prometheus and Grafana join when metrics arrive. Langfuse is an optional Compose profile for LLM-level traces because self-hosting it needs seven services and roughly 8 GiB for ClickHouse alone. Document text never goes into logs or traces unredacted.
