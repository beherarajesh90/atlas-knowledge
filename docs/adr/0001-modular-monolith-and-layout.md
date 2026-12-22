# ADR 0001: Modular monolith with one Python package

Status: accepted (2026-12-22)

The spec proposes apps/ plus many packages/. Splitting early adds import and release overhead with no scaling benefit.

Decision: one deployable backend package, `atlas`, under apps/api, with internal modules (authz, documents, ingestion, retrieval, generation, evaluation, observability). The API and worker are two entry points of the same image. apps/web holds the React app from Phase 1. Modules talk through explicit interfaces so a module can be extracted later if measurement justifies it.

Consequences: simple local development and one set of migrations. The module boundaries are enforced by review and import-lint rules, not by process boundaries.
