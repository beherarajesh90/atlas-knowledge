# Running it on a server

This is one server with Docker, a domain name and HTTPS. CI starts exactly this setup for `localhost` on Linux, signs in with a browser and restores a backup of it. It has not been run on a public server by the project.

## What you need

A Linux server with at least 8 GB of memory and 40 GB of disk, Docker with the Compose plugin, a DNS name pointing at it, and ports 80 and 443 open to it. Nothing else should be open apart from SSH.

For the answer model, an account with an OpenAI-compatible provider. A small server can't run a good local model. Put a spending limit on the key at the provider: Atlas's question limits bound use, and only the provider's limit bounds the bill. Passages from your documents are sent to that provider, so read the threat model first.

On free options: Oracle Cloud's Always Free tier has offered Arm machines large enough for this, subject to capacity in your region. The images used are published for Arm, but the project has not tested Atlas on Arm. A paid 8 GB server elsewhere costs a few dollars a month.

## Set it up

```
git clone https://github.com/beherarajesh90/atlas-knowledge.git
cd atlas-knowledge
cp .env.example .env
```

In `.env`, replace every `change-me` with its own long random value, then add:

```
COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml
ATLAS_DOMAIN=atlas.example.com
KEYCLOAK_DB_PASSWORD=<another long random value>
ATLAS_LLM_PROVIDER=openai
ATLAS_LLM_BASE_URL=<your provider's address>
ATLAS_LLM_MODEL=<the model>
ATLAS_LLM_REMOTE_API_KEY=<the key with a spending limit>
ATLAS_STORAGE_ENCRYPTION_KEY=<see the runbook; set it before the first upload>
ATLAS_METRICS_TOKEN=<a long random value, if something will scrape /metrics>
COMPOSE_PROFILES=backup
```

Keep a copy of `.env` somewhere safe and apart from the backups.

```
mkdir backups
docker compose up -d --build
infra/ops/add-user.sh yourname you@example.com Your Name
```

The second command prints a password that has to be changed at the first sign-in. Open `https://atlas.example.com`, sign in and create a workspace; you are its admin. Add others the same way, then invite them from People. The first upload downloads the embedding model, so it takes a few minutes.

The `COMPOSE_FILE` line matters: with it, plain `docker compose` commands, including the ones in the runbook, use the server setup. Without it they would put the development settings back and nobody could sign in.

## What it does and doesn't do

Caddy is the only container with published ports. It serves the web app and passes on `/api`, `/mcp`, the sign-in pages of the `atlas` realm and each person's account page (`/idp/realms/atlas/account`), where they can change their password or add a second factor. The Keycloak console, the master realm, `/health` and `/metrics` answer 404 from outside. Keycloak runs in production mode with its own database, the realm has no demo accounts and no password sign-in for scripts, and self-registration is off (`ATLAS_SIGNUP_ENABLED` is read when the realm is first imported).

The containers talk to each other in plain text on the server's private network. There is no mail server, so there is no "forgot password": reset one with `kcadm.sh` inside the keycloak container. Nothing here replicates data or moves backups off the machine.

## Keep it running

- Backups: the `backup` profile writes one folder a day to `./backups` and keeps the last seven. `docker compose ps` shows that service as unhealthy when backups have stopped; nothing sends an alert for it. Copy them off the server, and run `infra/ops/restore-drill.sh backups/<folder>` once after setting up and after upgrades.
- Updates: back up, `git pull`, then `docker compose up -d --build`. Read "Upgrading to" in `docs/runbooks/backup-restore-and-reindex.md` first.
- Metrics: scrape `http://api:8000/metrics` from a Prometheus on the same Docker network, as a job named `atlas`, with the token as a bearer token. `infra/ops/alerts.yml` has the alert rules. Sending alerts needs Alertmanager, which isn't included.
- Set `ATLAS_GROUP_LINK_WORKSPACES`, the question limits and each workspace's purge and retention settings to what you want before people arrive.

## Scale

The load test (`docs/performance.md`) ran one API process against a 160-passage index on a laptop. It says nothing about a large corpus or many API processes. The search engines were measured up to 200,000 generated chunks (ADR 0019); at that size the default search effort fell just under its recall target when a caller could see everything. Limits and locks live in Postgres, so more API processes are expected to share them correctly, but that has not been run.
