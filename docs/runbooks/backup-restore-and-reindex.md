# Backup, restore and index rebuild

What holds what, and what happens if each piece is lost.

| Piece | Holds | If it is lost |
|---|---|---|
| Postgres (`atlas` database) | Everything that is a fact: workspaces, people, groups, documents, sharing rules, passage text, conversations, ratings, usage, settings, evaluation runs, the audit log | Restore from a backup. Anything after the backup is gone. |
| Object storage (SeaweedFS) | The uploaded files, as uploaded | Restore from a backup. Without the files, re-uploads and "reprocess" cannot work. The passages already in Postgres still answer questions. |
| OpenSearch or Qdrant (whichever `ATLAS_SEARCH_BACKEND` names) | Searchable copies of passage text, vectors and who may read each document | Nothing is lost. Rebuild it with `python -m atlas.reindex`. |
| Keycloak | On a laptop, demo users imported from `infra/keycloak/atlas-realm.json`. On a server, the accounts, in the `keycloak` database | Laptop: nothing is lost. Server: restore `keycloak.dump`. |
| Redis | Job queue messages | Stuck jobs are re-sent by the maintenance service. |

Take the backup before every upgrade, and on a schedule that matches how much work you can afford to lose.

## Back up

By hand:

```
infra/ops/backup.sh /path/to/backups
```

The folder it writes can only be read by the account that ran it.

On a schedule, with the `backup` service: `docker compose --profile backup up -d backup`, or `COMPOSE_PROFILES=backup` in `.env`. It writes to `ATLAS_BACKUP_DIR` (default `./backups`) every `ATLAS_BACKUP_EVERY_HOURS` (24) and keeps the last `ATLAS_BACKUP_KEEP` (7). `docker compose --profile backup run --rm backup once` takes one now. Make the folder yourself first (`mkdir backups`), so that you own what is written there; a folder Docker makes is root's. `docker compose ps` shows the service as unhealthy when the newest backup is more than two turns old. Nothing sends an alert for that.

Each backup is a folder named with the UTC time, containing `atlas.dump` (a Postgres custom-format dump), `counts.txt` (rows per table in the same snapshot), `s3data.tgz` (the file store), `SHA256SUMS`, and on a server `keycloak.dump` (the sign-in accounts). The database is dumped first and the files second, so every document in the dump has its file in the copy. Copy the folder off the machine; a backup on the same disk is not one. The dumps hold document text, chat history and e-mail addresses, so store and encrypt them as you would the database itself. `.env` is not in them.

## Check that a backup restores

```
infra/ops/restore-drill.sh /path/to/backups/<timestamp>
```

This restores into scratch copies (database `atlas_drill`, volume `atlas_s3drill`, index `atlas-drill`) and leaves live data alone. It checks the checksums, restores the dump, and unpacks the files into a scratch volume. It starts a second SeaweedFS on that volume and reads every stored document back through the app's own storage code, comparing each file's SHA-256 with the hash recorded in the restored database. It rebuilds a scratch search index on whichever engine is in use and counts each document's passages there. It compares row counts with the ones taken with the dump, so things added or purged since don't matter, and it checks that the restored database still shows the app role nothing when no workspace is selected, which proves the row-level security policies came back. It removes everything scratch and exits non-zero if anything differs. CI runs it on every change. Run it on your own backups after upgrades and at least once a quarter.

The file copy is taken from a running SeaweedFS. That is fine when nobody is uploading. On a busy system stop SeaweedFS for the copy (`docker compose stop seaweedfs`, back up, `docker compose start seaweedfs`), or the copy may catch a write half-done; the read-back check in the drill would then show it.

## Restore after losing the database

Git Bash on Windows rewrites paths that start with a slash. Run these with `export MSYS_NO_PATHCONV=1` first.

1. Stop the services that write, and scheduled backups so that none is taken of a half-restored database: `docker compose stop api worker maintenance backup`.
2. Recreate an empty database and restore into it, as the superuser:
   ```
   docker compose exec -T postgres psql -U atlas_admin -d postgres -c "DROP DATABASE IF EXISTS atlas WITH (FORCE)" -c "CREATE DATABASE atlas OWNER atlas_owner"
   docker compose exec -T postgres sh -c 'cat > /tmp/atlas.dump' < /path/to/backups/<timestamp>/atlas.dump
   docker compose exec -T postgres pg_restore -U atlas_admin -d atlas --no-owner --role=atlas_owner /tmp/atlas.dump
   docker compose exec -T postgres rm -f /tmp/atlas.dump
   ```
3. Put back the connection rules that the first-start script sets, which a recreated database does not have:
   ```
   docker compose exec -T postgres psql -U atlas_admin -d atlas -c "REVOKE ALL ON DATABASE atlas FROM PUBLIC" -c "GRANT CONNECT ON DATABASE atlas TO atlas_app"
   ```
