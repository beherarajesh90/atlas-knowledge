# 0036: Operations and a setup for one server

Status: accepted (version 1.0.0).

## Context

The stack ran on a laptop with a development identity provider and every port on 127.0.0.1. Nothing reported its health beyond two endpoints, backups were run by hand, and the restore drill still looked at OpenSearch after Qdrant became the default.

## Decisions

`/metrics` is written by hand in the Prometheus format, so it adds no dependency. It is off until a token is set, and carries numbers and fixed words only. Totals across workspaces come from one database function, because row-level security shows the runtime role nothing without a workspace. Alert rules are a file that CI checks, and a test fails if a rule names a metric that isn't printed.

Backups are a Compose service behind a profile, built on the Postgres image, with the file store mounted read only. The dump and the row counts come from one snapshot, so the restore drill compares a restored copy with what was there when the backup was made, whatever has been added or purged since. The drill rebuilds the index on whichever engine is in use and counts each document's passages.

A server is one Compose overlay. Caddy gets the certificate and is the only thing published. It passes on the app, the API, `/mcp`, the realm's sign-in pages and each person's account page; the Keycloak console, the master realm and `/metrics` aren't reachable. Keycloak runs in production mode with its own database and a realm that has no accounts and no password sign-in for scripts. Accounts are added with a script that runs Keycloak's own tool inside its container. CI starts this setup for `localhost`, signs in with a browser and restores a backup of it.

## What is given up

One server is one point of failure, and there is no high availability. The containers talk to each other without TLS. Nothing sends an alert when backups stop; the service only shows as unhealthy. Without the console, managing accounts beyond adding one means using `kcadm.sh` by hand. There is no mail server, so nobody can reset a forgotten password alone. Metrics have no dashboard, and nothing sends the alerts until the operator runs Prometheus and Alertmanager.
