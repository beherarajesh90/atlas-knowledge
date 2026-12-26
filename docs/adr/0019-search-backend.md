# 0019: OpenSearch stays the default search backend

Status: the default it chose was replaced in version 0.3.1 (ADR 0020). The measurements stand.

## Context

Version 0.3.0 adds Qdrant next to OpenSearch and measures both, to decide which one a new install should use. The rule was written and approved before anything was measured (`docs/design/0.3-measured-retrieval.md`): Qdrant becomes the default if it is not materially worse, and a tie goes to Qdrant because it is lighter to run. "Not materially worse" means all of these at 100,000 chunks, each engine at its fastest setting that reaches recall@10 of 0.95 at every visibility level: recall where a caller sees 1% or 10% within 0.01 of OpenSearch, p95 search time no more than 20% worse at any level, memory per chunk no more than 25% worse, at most 2 retrieval questions that only OpenSearch answers, identifier search at parity, and all permission tests passing.

## How it was measured

A generated corpus (seed 7) with real embeddings (`bge-small-en-v1.5`, 384 dimensions) at 50,000, 100,000 and 200,000 chunks. Recall is against an exact search of the same vectors under the same permissions. Callers see everything, or 25%, 10% or 1%, granted either across topics ("spread") or bunched into a few topics ("concentrated"). One engine at a time in Docker with 8 CPUs and 14 GB, on one Windows laptop with 16 logical cores. Raw files are in `evals/results/benchmark/`.

The text is synthetic. Real documents will cluster differently, so treat the numbers as a comparison of the two engines under the same conditions and not as what your corpus will get.

## Decision

OpenSearch stays the default. Qdrant stays supported and passes the same contract, permission and adversarial tests.

Qdrant's fastest setting that reached the recall bar was a forced graph (`m=32`, `ef_construction=200`, search effort 200, `full_scan_threshold=100`), compared with OpenSearch at `m=32`, `ef_construction=200`, search effort 200. Two builds of each:

| At 100,000 chunks | OpenSearch | Qdrant |
|---|---|---|
| Lowest recall@10 at any level | 0.970 and 0.972 | 0.953 and 0.958 |
| Recall@10, concentrated 10% | 0.998 and 0.998 | 0.962 and 0.964 |
| p95, everything visible | 6.3 and 6.6 ms | 9.0 and 8.3 ms |
| p95, spread 1% | 4.7 and 5.0 ms | 6.5 and 5.9 ms |
| p95, concentrated 10% | 9.9 and 10.0 ms | 8.5 and 7.6 ms |

It misses on recall and on identifier search, and those two decide it. Recall at concentrated 10% is 0.035 lower, where 0.01 was allowed (at spread 1% it is 0.992 and 0.974 against 1.000). And identifiers typed as separate words ("session timeout minutes") are found in the top 5 for 81.0% of 600 cases against 86.7%; 35 questions were answered only by OpenSearch and 1 only by Qdrant. Whole identifiers and numbers were found every time by both. The cause of that gap was not established. The second keyword route in the design (our own sparse vectors) was not built, since the other two misses had already decided the question.

Speed is weaker evidence. In the two builds above, p95 with everything visible was 26% to 43% slower than OpenSearch, where 20% was allowed. A later single run of the shipped OpenSearch configuration took 8.5 ms in that cell, level with Qdrant's 8.3 and 9.0.

On the retrieval sets the engines were equal: the same recall@5 on `v1`, `formats-v1` and `pictures-v1` (without picture descriptions) and on the last question of each `v2` and `v3` conversation, with no question that only one engine answered. Neither returned a chunk the caller may not see in any run.

## Other Qdrant settings tried

With its default filtered search, Qdrant found only 0.61 of the true top 10 for a caller who sees a concentrated 25%. ACORN, its mode for restrictive filters, fixes recall (0.98 or better at every level and size), but p95 at 25% visibility was about twice OpenSearch's at 100,000 chunks (14 to 15 ms against 7) and three to four times at 200,000 (31 ms against 8 to 11). Raising `full_scan_threshold` to 40,000 KB was fast at 100,000 and fell to 0.854 recall at 200,000. The forced graph above fell to 0.895 at 200,000.

The Qdrant backend ships with ACORN on (`m=16`, `ef_construction=200`, search effort 100). For a permission-filtered search, missing passages is worse than a few more milliseconds.

## Where Qdrant is better

Its container used about 0.3 GB against 1.8 GB for OpenSearch with a 1 GB heap (4.9 GB with a 4 GB heap). The growth from empty to loaded was similar, about 250 to 275 MB, so this is a smaller footprint and not less memory per chunk. The image is 0.2 GB against 1.7 GB, it starts in under a second against about 15, and a permission change across 1,000 documents took a median of 13 ms per document. If memory or start-up time matters more to you than the differences above, `ATLAS_SEARCH_BACKEND=qdrant` is a reasonable choice.

## What the benchmark changed in OpenSearch

OpenSearch's default graph and search settings found only about 0.80 of the true top 10 at 100,000 chunks when everything was visible. The code now builds with `m=32`, `ef_construction=200` and searches 200 candidates.

It also turned up the cause of an intermittent 503 on permission changes. The k-NN plugin by default leaves vectors out of the stored document and rebuilds them from segment files when the document is read. A merge could close the file in the middle of an `_update_by_query`, which failed with `AlreadyClosedException` in the server log and "all shards failed" in the reply. New indexes turn this off (`index.knn.derived_source.enabled: false`), and a change is tried three times for older indexes. The price is disk: the 100,000-chunk index grew from 227 MB to 837 MB. With the fix and the new settings, a run at that size changed who can read 1,000 documents (median 44 ms each) and deleted them without an error, with recall 0.969 or better at every level and p95 of 6 to 11 ms (`opensearch-100k-production.json`). Existing installs need `python -m atlas.reindex --wipe` to get the new graph and the fix.

## Compression

Tried at 100,000 chunks, not adopted. OpenSearch's Lucene scalar quantization (`encoder: sq`) dropped recall to between 0.75 and 0.84. Qdrant's scalar (int8) quantization kept recall (0.989 or better) but its container used no less memory (356 MB against 319 MB), because the original vectors stay in memory for rescoring. Qdrant's binary quantization dropped recall to between 0.52 and 0.73 even with rescoring. Keeping the originals on disk, which is where a saving would come from, was not measured.

## Limits

The design asked for at least 1,000 queries in every cell. The finalist builds used 1,000 with three timing repeats; the sweeps and the 50,000, 200,000, production and compression runs used 500, several with a single repeat. Whether an engine used its graph or an exact scan was not recorded for each cell. From the thresholds, Qdrant's perfect recall at 10% and 1% with its default settings is probably exact scanning.

At 200,000 chunks OpenSearch at search effort 200 reached 0.947 with everything visible, just under the bar. Effort 400 reached 0.982 with p95 up to 15 ms. Larger installs should measure again before trusting the default. Queries with eight at once were limited by the Python benchmark client and are not used above. Keyword search time was not measured.

## What would change the answer

A Qdrant setting that keeps recall at 200,000 chunks within 20% of OpenSearch's time, together with identifier search at parity (sparse vectors with our own tokenizer are the next thing to try). A real corpus measured with `atlas.evaluation.benchmark.run` could also come out differently.