4. Run `docker compose run --rm migrate`. It does nothing if the dump is current, and brings an older dump up to date.
5. Restore the files if the volume was lost too (next section). On a server, restore the accounts as well: stop `keycloak`, recreate the `keycloak` database owned by the `keycloak` role, `pg_restore --no-owner --role=keycloak` the `keycloak.dump` into it, and start `keycloak` again.
6. Purge again what had been purged since the backup was taken: `docker compose run --rm --no-deps maintenance python -m atlas.purge_replay`. It reads the ledger on the `purge-ledger` volume, which a restore doesn't touch, and prints any document it left alone because of a legal hold.
7. Rebuild the search index with a wipe. The index may describe documents or sharing that the restored database does not have, and only a wipe removes those entries. The API is still stopped, so use `run`: `docker compose run --rm --no-deps api python -m atlas.reindex --wipe`.
8. Start the API alone, `docker compose up -d api`. Holds placed after the backup was taken are gone, and so are changes to the purge and retention settings. Put the holds back and check both settings before the next step: the maintenance service starts removing things as soon as it runs.
9. Start everything else: `docker compose up -d`.

## Restore after losing the file store

```
docker run --rm -v atlas_s3data:/data -v /path/to/backups/<timestamp>:/backup:ro alpine tar xzf /backup/s3data.tgz -C /data
docker compose restart seaweedfs
```

An older copy of the files brings back the files of documents purged since it was made, so purge those again: `docker compose run --rm --no-deps maintenance python -m atlas.purge_replay`.

Then check it the way the drill does: read the files back and compare hashes (`infra/ops/verify-files.py`, fed `storage_key|content_hash` lines from `document_versions`), and reprocess one document.

## Rebuild the search index

```
docker compose exec api python -m atlas.reindex --wipe      # stack running
docker compose run --rm --no-deps api python -m atlas.reindex --wipe      # services stopped
```

The index holds nothing that is not derived. For each document in every workspace the command reads the current version's passages from Postgres, recomputes the vectors, applies the sharing rules as they are in the database now, and writes them. Documents that are deleted are skipped. Without `--wipe` it only adds and updates entries, so anything the index holds for a document that no longer exists, or a share that was removed since, stays. Use it to repair an index that is missing entries. After a restore, or whenever the index may hold too much, use `--wipe`. Search returns nothing until the rebuild reaches each document, so schedule it when that is acceptable.

On 2026-12-23 a wipe and rebuild of the live index took 6 seconds for 48 documents and 160 passages, and the search results for three different users were identical before and after.

If you change the embedding model, set a new `ATLAS_INDEX_NAME` first and then rebuild. An index holds vectors from one model, and the API refuses to start using one built by another. The old index can be deleted once the new one is serving.

## Upgrading to 1.0.0

Back up, then `docker compose up -d --build`. One database change, no reindex. `/metrics` stays off until `ATLAS_METRICS_TOKEN` is set. The development stack is unchanged otherwise.

## Upgrading to 0.9.1

`docker compose up -d --build`. No database change. A Slack source needs `ATLAS_SLACK_TOKEN`; the sample export needs nothing.

## Upgrading to 0.9.0

Back up, then `docker compose up -d --build`. One database change, no reindex. Nothing syncs until `ATLAS_CONNECTORS` is set. Synced permissions match only people who have signed in since the upgrade. Synced documents are in the database backup; their source folder is yours to back up.

## Upgrading to 0.8.0

Back up, then `docker compose up -d --build`. One database change, no reindex.

Keycloak now keeps its data in a volume and is recreated once. The demo accounts have fixed ids, so their workspaces carry over, but anything added by hand in the Keycloak console before this is lost. The realm file is read only when the volume is new, so later changes to it (or to `ATLAS_SIGNUP_ENABLED`) are made in the Keycloak console. Removing the `kcdata` volume reads the file again and deletes registered accounts.

## Upgrading to 0.7.1

Back up, then `docker compose up -d --build`. One database change, no reindex. New limits apply at once: 10,000 documents and 10 GB of uploaded files per workspace, which an admin can change in Settings. Personal data hints appear for files processed from now on.

If you turn on `ATLAS_STORAGE_ENCRYPTION_KEY`, keep a copy of the key apart from the backups. It is in none of them, and a restore without it gets back a database whose files can't be read. Files uploaded earlier stay as they were.

## Upgrading to 0.7.0

Back up, then `docker compose up -d --build`. The database change runs by itself and there is no reindex.

