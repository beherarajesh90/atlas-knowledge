# ADR 0006: SeaweedFS for S3-compatible storage

Status: accepted (2026-12-22)

MinIO's community edition stopped publishing container images in October 2025 and is in maintenance mode, so it is not a safe default for a new project.

Decision: SeaweedFS (Apache-2.0) behind a storage interface, with a local-disk adapter for tests. Access goes through the interface only, so the product can be swapped for a managed S3 service or another store by configuration.

Open item: confirm S3 API behavior (pre-signed URLs, multipart, server-side encryption) in Phase 2 before relying on it. If it falls short, the interface lets us change the product without touching callers.

Observed in Phase 0: SeaweedFS 4.59 starts healthy in Compose, and its S3 port returns 403 to anonymous requests when credentials are supplied through the environment. Signed access, multipart upload and encryption are not yet tested.
