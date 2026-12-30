# Atlas Knowledge

A multi-tenant enterprise knowledge platform. Employees ask questions and get cited answers drawn only from documents they are allowed to read. Tenant and document permissions are applied inside the retrieval query, and every result is checked against Postgres again before it is returned, so a lagging search index can hide a result but never reveal one.

Status: version 0.9.1. You can sign in, create a workspace, invite people, manage groups, add documents from files (PDF, Word, Excel, PowerPoint, HTML, Markdown, text, CSV, JSON, e-mail, source code, and images or scanned pages read by text recognition, and optionally a model's description of charts and diagrams) or from a web address, see the text that was read from each one, group them into collections, search them, and ask questions, across everything you can read or only within some collections or one document. Files are read in a separate container with no network access. Answers stream in with numbered citations. Each one opens the document beside the answer with the passage marked (on the page for a PDF, as rows of a table for a spreadsheet), and the text around it that the model may also have read is marked more faintly. And a question the documents do not cover gets a plain "I couldn't find that" instead of a guess. An admin can turn on a research mode, which lets the model search several times, read further and do arithmetic before it answers, and shows the steps it took (off by default; it did not pass its own evaluation, see below). Everything returned, including old conversations, is limited to documents the signed-in person can read right now, so a revoke takes effect at once. A knowledge manager can certify an answer, which is then served, marked as verified and without a model call, to people who can read all of its sources and ask in the same words. Documents can carry a review date and be marked as replaced by a newer one. Curators can see the questions Atlas couldn't answer (if an admin turns that on) and the answers people chose to share with a thumbs down, and turn either into test cases. Admins also get usage and cost, question limits, a model setting, answer feedback, and a screen that stores evaluation runs and compares any two. It has an adversarial test suite, a rehearsed backup and restore, an index rebuild command, a load test and browser tests that run in CI. The search index lives in Qdrant by default or in OpenSearch (`ATLAS_SEARCH_BACKEND`). Both were benchmarked for filtered recall, speed and memory: ADR 0019 has the numbers, and ADR 0020 says why Qdrant is the default although the rule in ADR 0019 had picked OpenSearch. The full specification is in `01-enterprise-knowledge-intelligence.md`. Design decisions are in `docs/adr/`, and the threat model is in `docs/security/threat-model.md`.

![An answer with its cited source open](docs/screenshots/02-answer-with-source.png)

A ten-minute tour with screenshots is in [`docs/walkthrough.md`](docs/walkthrough.md).

## Architecture

```mermaid
flowchart LR
  B[Browser: React app] -->|OIDC sign-in| K[Keycloak]
  B -->|API calls with a token| A[API: FastAPI]
  A -->|rows under row-level security| P[(Postgres)]
  A -->|filtered hybrid search| O[(Qdrant)]
  A -->|uploaded files| S[(SeaweedFS, S3)]
  A -->|queue jobs| R[(Redis)]
  W[Worker: parse, chunk, embed] --> R
  W --> P
  W --> O
  W --> S
  M[Maintenance: index outbox, stuck jobs, usage retention] --> P
  M --> O
  A -->|passages and question| L[Answer model: local Ollama or hosted]
```

One modular monolith, with a separate worker for ingestion. Postgres is the source of truth for people, sharing rules, passage text, conversations and usage. Qdrant (or OpenSearch) only holds a searchable copy and can be rebuilt from Postgres (`python -m atlas.reindex`). The reasons for each choice are in `docs/adr/`.

Choices worth knowing about:
- Access is decided by one rule set in two places. The search query filters on who may read each passage, and Postgres is asked again before anything is returned or cited. The price is a second lookup per result. The gain is that a stale index cannot show someone a document they just lost.
- Admins manage people and sharing but cannot read document content or other people's chats, and auditors see the audit log and usage only. This follows the specification and costs some convenience: an admin who wants to read a document has to be given access like anyone else.
- Limits and usage live in Postgres, under a lock per person, not in Redis. That is slower than a counter in Redis and gives an exact limit under load (checked in `docs/performance.md`).
- The answer model sits behind a small interface and defaults to a local one. A small local model is free and private but slower and less careful than a hosted one; the evaluation in `evals/results/README.md` compares them.
- Not built, on purpose or for lack of time: caching of answers, Langfuse tracing, and anything for running it on a network. `docs/deployment.md` and the threat model say what is missing.

## Limits of this release

It was built and tested on one Windows machine with Docker Desktop and a local model, plus CI on Linux. The Linux route to a host Ollama is untested. The identity provider is a development Keycloak. Qdrant takes an API key but traffic to it is not encrypted, and the optional OpenSearch runs without its security plugin. Load figures come from one laptop. The evaluation datasets are small and invented. On the older ones the better models score near the ceiling; the newer v4 set (below) is harder.

## Run the stack

Give Docker at least 12 GB of memory to be safe. At rest with the demo data the stack used about 1.5 GB on Qdrant and 3.5 GB on OpenSearch, measured with the small test embedder; the real embedding model, text recognition and a local answer model in Docker all need more, and that minimum has not been measured again.

```
cp .env.example .env          # then replace every change-me value
docker compose up -d --build
curl http://localhost:8000/health/ready   # migrations run automatically on start
```

Jaeger traces: http://localhost:16686. Keycloak (dev mode): http://localhost:8081.

### The answer model

Answers are written by a language model behind a small interface. The default is a local [Ollama](https://ollama.com) on your machine, so nothing leaves it and no account is needed:

```
ollama pull qwen3.5:4b        # about 3 GB; fits a 6 GB laptop GPU, about 57 tokens/s there
```

The API container reaches it at `host.docker.internal:11434` (tested on Windows with Docker Desktop; on Linux Ollama must listen on more than 127.0.0.1, for example `OLLAMA_HOST=0.0.0.0`, which is untested here). No Ollama on the host? `docker compose --profile local-llm up -d ollama` (a 5 GB image), set `ATLAS_LLM_BASE_URL=http://ollama:11434` in `.env`, then `docker compose exec ollama ollama pull qwen3.5:4b` and `docker compose up -d api` so the API picks up the new address. This route was checked on Windows with Docker Desktop using a tiny model (`qwen3:0.6b`): the API reached it and a question came back with its sources. Inside Docker it runs on the CPU unless Docker is set up for your GPU, so expect it to be much slower than the Ollama on your machine. For a hosted model such as OpenRouter, the cheapest one that matched the best score on our hardest evaluation set, three runs in a row, is `qwen/qwen3-30b-a3b-instruct-2507`, at about $0.07 per 1,000 questions on the evaluation's short passages. List more models in `ATLAS_LLM_ALLOWED_MODELS` and a workspace admin can switch between them in Settings. Set `ATLAS_LLM_PROVIDER=openai`, `ATLAS_LLM_BASE_URL`, `ATLAS_LLM_MODEL` and `ATLAS_LLM_REMOTE_API_KEY` (see `.env.example`). The key is only ever sent to that base URL. Passages from the documents are sent to whichever model you configure, so a hosted model is a data-handling decision for your organization.

All ports bind to 127.0.0.1. This development stack has no TLS and runs Keycloak in development mode, so change both before any network exposure.

## Try the web app

```
cd apps/web
npm install
npm run dev          # http://localhost:5173
```

Sign in with a demo account from the bundled Keycloak realm (`alice`, `kim`, `emma`, `finn`, `audrey`, `eve`; password `demo-password`, development only). Roles are not set in the identity provider. The first person to create a workspace becomes its admin, then invites the others by email (`alice@atlas.demo` and so on) with the role you pick. Run `python apps/api/scripts_seed_demo.py` once for a ready-made workspace ("Northwind Demo", six people, an Engineering group and five documents shared in different ways; the table is in the walkthrough). Then sign in as emma and ask "How many days of annual leave do I get?" on the Ask page, or as kim and look at Processing. The first upload downloads the embedding model (about 130 MB) into a Docker volume, so it takes a minute.

## Develop the API

```
cd apps/api
python -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev]"   # Linux/macOS: .venv/bin/python
.venv/Scripts/python -m pytest
.venv/Scripts/python -m ruff check src tests
.venv/Scripts/python -m mypy
```

The tests need a reachable PostgreSQL (the Compose one works; they read the admin password from `.env`, or set `ATLAS_TEST_ADMIN_URL`). They create a throwaway database and run as the unprivileged runtime role so row-level security is really exercised.

## Test, operate and measure

- `apps/api/tests/test_adversarial.py` tries to cross tenant and permission lines, break the inputs and forge tokens (findings in the threat model).
- `apps/web/e2e/` holds the browser tests (see its README). CI runs them in a fresh stack with a scripted model.
- `docs/runbooks/backup-restore-and-reindex.md` has the backup, restore and search-index rebuild steps, and `infra/ops/restore-drill.sh` proves a backup restores. The first real run is recorded there.
- `docs/performance.md` has the load test: results, the two things it found and fixed, and what it does not cover.

## Contributing, security and conduct

See `CONTRIBUTING.md`, `SECURITY.md` and `CODE_OF_CONDUCT.md`. Deploying beyond a laptop: `docs/deployment.md`.

## License

Apache License 2.0. See `LICENSE`.

## Retrieval quality

`python -m atlas.evaluation.retrieval_run --dataset evals/datasets/v1` indexes the evaluation corpus into a throwaway index and scores BM25, vector and fused search. The first baseline is in `evals/results/`. That dataset has six documents and eight scored questions, so every configuration scores close to the ceiling.

The harder set, v4, has 151 documents and 192 questions scored on whether the sentence that answers reaches the model, with half held back and run once. Version 0.3.2 added a cross-encoder reranker, rewriting of follow-up questions and better handling of PDF tables; on the held-back half that score went from 0.753 to 0.876, with no forbidden passage returned. With the final pipeline and a hosted model, 80 of 97 held-back questions were answered correctly or declined as they should be. PDF tables did not improve there. The numbers, the failures and the limits are in `evals/results/v4/README.md`.

v5 asks about passages that lose their context, such as a figure whose country is named elsewhere in the document. Version 0.3.3 shows the model how each document begins and the passages next to the one it found. On the held-back half, correct answers went from 55 to 83 of 96. v5 was written around that weakness, so expect smaller gains elsewhere; see `evals/results/v5/README.md`.

Version 0.5.1 can limit a question or search to collections or one document. Walking the vector graph under that limit missed some of the closest passages for very broad scopes (recall@10 down to 0.91 on the 100,000-chunk benchmark), so limited searches scan the chosen passages instead, which found all of them. ADR 0026 has the numbers and what the scan costs.

Version 0.5.2 leaves replaced documents out of the search itself. On the same benchmark, excluding whole topics pulled recall@10 down to 0.93 on Qdrant at the usual search width, so searches with exclusions walk the graph more widely and stayed at 0.97 or better. See ADR 0027.

Version 0.5.3 closes the loop from a bad answer back to the documents. Conversations stay private: only a first question that got "I couldn't find that" can be kept, after a notice on the page and only where an admin turned it on, and an answer is shared only when its owner ticks a box. Exported test cases run against a workspace with `python -m atlas.evaluation.live_run`, and only ids, pass or fail, timing and token counts are uploaded. See ADR 0028.

Version 0.6.0 lets other tools in, carefully. Where an admin allows it, a person can make an expiring key, and a tool that speaks the Model Context Protocol can then search and read what that person can, and nothing else. A server can also name a larger model to ask once when the usual one can't answer, embedding models that expect a prefix can be configured (no other language has been measured), and model and search steps show up as traces without any text. See ADRs 0029 and 0030.

Version 0.7.0 finishes deletion. A deleted document is purged after a waiting time, or at once: its files, passages, title and the saved answers that used it, followed by a check of every place and a record of the result. Admins can put legal holds on a document or the workspace and set how long unused conversations are kept. Backups still hold what they held, and ADR 0031 says what a purge can't reach.

Version 0.7.1 puts limits on what a workspace can store, tells managers when a file seems to hold personal data, can scan uploads with ClamAV before reading them and encrypt stored files, lets admins and auditors download the audit log, and makes CI fail on a known vulnerability in a dependency. Scanning and encryption are off until configured. See ADR 0032.

Version 0.8.0 lets an admin link a group to one at the sign-in provider, adds service accounts for programs, and can let people register themselves (off by default). See ADR 0033.

Version 0.9.0 keeps a folder on the server in step with a workspace, with the permissions the folder gives (see `docs/connectors.md` and ADR 0034).

Version 0.9.1 adds Slack: an export folder, or channels read through your own Slack app. Each channel's days are searchable by that channel's members only (ADR 0035).

## Research mode

Some questions need one search to learn what the next should look for. Research mode (version 0.4.0) gives the model four permission-checked tools and a limit on steps, time and tokens. On the held-back half of the v6 set it passed 17 of 28 multi-step questions, against 7 for normal mode and 13 for one wide search that simply sends more passages.

That was not enough to pass the rule written beforehand. It beat normal mode clearly, but its lead over the wide search was no larger than the difference between two identical research runs. It is better at following a chain from one document to the next and worse at comparing many files, and a question costs about seven times a normal one and takes about 7 seconds instead of 2.5. It is therefore off until an admin turns it on. The numbers and limits are in `evals/results/v6/README.md`, the decision in ADR 0024.

## Answer quality

`python -m atlas.evaluation.answer_run --dataset evals/datasets/v2` asks 51 questions against the running stack as real users (16 documents, restricted files, a superseded version, two documents that disagree, follow-ups and planted prompt injection), and checks answers with plain string and citation tests, with no second model as judge. Half the cases are for choosing settings and half are held back for reporting. On the 25 reporting cases, `qwen3.5:4b` passed 24, 25 and 25 in three runs and `qwen3:8b` passed 22 in two runs, with no document leaks from either. The 4B model also answers about 3 times faster on a laptop GPU, so it is the default. Twenty-five cases is a small sample, so read this as "no sign the bigger model is better here", not as a ranking. Details, the failures and the limits are in `evals/results/README.md`.
