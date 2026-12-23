# Atlas Knowledge

A multi-tenant enterprise knowledge platform. Employees ask questions and get cited answers drawn only from documents they are allowed to read. Tenant and document permissions are enforced inside the retrieval query, not after it.

Status: Phase 2 (ingestion and search). You can sign in, create a workspace, invite people, manage groups, upload PDF, DOCX, Markdown and text files, and search them. Search returns only passages from documents the signed-in person can read, and a revoke takes effect immediately. Answers written from the documents (the chat part) are not built yet. The full specification is in `01-enterprise-knowledge-intelligence.md`. Design decisions are in `docs/adr/`, and the threat model is in `docs/security/threat-model.md`.

## Run the stack

Needs Docker with at least 12 GB of memory available to it.

```
cp .env.example .env          # then replace every change-me value
docker compose up -d --build
curl http://localhost:8000/health/ready   # migrations run automatically on start
```

Jaeger traces: http://localhost:16686. Keycloak (dev mode): http://localhost:8081.

All ports bind to 127.0.0.1. OpenSearch security and Keycloak production mode are off in this development stack and must be enabled before any network exposure.

## Try the web app

```
cd apps/web
npm install
npm run dev          # http://localhost:5173
```

Sign in with a demo account from the bundled Keycloak realm (`alice`, `kim`, `emma`, `finn`, `audrey`, `eve`; password `demo-password`, development only). Roles are not set in the identity provider. The first person to create a workspace becomes its admin, then invites the others by email (`alice@atlas.demo` and so on) with the role you pick. Run `python apps/api/scripts_seed_demo.py` once for a ready-made workspace ("Northwind Demo") with the evaluation corpus uploaded: most files are shared with everyone, one only with emma, and the salary file stays private to kim. Then sign in as emma and search for "sick leave", or as kim and look at Processing. The first upload downloads the embedding model (about 130 MB) into a Docker volume, so it takes a minute.

## Develop the API

```
cd apps/api
python -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev]"   # Linux/macOS: .venv/bin/python
.venv/Scripts/python -m pytest
.venv/Scripts/python -m ruff check src tests
.venv/Scripts/python -m mypy
```

The tests need a reachable PostgreSQL (the Compose one works; they read the admin password from `.env`, or set `ATLAS_TEST_ADMIN_URL`). They create a throwaway database and run as the unprivileged runtime role so row-level security is really exercised.

## License

Apache License 2.0. See `LICENSE`.

## Retrieval quality

`python -m atlas.evaluation.retrieval_run --dataset evals/datasets/v1` indexes the evaluation corpus into a throwaway index and scores BM25, vector and fused search. The first baseline is in `evals/results/`. The dataset has six documents and eight scored questions, so every configuration scores close to the ceiling and the numbers say little about quality yet. The useful result today is zero permission leaks. A larger dataset is planned before quality claims are made.
