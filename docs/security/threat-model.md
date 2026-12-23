# Threat model (Phase 0 draft)

Scope: the Atlas Knowledge platform as described in the specification. This is a working document. Each phase adds the tests that prove its controls, and nothing here claims a certification.

## Assets

Tenant documents and their derived chunks and embeddings. Conversation history. Access policy (groups, ACLs). Audit log. Provider credentials. User identities.

## Actors

Authenticated employee, knowledge manager, workspace admin, auditor. Another tenant's user. Anonymous internet user. A malicious uploader. Author of a document that contains hostile instructions. A compromised dependency or model provider.

## Trust boundaries

Browser to API. API to Postgres, OpenSearch, Redis and object storage. Worker to parsers (untrusted file content). API to model providers (outbound data). Retrieved document text to the prompt (untrusted data inside a trusted prompt).

## Threats and planned controls

Cross-tenant read. Controls: tenant_id everywhere, row-level security with a NOBYPASSRLS role, tenant-scoped repositories, mandatory tenant filter in the search query builder. Proof: adversarial tests in Phase 1 and Phase 5.

Cross-group read inside a tenant. Controls: ACL principals on chunks, filter inside the search query, Postgres recheck before rerank and generation. Proof: revoke-then-query test measures lag.

Existence leaks. Controls: 404 for hidden resources, hash comparison scoped to one tenant and document, no restricted counts, facets, suggestions or timing differences. Proof: dedicated tests per channel.

Prompt injection in documents. Controls: retrieved text is delimited untrusted data, the system prompt never takes instructions from it, citations validated against the retrieved set, output escaped on render, no tools that act on records. Proof: injection cases in the eval and security suites.

Hostile uploads (oversized files, archive bombs, parser exploits). Controls: allowlist, size and expansion limits, content hashing, parsers in a resource-limited worker without network access, malware-scan hook. Proof: upload abuse tests.

Citation manipulation. Controls: citations reference chunk IDs, validated server-side, permission re-checked when a citation is opened.

Stale access after revoke or delete. Controls: Postgres recheck, soft delete then verified purge covering source, chunks, index entries, embeddings and cached excerpts.

Credential and secret leakage. Controls: environment or secret store only, write-only secret settings in the UI, secret scanning in CI, no secrets in logs, traces or error bodies.

Sensitive data in telemetry. Controls: redaction layer for traces and logs, question text stored only under tenant retention settings.

Denial of service and cost abuse. Controls: per-tenant and per-user rate limits, query cost caps, upload quotas, bounded retries, timeouts.

Supply chain. Controls: pinned dependencies, license and vulnerability scans in CI, lockfiles.

## Development stack caveats (known and accepted for local use only)

OpenSearch runs with its security plugin disabled and Keycloak runs in dev mode. All ports bind to 127.0.0.1. A deployment guide must enable OpenSearch security, TLS, Keycloak production mode and a managed secret store before any network exposure.

## Out of scope for now

Formal compliance certification, OCR, malware scanning engine (integration point only), multi-region failover.

## Uploads and search (added in Phase 2)

Malicious or oversized files. Type is decided from content, not the browser's label. Uploads are capped at 20 MB while being read, so memory use is bounded. Parsers refuse PDFs over 500 pages, encrypted PDFs, DOCX files that expand past 100 MB (zip bombs) and extracted text past 5 million characters. A file that fails parsing is marked failed once and never retried. Tests: `tests/test_parsing.py`, `tests/test_ingestion_api.py`. Not covered yet: virus scanning, and running parsers in a separate sandboxed process.

Stale or wrong search index. The index narrows candidates but never decides access. Every result is rechecked in Postgres for read permission, active status and current version, so a revoke applies at once even while the index lags. Test: an index that lists a user with no grant returns nothing for them.

Hostile text inside documents (prompt injection). Passages are returned as data. The evaluation corpus includes a runbook with an embedded instruction; the generation step in Phase 3 must treat retrieved text as untrusted.

Cross-workspace results. Every index query filters on the tenant, and chunk rows are under row-level security. Test: a user in another workspace gets nothing for the same words.
