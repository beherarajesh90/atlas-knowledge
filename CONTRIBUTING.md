# Contributing

Issues and pull requests are welcome. For anything larger than a small fix, open an issue first so we can agree on the approach.

## Set up

Follow "Run the stack" and "Develop the API" in the README. The API tests need a reachable Postgres (the Compose one works) and create their own throwaway database. The browser tests need the whole stack and are described in `apps/web/e2e/README.md`.

## Before you open a pull request

```
cd apps/api
python -m ruff check . && python -m ruff format --check . && python -m mypy && python -m pytest
cd ../web
npm run typecheck && npm test
```

CI runs the same checks, the browser tests in a fresh stack, and a secret scan. If you change the API's request or response shapes, regenerate the OpenAPI file (`python scripts_export_openapi.py ../../docs/api/openapi.json` in `apps/api`); CI fails when it is stale.

## What a change needs

- A test that fails without the change. Anything that touches access, sharing or sessions also needs a case in `apps/api/tests/test_adversarial.py` or the row-level security tests.
- A new migration (never an edit to an old one) for any schema change, with the row-level security policy for any new table that holds workspace data.
- A short ADR in `docs/adr/` when you change a decision that is recorded there.
- No secrets, real customer data or documents you do not have the right to share. The sample corpus under `evals/` is written for this project.

## Commits

Small and focused, with a message that says why. Do not commit `.env`.
