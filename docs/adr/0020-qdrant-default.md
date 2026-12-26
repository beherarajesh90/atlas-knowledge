# 0020: Qdrant is the default search backend

Status: accepted (version 0.3.1). Replaces the default chosen in ADR 0019; its measurements stand.

## Context

ADR 0019 compared the two engines under a rule written before measuring, and the rule picked OpenSearch: Qdrant missed on recall for one kind of caller and on identifier words. The same work showed OpenSearch needing far more memory: about 1.8 GB for its container with a 1 GB heap against 0.3 GB for Qdrant.

## Decision

Qdrant is the default. This changes what counts most, after seeing the results: the memory footprint now outweighs the differences the rule was built around, because Atlas should run on a small server. The rule did not say Qdrant had won, and this record should not be read that way.

Most of that memory gap is a fixed cost. Both containers grew by a similar 250 to 275 MB when loaded with 100,000 chunks, so the difference matters on a 4 GB machine and very little on a large one.

OpenSearch stays supported behind `ATLAS_SEARCH_BACKEND=opensearch` and runs the same contract, permission and adversarial tests.

## What is given up

The shipped Qdrant settings are `m=16`, `ef_construction=200`, search effort 100 and ACORN on. Raw files: `evals/results/benchmark/qdrant-100k-production.json` and `opensearch-100k-production.json`.

Both shipped configurations at 100,000 chunks, one run each. OpenSearch: `m=32`, search effort 200, 500 queries per level. Qdrant: the settings above, 1,000 queries per level.

| | OpenSearch | Qdrant |
|---|---|---|
| Recall@10, everything visible | 0.980 | 0.988 |
| Recall@10, lowest of all levels | 0.969 | 0.988 |
| p95, everything visible | 8.5 ms | 6.7 ms |
| p95, a quarter visible (spread / concentrated) | 8.5 / 10.3 ms | 19.3 / 15.1 ms |
| p95, 10% visible (spread / concentrated) | 10.7 / 10.3 ms | 6.8 / 6.7 ms |
| p95, 1% visible | 6.1 ms | 3.7 to 3.8 ms |
| Identifiers typed as words, top 5 | 86.7% | 81.0% |
| Permission change, median per document | 44 ms | 13 ms |
| Index on disk | 837 MB | 319 MB |
| Container memory under queries | 1.8 GB with a 1 GB heap, 5.3 GB with 4 GB | 0.3 GB |

The clear cost is search time for a caller who sees about a quarter of the documents: around twice as long at p95. ADR 0019 also found it three to four times as long at 200,000 chunks. Recall is not a cost with these settings; the recall miss in ADR 0019 belonged to the faster forced-graph setting, which is not shipped. The OpenSearch identifier figure and the 1 GB heap memory figure come from the runs in ADR 0019.

## The identifier gap

ADR 0019 left its cause open. Identifiers typed as words ("session timeout minutes") were in the top 5 for 81% of cases on Qdrant and 87% on OpenSearch.

It is a tie-break. Such a query matches hundreds of chunks with the same word counts. The chunk that holds the identifier is about three words longer than the rest (123 against 120), because it holds the identifier too. Qdrant's BM25 uses the exact length, so that chunk ranks below every equal match. OpenSearch's Lucene stores length coarsely, so they stay level. With length weighting switched off (`b=0`) Qdrant scores 86.8%, the same as OpenSearch. Each other weight tried (0.1, 0.3 and 0.75) scored 81.3%; that sweep searched the passage text only, without the permission filter, so it differs a little from the 81.0% above (`qdrant-100k-keyword-length-weight.json`).

`b` stays at the usual 0.75. Changing how every keyword search treats length, to win a test whose candidates are otherwise identical, is not a good trade. A second keyword route with our own sparse vectors, proposed in ADR 0019, was not built: with the same BM25 it would have the same tie.

## What changes for an install

- `docker compose up` starts Qdrant. OpenSearch starts only with `COMPOSE_PROFILES=opensearch`.
- Qdrant takes an API key (`ATLAS_QDRANT_API_KEY`, set for both the server and the API). Empty means no check. Traffic is still not encrypted.
- An existing install has to either rebuild (`python -m atlas.reindex --wipe`) or set both `ATLAS_SEARCH_BACKEND=opensearch` and `COMPOSE_PROFILES=opensearch`. The steps are in the backup and reindex runbook.
- Readiness now asks Qdrant for its collections, which needs the key. `/readyz` answers without one, so it would have reported a wrong key as healthy.
