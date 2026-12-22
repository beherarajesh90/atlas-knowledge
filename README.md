# Atlas Knowledge

A multi-tenant enterprise knowledge platform. Employees ask questions and get cited answers drawn only from documents they are allowed to read. Tenant and document permissions are enforced inside the retrieval query, not after it.

Status: Phase 1 (identity and access). You can sign in, create a workspace, invite people, manage groups, register documents and decide who can read each one. Document upload, search and answers are not built yet. The full specification is in `01-enterprise-knowledge-intelligence.md`. Design decisions are in `docs/adr/`, and the threat model is in `docs/security/threat-model.md`.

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

Sign in with a demo account from the bundled Keycloak realm (`alice`, `kim`, `emma`, `finn`, `audrey`, `eve`; password `demo-password`, development only). Roles are not set in the identity provider. The first person to create a workspace becomes its admin, then invites the others by email (`alice@atlas.demo` and so on) with the role you pick. Suggested walkthrough: alice creates a workspace and invites kim as knowledge manager and emma as employee; kim adds a document and shares it with emma; alice sees the document's metadata but cannot open it.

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
