# ADR 0011: Ingestion and search pipeline

Status: accepted (2026-12-23)

Flow: an upload is validated by content (extension plus magic bytes, UTF-8 for text, a well-formed zip for DOCX), stored in object storage, and recorded as a document version with one ingestion job. The API queues the job after its transaction commits. A worker claims the job with a conditional UPDATE, parses with hard limits (500 pages, 100 MB expanded, 5 M characters), splits the text into passages of at most about 1,200 characters with a small overlap, embeds them, writes them to Postgres, indexes them in OpenSearch with their readers, and promotes the version.

Why it is safe to repeat: the claim only succeeds for a queued job or one whose lease expired, chunk ids are derived from the version id and ordinal, and promotion only moves a document to a newer version. A duplicate delivery does nothing. A worker killed mid-job leaves an expired lease, and the maintenance loop re-sends the job. A lost enqueue is recovered the same way. Corrupt or unsupported files fail once with a short code instead of retrying. Anything else retries up to five times.

Search: BM25 and k-NN run with the tenant and the caller's principals (user, groups, workspace) as a filter inside each query, then reciprocal rank fusion merges them. The k-NN filter sits inside the query clause, so a caller with narrow access still gets a full page. This was tested against a real index: 40 closer chunks the caller cannot read do not crowd out the 3 they can. The index is a prefilter only. Before returning anything, Postgres is asked whether the caller can read the document, whether it is active, and whether the chunk belongs to the current version. A test that makes the index lie (lists a user who has no grant) confirms nothing leaks.

Engine and model: Lucene HNSW with cosine similarity (the engine that supports filtering natively; chosen over Faiss for that reason, with no benchmark yet beyond the small test corpus). Embeddings come from `BAAI/bge-small-en-v1.5` (384 dimensions) through fastembed on CPU, behind an `Embedder` interface. A hash-based embedder is used in tests and CI. Changing the model means a new index name and a rebuild.

Limits kept for later: scanned PDFs (no OCR), password-protected files, tables are flattened to text, superseded versions are not searchable, and original files are kept after a document is deleted (purge is not built).
