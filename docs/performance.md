# Load test and what it found

`python -m atlas.evaluation.load_run` drives a running stack with the demo users. It is not a benchmark of the design. It is a check that nothing breaks, leaks or gets stuck when many people use the system at once, plus a record of where one laptop runs out of room. Raw numbers for the latest run are in `evals/results/load-local-qwen3.5-4b.json`.

Run it with `cd apps/api && python -m atlas.evaluation.load_run --limit-check --out ../../evals/results/<name>.json`. It needs the "Atlas Eval v2" workspace from the answer evaluation, because that one has restricted documents to leak.

## Setup of the run below

One Windows machine, 16 logical cores, 19 GB for Docker. The whole stack in Compose (one API process with one worker, Postgres, OpenSearch, Redis, SeaweedFS, Keycloak) and the local model `qwen3.5:4b` in Ollama on the same machine, so the client, the stack and the model all share one CPU. Nothing is tuned for throughput and there is a single API process. Treat the figures as a floor for one machine, not a capacity plan.

## Results (2026-12-23)

| Phase | Simultaneous | Requests | Per second | Median | 95th percentile | 99th percentile | Errors | Leaks |
|---|---|---|---|---|---|---|---|---|
| Search, four users, 20 s | 50 | 1,114 | 54 | 0.86 s | 1.47 s | 1.78 s | 0 | 0 |
| Search, all at once | 300 | 300 | 50 | 3.97 s | 5.56 s | 5.80 s | 0 | 0 |
| List reads, 20 s | 50 | 1,813 | 90 | 0.45 s | 1.03 s | 2.94 s | 0 | 0 |
| Streamed answers, 20 s | 8 | 45 | 1.8 | 4.5 s | 5.4 s | 5.4 s | 0 | 0 |
| One user, twice the hourly limit | 120 | 120 | n/a | n/a | n/a | n/a | 0 | n/a |

A leak means a result that the caller must not see: a search hit from a document they cannot read, or text from a restricted document in an answer. The count is checked on every response, so a race that only shows up under pressure would appear here. It stayed at zero across about 3,400 searches and answers.

The limit check sends 120 questions at once from one user whose hourly limit is 60. Exactly 60 were answered and 60 got a 429, so simultaneous questions cannot slip past the limit. Each count and each record shares one lock per user and workspace in Postgres.

Answer speed is set by the model. Eight people asking at once on a 4-billion-parameter model on shared hardware wait a median of 4.5 seconds for the full answer. With a hosted model the same step took about one second per question in the evaluation runs.

## What the first run found

The first run managed 23 searches a second with a median of 2 seconds at 50 simultaneous users. Two causes, both fixed:

- Every call to OpenSearch made a new HTTP client, which loads the certificate store each time and used most of a core. The index now keeps one connection pool per event loop. This alone roughly doubled throughput.
- Each search computed its query vector in a fresh thread, and the math library started a full set of threads per call, so concurrent calls competed for the same cores. Embedding calls are now capped at 4 at a time with 2 threads each (`ATLAS_EMBEDDING_CONCURRENCY`, `ATLAS_EMBEDDING_THREADS`), and repeated query texts come from a 512-entry cache. The vector depends only on the text, so the cache cannot cross a permission boundary.

Silencing the per-request INFO log of the HTTP library helped a little as well. After these changes searches ran at 54 a second with a median of 0.86 seconds. A single user sees about 47 ms.

A second finding came from the same pass: the first run reported 225 "leaks" that were mistakes in the test, which listed a restricted title as forbidden for the user who uploaded it. That is fixed in the runner, and the rerun shows zero.

## What it does not show

- Search at scale. The index holds 160 passages. Query time against millions of passages depends on the OpenSearch cluster, which a laptop cannot represent.
- More than one API process. Rate limits and locks live in Postgres, so more processes are expected to behave the same, but this was not run.
- A hosted model under load. Provider rate limits would show up as errors from the model call, which the API reports as a failed answer.
- Slow or failing dependencies. Those are covered in the tests, not here.
- Ingestion throughput. Document processing runs in the worker, not in this test.
