# ADR 0003: Document access model

Status: accepted (2026-12-22)

Decision: four roles (workspace admin, knowledge manager, employee, auditor). Document grants are allow-only, to a user, a group or an everyone-in-workspace principal, with permissions read, manage and own. New documents are private to the uploader. Admins manage access but have no implicit read of content; self-granting is allowed and audited. Auditors see metadata and access decisions, never answer or conversation text. Break-glass access is post-MVP.

Enforcement: each chunk carries its allowed principals and every query filters on them inside the search request. Surviving chunk IDs are rechecked against Postgres before reranking and generation, so a revoke applies immediately even if the index lags.
