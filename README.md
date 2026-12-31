# Atlas Knowledge

Ask your company's documents and chats a question and get a cited answer, drawn only from what you are allowed to read. It is a multi-tenant retrieval (RAG) platform: permissions are applied inside the search query, and every result is checked against Postgres again before it is returned, so a lagging search index can hide a result but never reveal one.

![An answer with its cited source open](docs/screenshots/02-answer-with-source.png)

A ten-minute tour with screenshots is in [`docs/walkthrough.md`](docs/walkthrough.md).

## What it does

- Reads PDF, Word, Excel, PowerPoint, HTML, Markdown, text, CSV, JSON, e-mail, source code, images and scanned pages, and web addresses, in a container with no network access.
- Answers with numbered citations that open the passage in its document, and says "I couldn't find that" when the documents don't cover a question.
- Keeps a folder on the server or Slack channels in step, with the permissions they have there.
- Lets a knowledge manager certify answers, mark documents as replaced or due for review, and turn bad answers into test cases.
- Gives admins sharing, groups (also from the sign-in provider), service accounts, limits, usage and cost, an audit log, deletion with a verified purge, legal holds and retention.
- Lets other tools search as you, over the Model Context Protocol, with an expiring key.

## Run it

You need Docker with at least 12 GB of memory to be safe, Node 22, Python 3, and [Ollama](https://ollama.com) for the answers.

```
git clone https://github.com/beherarajesh90/atlas-knowledge.git
cd atlas-knowledge
cp .env.example .env              # then replace every change-me value
docker compose up -d --build      # database migrations run by themselves
curl http://localhost:8000/health/ready
ollama pull qwen3.5:4b            # about 3 GB
python apps/api/scripts_seed_demo.py
cd apps/web && npm install && npm run dev
```

Open http://localhost:5173 and sign in as `emma` with the password `demo-password` (these accounts exist only in the development realm). Ask "How many days of annual leave do I get?". The first upload downloads the embedding model (about 130 MB), so give the seeded documents a minute to become searchable. The seed script's people and what each can read are in the walkthrough.

This stack has no TLS and binds every port to 127.0.0.1. For a server with HTTPS, see [`docs/deployment.md`](docs/deployment.md).

### The answer model

The default is a local Ollama, so nothing leaves your machine. The API container reaches it at `host.docker.internal:11434` (tested on Windows; on Linux, Ollama must listen on more than 127.0.0.1, which is untested here). Without Ollama on the host, `docker compose --profile local-llm up -d ollama`, set `ATLAS_LLM_BASE_URL=http://ollama:11434`, run `docker compose exec ollama ollama pull qwen3.5:4b` and `docker compose up -d api`.

For a hosted model, set `ATLAS_LLM_PROVIDER=openai`, `ATLAS_LLM_BASE_URL`, `ATLAS_LLM_MODEL` and `ATLAS_LLM_REMOTE_API_KEY`. Passages from your documents are sent to it. The cheapest one that matched the best score on the hardest answer set of that time, three runs in a row, was `qwen/qwen3-30b-a3b-instruct-2507` on OpenRouter.

## How it is built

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
  M[Maintenance: connectors, index outbox, purges, retention] --> P
  M --> O
  F[Folders and Slack] --> M
  A -->|passages and question| L[Answer model: local or hosted]
```

One modular monolith with a separate worker. Postgres is the source of truth for people, sharing rules, passage text, conversations and usage. Qdrant (or OpenSearch) only holds a searchable copy and can be rebuilt from Postgres.

Choices worth knowing about:

- The search query filters on who may read each passage, and Postgres is asked again before anything is returned or cited. The price is a second lookup per result.
- Admins manage people and sharing but can't read document content or other people's chats. An admin who wants to read a document has to be given access like anyone else.
- Limits and usage live in Postgres under a lock per person, which is slower than a counter in Redis and exact under load.

The specification is in `01-enterprise-knowledge-intelligence.md`, the decisions in [`docs/adr/`](docs/adr/), and the [threat model](docs/security/threat-model.md) says what each defence leaves open.

## What was measured

Apart from the public multi-hop set, the evaluation sets are small and invented, so read those as regression checks on this code and not as a ranking of models.

| What | Result | Details |
|---|---|---|
| Retrieval, held-back half of a 151-document set | the sentence that answers reached the model for 0.876 of questions, up from 0.753 before reranking and better table handling | `evals/results/v4/README.md` |
| Passages that lose their context | 55 to 83 correct of 96 after showing the model each document's opening and neighbouring passages | `evals/results/v5/README.md` |
| Public multi-hop set (609 news articles, search only, 1,128 questions) | every needed sentence reached the model for 0.199 of questions at the default settings, and 0.548 with four times the token budget | `evals/results/multihoprag/README.md` |
| Research mode, multi-step questions | 17 of 28, against 7 for normal mode and 13 for one wide search. It didn't pass the rule set beforehand, so it is off by default | `evals/results/v6/README.md` |
| Local model against a larger one | `qwen3.5:4b` passed 24 to 25 of 25 reporting cases, `qwen3:8b` 22 | `evals/results/README.md` |
| Qdrant against OpenSearch, filtered search | recall, speed and memory up to 200,000 passages | ADR 0019 and 0020 |
| Load | one API process on a laptop, two problems found and fixed | `docs/performance.md` |

## Limits

It was built on one Windows machine with a local model and is tested by CI on Linux. It has not run on a public server. There is one server setup, without high availability. SharePoint, Google Drive and Teams connectors, SCIM and Kubernetes manifests aren't built. Text recognition reads Latin script, and no language other than English has been measured. Qdrant takes an API key but traffic inside the stack isn't encrypted.

## Work on it

```
cd apps/api
python -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev]"   # Linux/macOS: .venv/bin/python
.venv/Scripts/python -m pytest
.venv/Scripts/python -m ruff check .
.venv/Scripts/python -m mypy
```

The tests need a reachable PostgreSQL (the Compose one works). They make a throwaway database and run as the unprivileged runtime role, so row-level security is really exercised. The web tests are `npm test`, and the browser tests in `apps/web/e2e/` run in CI against a fresh stack with a scripted model. CI also starts the server setup, restores backups and checks the alert rules.

Running it: [`docs/runbooks/backup-restore-and-reindex.md`](docs/runbooks/backup-restore-and-reindex.md) has backup, restore and upgrades. Connectors are in [`docs/connectors.md`](docs/connectors.md). See `CONTRIBUTING.md`, `SECURITY.md` and `CODE_OF_CONDUCT.md`. What each version added is in the [releases](https://github.com/beherarajesh90/atlas-knowledge/releases).

## License

Apache License 2.0. See `LICENSE`.
