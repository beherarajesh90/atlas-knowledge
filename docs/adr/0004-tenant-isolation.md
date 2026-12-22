# ADR 0004: Tenant isolation layers

Status: accepted (2026-12-22)

Decision: tenant_id on every tenant-owned table with composite foreign keys; Postgres row-level security with a non-superuser, NOBYPASSRLS runtime role and a per-request tenant setting; repositories that cannot be constructed without a tenant context; one shared OpenSearch index with routing by tenant and a single query builder that cannot run without tenant and ACL filters.

Alternative considered: an index per tenant. It isolates better and allows per-tenant deletion, but multiplies shards and operational load. Revisit if tenant count or size justifies it.

Roles: atlas_admin (bootstrap only), atlas_owner (migrations), atlas_app (runtime). See infra/docker/postgres-init.sh.
