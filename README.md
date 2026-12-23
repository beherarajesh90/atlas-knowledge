# Atlas Knowledge

A multi-tenant enterprise knowledge platform. Employees ask questions and get cited answers drawn only from documents they are allowed to read. Tenant and document permissions are enforced inside the retrieval query, not after it.

Status: version 0.1.0. You can sign in, create a workspace, invite people, manage groups, upload PDF, DOCX, Markdown and text files, search them, and ask questions. Answers stream in with numbered citations, each one opens the passage it came from, and a question the documents do not cover gets a plain "I couldn't find that" instead of a guess. Everything returned, including old conversations, is limited to documents the signed-in person can read right now, so a revoke takes effect at once. Admins also get usage and cost, question limits, a model setting, answer feedback, and a screen that stores evaluation runs and compares any two. It has an adversarial test suite, a rehearsed backup and restore, an index rebuild command, a load test and browser tests that run in CI. The full specification is in `01-enterprise-knowledge-intelligence.md`. Design decisions are in `docs/adr/`, and the threat model is in `docs/security/threat-model.md`.

![An answer with its cited source open](docs/screenshots/02-answer-with-source.png)

A ten-minute tour with screenshots is in [`docs/walkthrough.md`](docs/walkthrough.md).

## Run the stack

Needs Docker with at least 12 GB of memory available to it.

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

The API container reaches it at `host.docker.internal:11434` (tested on Windows with Docker Desktop; on Linux Ollama must listen on more than 127.0.0.1, for example `OLLAMA_HOST=0.0.0.0`, which is untested here). No Ollama on the host? `docker compose --profile local-llm up -d ollama` (a 5 GB image), set `ATLAS_LLM_BASE_URL=http://ollama:11434` in `.env`, then `docker compose exec ollama ollama pull qwen3.5:4b`. This route was checked on Windows with Docker Desktop using a tiny model (`qwen3:0.6b`): the API reached it and a question came back with its sources. Inside Docker it runs on the CPU unless Docker is set up for your GPU, so expect it to be much slower than the Ollama on your machine. For a hosted model such as OpenRouter, the cheapest one that matched the best score on our hardest evaluation set, three runs in a row, is `qwen/qwen3-30b-a3b-instruct-2507`, at about $0.07 per 1,000 questions on the evaluation's short passages. List more models in `ATLAS_LLM_ALLOWED_MODELS` and a workspace admin can switch between them in Settings. Set `ATLAS_LLM_PROVIDER=openai`, `ATLAS_LLM_BASE_URL`, `ATLAS_LLM_MODEL` and `ATLAS_LLM_REMOTE_API_KEY` (see `.env.example`). The key is only ever sent to that base URL. Passages from the documents are sent to whichever model you configure, so a hosted model is a data-handling decision for your organization.

All ports bind to 127.0.0.1. OpenSearch security and Keycloak production mode are off in this development stack and must be enabled before any network exposure.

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

## License

Apache License 2.0. See `LICENSE`.

## Retrieval quality

`python -m atlas.evaluation.retrieval_run --dataset evals/datasets/v1` indexes the evaluation corpus into a throwaway index and scores BM25, vector and fused search. The first baseline is in `evals/results/`. That dataset has six documents and eight scored questions, so every configuration scores close to the ceiling.

## Answer quality

`python -m atlas.evaluation.answer_run --dataset evals/datasets/v2` asks 51 questions against the running stack as real users (16 documents, restricted files, a superseded version, two documents that disagree, follow-ups and planted prompt injection), and checks answers with plain string and citation tests, with no second model as judge. Half the cases are for choosing settings and half are held back for reporting. On the 25 reporting cases, `qwen3.5:4b` passed 24, 25 and 25 in three runs and `qwen3:8b` passed 22 in two runs, with no document leaks from either. The 4B model also answers about 3 times faster on a laptop GPU, so it is the default. Twenty-five cases is a small sample, so read this as "no sign the bigger model is better here", not as a ranking. Details, the failures and the limits are in `evals/results/README.md`.