- Documents deleted before the upgrade count as deleted on the day you upgrade, so the first purge of them is 7 days later. Put a legal hold on anything that must stay, or raise the waiting time in Settings, before then. A deleted document isn't listed in Documents; the Deletion screen lists them, and an admin can hold each one there.
- A new volume, `purge-ledger`, is created. Leave it out of backups.
- After a purge, saved answers that used the document show a removal note.

## Upgrading to 0.4.0

Back up, then `docker compose up -d --build`. The `migrate` service applies one database change (0012) before the API starts. No reindex is needed.

- Research mode is allowed by the server and off in every workspace. An admin turns it on in Settings. `ATLAS_RESEARCH_ENABLED=false` removes it from the server.
- It sends several times more text to the model per question. With a hosted model, decide that before turning it on. The local model was not measured with it and probably needs a larger `ATLAS_LLM_NUM_CTX`.
- Downgrading the database deletes researched answers that saved a title without a passage.

## Upgrading to 0.3.3

Back up, then `docker compose up -d --build`, then `docker compose exec api python -m atlas.reindex`. There is no database change. Search keeps working while it runs, and no `--wipe` is needed.

- The model is now shown how each passage's document begins, and the passages next to it, so prompts are longer and a hosted model costs a little more per question. `ATLAS_ANSWER_OPENING_CHARS=0` and `ATLAS_ANSWER_WITH_NEIGHBOURS=false` turn them off.
- Search indexes the same opening line. The reindex adds it to documents already there. `ATLAS_INDEX_OPENING_CHARS=0` turns it off; reindex again after changing it.
- One document may now supply five passages (`ATLAS_ANSWER_MAX_PER_DOCUMENT`).


Back up, then `docker compose up -d --build`. There is no database change and no reindex to run.

- Files already uploaded keep their old passages, and passages now keep their line breaks, which matters most for tables, spreadsheets and lists. `atlas.reindex` rebuilds the index from stored passages and does not read files again. PDFs are marked "Read by an older version of the reader"; open one and press "Process again". Other files are not marked, and uploading the same file again is refused as a duplicate. Call `POST /api/v1/documents/{id}/reprocess` for the ones that matter; the button is only shown for files that failed or can hold pictures.
- A reranker is now on. It downloads about 80 MB from Hugging Face at the first question, so the machine needs to reach it once. If it cannot, answers use search's own order and the log says `rerank_failed`; in a test with no network the first question waited about 12 seconds for the download to fail, later ones did not wait, and it is tried again after five minutes. Turn it off with `ATLAS_RERANKER=none`.
- A follow-up question is now rewritten by the answering model before search, which is one more model call. Turn it off with `ATLAS_REWRITE_FOLLOW_UPS=false`.

## Upgrading to 0.3.1

The default engine changed from OpenSearch to Qdrant. Pick one before starting the new version on existing data.

To stay on OpenSearch, put `ATLAS_SEARCH_BACKEND=opensearch` and `COMPOSE_PROFILES=opensearch` in `.env`, then `docker compose up -d --build`. Both lines are needed: without the profile the OpenSearch container does not start.

To move to Qdrant:

1. Remove the `ATLAS_SEARCH_BACKEND=opensearch` and `COMPOSE_PROFILES=opensearch` lines from `.env` if they are there, and add `ATLAS_QDRANT_API_KEY=` with a long random value.
2. `docker compose up -d --build`.
3. `docker compose exec api python -m atlas.reindex --wipe`. Do this before anyone uploads or asks questions. Until it finishes, search misses documents, and the `search_index_empty` warning on `/health/ready` goes away after the first document even while others are still missing.
4. `docker compose --profile opensearch stop opensearch`. Its container keeps running until you do.

## Switch the search engine

The index can be held by OpenSearch or by Qdrant. Nothing is migrated between them: the other engine's index is built from Postgres.

1. In `.env`, set `ATLAS_SEARCH_BACKEND=opensearch` and `COMPOSE_PROFILES=opensearch`. For Qdrant, the default, set `ATLAS_SEARCH_BACKEND=qdrant` and remove `COMPOSE_PROFILES`.
2. Run `docker compose up -d`, which starts the engine and recreates the services so they read the setting.
3. If you left OpenSearch, stop its container to get the memory back: `docker compose --profile opensearch stop opensearch`.
4. Build the index: `docker compose exec api python -m atlas.reindex --wipe`. Search returns nothing until the rebuild reaches each document.
5. Check `/health/ready`, which now checks the engine in use, and run one search as two different people.

Switching back is the same steps with the other name. The old engine's index is left as it was, and it goes stale from the moment you switch, so wipe and rebuild it if you return.

## What this does not cover

- No point-in-time recovery. A dump is a snapshot; changes since the last one are lost. Continuous archiving (WAL) is the next step if that matters.
- Backups are not encrypted or copied off the machine by anything here.
- Redis queue contents.
- Restoring one workspace out of a whole-database dump.
