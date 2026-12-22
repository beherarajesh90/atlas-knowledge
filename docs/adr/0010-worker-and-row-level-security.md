# ADR 0010: Background work under row-level security

Status: accepted (2026-12-23), to be built in Phase 2

Problem: the runtime role `atlas_app` sees no rows until a tenant is set, but the outbox relay and the stuck-job sweeper work across tenants.

Decision: two narrow `SECURITY DEFINER` functions owned by `atlas_owner`: one claims a batch of due outbox rows and one lists stuck ingestion jobs. Each returns only ids and tenant ids. The worker then opens a normal session with `app.tenant_id` set to that row's tenant before it reads or writes anything else, so all content access stays under row-level security.

Index freshness: ACL edits, owner reassignment, document deletion and group deletion each write an outbox row in the same transaction as the change, so the search index is updated even if the request succeeds and the worker is down. Group membership changes write none, because group principals are resolved at query time. Postgres stays the source of truth: surviving chunk ids are rechecked against it before generation, so a revoke applies immediately even while the index lags.

Superseded document versions are not indexed.
