# Deploying beyond a laptop

Version 0.2.2 ships a development stack (`docker-compose.yml`). It has been run on one Windows machine and in CI on Linux. It has not been deployed anywhere else, and the steps below are a checklist of what has to change, not a tested recipe.

## What the development stack leaves open

| Piece | In the development stack | Before any network exposure |
|---|---|---|
| Keycloak | `start-dev`, in-memory state, fixed demo users and password, realm imported from `infra/keycloak/atlas-realm.json` | Production mode with a real database, TLS, your own realm and users, no demo accounts, a registered client with exact redirect URIs, and an issuer URL users can reach (`ATLAS_OIDC_ISSUER`) |
| OpenSearch (only with `ATLAS_SEARCH_BACKEND=opensearch`) | Security plugin off, no TLS, single node | Security plugin on with TLS and a service account for the API and worker; more than one node if you need availability |
| Qdrant | API key from `ATLAS_QDRANT_API_KEY` (none if it is empty), no TLS, single node | Set a long random key and keep it on a private network. The API reaches it over plain HTTP unless `ATLAS_QDRANT_URL` points at a TLS endpoint |
| Postgres | One container, the superuser password in `.env` | A managed database or a hardened one with TLS; keep the three roles (`atlas_admin` for bootstrap only, `atlas_owner` for migrations, `atlas_app` with no bypass of row-level security) |
| Object storage | SeaweedFS with one key pair from `.env` | S3 or an equivalent with a key scoped to one bucket; set the `ATLAS_STORAGE_*` variables |
| Redis | No password, append-only file | A password or private network; it only holds job messages |
| Secrets | `.env` file | A secret store; nothing in the repository or image |
| Network | Every port bound to 127.0.0.1 | Put the API and web app behind a TLS-terminating proxy; keep Postgres, the search engine, Redis and storage on a private network; serve the built web app (`npm run build`) from static hosting or the proxy, and route `/api` to the API |
| Answer model | Ollama on the host, or a hosted model through an OpenAI-compatible URL | Decide whether passages may leave your network (see the threat model); set a hosted key only in the environment |

## Things to do before you rely on it

- Run `docker compose run --rm migrate` on every upgrade, after a backup (`docs/runbooks/backup-restore-and-reindex.md`), and run the restore drill once against your real backup location.
- Set `ATLAS_STORAGE_ENCRYPTION_KEY` before real files arrive, and keep the key apart from the backups. Consider the ClamAV scanner (`--profile clamav`, `ATLAS_CLAMAV_ADDRESS`).
- To use your provider's groups, have it send a `groups` claim in access tokens, plus `groups_listed: true` if it leaves the claim out for someone in no groups. Send names that are unique, such as full paths (`sales/emea`): two groups with the same name can't be told apart. Any workspace admin can link a group and so see which of their members are in it; set `ATLAS_GROUP_LINK_WORKSPACES` to the workspaces that should be able to.
- Connectors read only `ATLAS_SOURCES_DIR`, mounted read only into the maintenance service.
- Upgrading to 0.9.0: one database change. See the runbook.
- Upgrading to 0.8.0: see the runbook, because Keycloak is recreated.
- Upgrading to 0.7.1: one database change. See "Upgrading to 0.7.1" in the runbook.
- Upgrading to 0.7.0: one database change and a new volume. See "Upgrading to 0.7.0" in the runbook.
- Upgrading to 0.4.0: one database change, applied by the `migrate` service. See "Upgrading to 0.4.0" in the runbook.
- Upgrading to 0.3.3: run `docker compose exec api python -m atlas.reindex` afterwards. See "Upgrading to 0.3.3" in the runbook.
- Upgrading to 0.3.2: PDFs need "Process again" to use the new table handling, and the reranker downloads a model at the first question. See "Upgrading to 0.3.2" in the runbook.
- Upgrading to 0.3.1: the default search engine is now Qdrant. Either rebuild the index into it or stay on OpenSearch, following "Upgrading to 0.3.1" in the runbook.
- Upgrading to 0.3.0 and staying on OpenSearch: rebuild the search index with `docker compose exec api python -m atlas.reindex --wipe`. Older indexes keep the old graph settings and can still answer 503 to permission changes. Search returns nothing until the rebuild reaches each document, and the new index takes more disk (227 MB before and 837 MB after, for 100,000 chunks).
- Decide who gets which role and who is allowed to create workspaces: the first person to create a workspace becomes its admin.
- Set the question limits and the allowed models in Settings and in the environment.
- Set how long deleted documents wait before they are purged, and whether old conversations are removed, in Settings. Keep the `purge-ledger` volume, leave it out of backups, and replay it after a restore (see the runbook).
- Add what is not built: scheduled and off-machine backups, monitoring and alerts on the `/health` endpoints and the traces, scanning of the container images, and a review of the threat model against your own data.

## Scale

The load test (`docs/performance.md`) ran one API process against a 160-passage index on a laptop. It says nothing about a large corpus or many API processes. The search engines were measured up to 200,000 generated chunks (ADR 0019); at that size the default search effort fell just under its recall target when a caller could see everything. Limits and locks live in Postgres, so more API processes are expected to share them correctly, but that has not been run.
