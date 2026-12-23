# ADR 0008: Vector search with in-query filtering

Status: accepted (2026-12-22)

Decision: tenant and ACL filters live inside the k-NN query clause (efficient filtering) rather than after it, because post-filtering can return fewer than k results for users with narrow access. Engine: Lucene HNSW (decided in Phase 2, see ADR 0011). OpenSearch is pinned (3.5.0 at the start) and the version recorded with every evaluation run.
