# RAG foundations mapped to Atlas Knowledge

This maps every topic in a set of RAG foundations notes to what the project does today, and says what to build next and how to check that it helped. It is a working plan. Nothing here is built unless the "Today" column says so.

A note on the stack. The notes teach Qdrant. Atlas uses OpenSearch, which does the same jobs: an index is a collection, a chunk document is a point, and its fields are the payload. Both use HNSW. We keep OpenSearch because it also gives us BM25 in the same query, and nothing in the notes argues for switching.

## Already built

| Topic in the notes | Today in Atlas |
|---|---|
| Indexing and querying pipelines | Upload, parse, chunk, embed, index in the worker. Search and answer at request time. |
| Parsing | PDF, Word, Excel, PowerPoint, HTML, CSV, JSON, e-mail, Markdown, text and source parsers keep heading path and position. Files are read in a separate container, and the document panel shows the extracted text. |
| Metadata | Each chunk carries tenant, document, section, page and the principals allowed to read it. |
| Chunking with overlap | Paragraph and sentence boundaries, 1,200 characters, 150 overlap (`ingestion/chunking.py`). |
| Embeddings, dimensions | `BAAI/bge-small-en-v1.5`, 384 numbers per chunk, normalised. |
| Document and query embeddings | Separate `embed_documents` and `embed_query`; the query path uses fastembed's `query_embed`. |
| Same model for both sides | The index records its embedding model and refuses a different one. A new model needs a new index and `python -m atlas.reindex`. |
| Cosine similarity | `cosinesimil` space, scores mapped to 0..1 so higher is always better. |
| HNSW | OpenSearch Lucene engine, default `m` and `ef_construction`. Not tuned and not measured. |
| Top-K | Search returns up to 25 hits; answers use a token budget over de-duplicated passages. |
| Filtering with vector search | Tenant and principal filters sit inside the k-NN clause, with a Postgres recheck. This is the strongest part of the project. |
| Hybrid search | BM25 and vector results fused by reciprocal rank (`api/v1/search.py`). |
| Evaluation | Recall@K, MRR, nDCG on retrieval; pass rates, citation and leak checks on answers. |
| Enterprise and multi-tenant RAG | Row-level security, ACL filters, adversarial tests, audit log. |

## Gaps the notes point at

### 1. Measure what we only assume

The notes say again and again to measure instead of guess. We haven't measured several things.

**ANN recall against exact search.** Build a check that runs the same queries through OpenSearch's approximate k-NN and through brute force, and reports recall@K. `MemoryIndex` already does brute force with the same filter rules, so the baseline exists. At 160 passages the answer will be 1.0 and prove nothing, so the check needs a synthetic corpus of 50,000 to 200,000 chunks. Generate it with the hash embedder or random unit vectors, plus ACLs that look like real ones.

**Recall under a selective ACL filter.** The notes warn that very selective filters can slow or weaken filtered search. For us that is the normal case: one user may be allowed to read 1% of a large workspace. Measure recall and latency while a user sees 100%, 10% and 1% of the corpus. This is a more interesting result than anything about Qdrant, because it is specific to permission-aware search.

**HNSW settings.** Sweep `ef_search` (and `m`, `ef_construction` at index build) on the synthetic corpus and record recall, latency and memory. Write the chosen values into the index mapping and an ADR with the numbers.

**Memory cost.** Add the dimension arithmetic to `docs/performance.md`: 384 numbers is about 1.5 KB per chunk. Then test whether OpenSearch 3.5's compression options (scalar or binary quantization, disk mode) cut memory without losing recall on the same synthetic set. Which options the Lucene engine in 3.5 offers has not been checked yet, so that comes first.

**K and chunk size.** Extend `retrieval_run.py` to sweep K (3, 5, 10, 20) and chunk size (500, 800, 1,200, 1,800 characters). The datasets are small, so also add a harder retrieval set with near-duplicate documents (see item 3).

**Lost in the middle.** Test passage order in the prompt: best passage first, best at the edges, or plain rank order. Score with the existing answer evaluation.

### 2. Retrieval quality upgrades the notes mention

**Contextual retrieval** (the Anthropic case study the notes link). Before embedding, add a short sentence per chunk saying where it sits in its document ("This passage is from the 2025 expenses policy, section on travel"). Store it with the chunk and index it in both BM25 and the vector. It costs one model call per chunk at ingestion, so use the cached-document trick, run it in the worker, and make it optional per workspace. Check it with the retrieval evaluation: it should lift recall on chunks that lose meaning outside their document.

**A real reranker.** The reranker is an empty hook (`rag/rerank.py`). Add a cross-encoder behind the same interface, for example `BAAI/bge-reranker-base` through fastembed or ONNX, applied to the top 30 fused results. It must run after the permission filter, never before. Measure recall@5, nDCG and added latency.

**Query rewriting.** Rewrite follow-up questions using chat history ("and for contractors?") into a standalone query before search. The history code already exists in `rag/history.py`. Evaluate on a new set of follow-up questions.

### 3. Better evaluation data

The notes name RAGAs: retrieval relevance, context quality, faithfulness, answer quality. Our datasets are small and the stronger models score near 100%, so results can't separate approaches. Add a v4 set with the cases that stress each upgrade above: near-duplicate policies, questions that need a heading for context, multi-document questions, follow-ups, and questions where the permitted answer differs between two users. Add an LLM-judged faithfulness score, and keep the existing string checks as the hard gate.

### 4. Parsing and chunking depth

Show parsed text before it is chunked. A "preview parsed text" view on the Processing page follows the notes' advice to read parsed pages with your own eyes. After that, in order of value: header and footer removal for PDFs, table extraction that keeps rows together, HTML and email input, token-based chunk sizing, and parent-child chunks (retrieve the small chunk, send its section to the model). OCR and multilingual retrieval are in the spec's post-MVP list and can stay there.

### 5. Graph RAG

The notes list it as an option. The recommendation is to leave it out. It earns its cost on large corpora where questions need whole-collection themes, and ours has 50 documents. Say so in an ADR, with the reason, and revisit if a corpus appears that needs it.

### 6. Agentic layer

The notes stop before agents, so this part goes beyond them. Once the measured baseline in items 1 to 3 exists, add an optional "research" answer mode that can plan, search several times and combine documents, with every search going through the same permission-filtered path. The test that matters is whether it beats single-shot answering on multi-document questions by enough to justify its time and cost. That needs a stronger model than the local `qwen3.5:4b`.

## Suggested order

1. Synthetic scale corpus, then ANN recall, filtered recall and HNSW settings (item 1). It reuses the load-test and evaluation tooling, takes the least new code, and produces results specific to permission-aware search.
2. The v4 dataset (item 3), because everything after it needs it.
3. Reranker, query rewriting, contextual retrieval (item 2), each measured on v4 and kept only if it helps.
4. Parsed-text preview and parsing depth (item 4).
5. The agentic mode (item 6), judged against the improved baseline.
