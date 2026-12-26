# Load test and what it found

`python -m atlas.evaluation.load_run` drives a running stack with the demo users. It is not a benchmark of the design. It is a check that nothing breaks, leaks or gets stuck when many people use the system at once, plus a record of where one laptop runs out of room. Raw numbers for the latest run are in `evals/results/load-local-qwen3.5-4b.json`.

Run it with `cd apps/api && python -m atlas.evaluation.load_run --limit-check --out ../../evals/results/<name>.json`. It needs the "Atlas Eval v2" workspace from the answer evaluation, because that one has restricted documents to leak.

## Setup of the run below

One Windows machine, 16 logical cores, 19 GB for Docker. The whole stack in Compose (one API process with one worker, Postgres, OpenSearch (the engine used for this run, before 0.3.1), Redis, SeaweedFS, Keycloak) and the local model `qwen3.5:4b` in Ollama on the same machine, so the client, the stack and the model all share one CPU. Nothing is tuned for throughput and there is a single API process. Treat the figures as a floor for one machine, not a capacity plan.

## Results (2026-12-23)

Two runs, both with the same code. In the first, 10 question texts repeat, so the query vector cache helps. In the second (`--unique-queries`) every search text is new, so nothing comes from the cache. Raw files: `evals/results/load-local-qwen3.5-4b.json` and `...-unique-queries.json`.

| Phase | Simultaneous | Repeated texts: per second | Median | 95th | Unique texts: per second | Median | 95th |
|---|---|---|---|---|---|---|---|
| Search, four users, 20 s | 50 | 52 | 0.89 s | 1.61 s | 47 | 1.00 s | 1.66 s |
| Search, all at once | 300 | 48 | 4.05 s | 5.91 s | 42 | 4.67 s | 6.77 s |
| List reads, 20 s | 50 | 93 | 0.44 s | 1.03 s | 75 | 0.55 s | 1.27 s |
| Streamed answers, 20 s | 8 and 2 | 1.2 | 5.5 s | 10.5 s | 1.7 | 1.1 s | 2.4 s |
| One user, twice the hourly limit | 120 | n/a | 3.0 s | 3.2 s | not run | | |

No request failed in either run. The answer rows are not comparable with each other: the first used 8 simultaneous askers, which queued behind a model that answers one question at a time on this machine; the second used 2. A single user searching sees a median of 31 ms.

The runner checks responses for content the caller must not see. It checked 1,072 search responses, 300 burst searches, 471 document lists (the other lists hold nothing to check) and 28 answers in the first run, and found nothing. The limit check and the non-document lists are not inspected for content. This is a sample of about 1,900 responses, so it shows no sign of a race under load, not that none exists.

The limit check sends 120 questions at once from one user whose hourly limit is 60. Exactly 60 were answered and 60 got a 429, so simultaneous questions cannot slip past the limit. The check and the usage record share one lock per user and workspace in Postgres.

Answer speed is set by the model. With a hosted model the same step took about one second per question in the evaluation runs.

## What the first run found

The first run managed 23 searches a second with a median of 2 seconds at 50 simultaneous users. Three changes took it to about 50, measured together, so I can't say how much each gave:

- Every call to OpenSearch made a new HTTP client, which loads the certificate store each time and used most of a core. The index now keeps one connection pool per event loop. The worker starts a new loop for every job, so pools of finished loops are dropped; after ingesting 40 documents the worker's open file count stayed flat (12, 24, then 18).
- Each search computed its query vector in a fresh thread, and the math library started a full set of threads per call, so concurrent calls competed for the same cores. Embedding calls are now capped at 4 at a time with 2 threads each (`ATLAS_EMBEDDING_CONCURRENCY`, `ATLAS_EMBEDDING_THREADS`), and repeated query texts come from a 512-entry cache. The vector depends only on the text, so the cache cannot cross a permission boundary. The unique-text run shows the cache is a small part of the gain, about 10%.
- The HTTP library logged one INFO line per outgoing call, which costs CPU on every search. That log is now at WARNING.

The first run also reported 225 "leaks" that were mistakes in the test, which listed a restricted title as forbidden for the user who uploaded it. That is fixed in the runner.

## What it does not show

- Search at scale. The index holds 160 passages. Query time against millions of passages depends on the OpenSearch cluster, which a laptop cannot represent.
- More than one API process. Rate limits and locks live in Postgres, so more processes are expected to behave the same, but this was not run.
- A hosted model under load. Provider rate limits would show up as errors from the model call, which the API reports as a failed answer.
- Slow or failing dependencies. Those are covered in the tests, not here.
- Ingestion throughput. Document processing runs in the worker, not in this test.

## Search engine benchmark (0.3.0)

A separate measurement from the load test above: one search engine at a time, 50,000 to 200,000 generated chunks, recall against exact search under several permission levels. The method is in ADR 0019, the default engine and the figures for the shipped settings are in ADR 0020, and the raw files are in `evals/results/benchmark/`. To repeat it, build the corpus vectors once and then run one configuration at a time from the repository root:

```
apps/api/.venv/Scripts/python -m atlas.evaluation.benchmark.prepare
apps/api/.venv/Scripts/python -m atlas.evaluation.benchmark.run --engine opensearch --size 100000 --name mine --efforts 200
```

It needs Docker, starts its own container with 8 CPUs and 14 GB, and removes it afterwards.
