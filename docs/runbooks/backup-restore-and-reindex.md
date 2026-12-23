# Backup, restore and index rebuild

What holds what, and what happens if each piece is lost.

| Piece | Holds | If it is lost |
|---|---|---|
| Postgres (`atlas` database) | Everything that is a fact: workspaces, people, groups, documents, sharing rules, passage text, conversations, ratings, usage, settings, evaluation runs, the audit log | Restore from a backup. Anything after the backup is gone. |
| Object storage (SeaweedFS) | The uploaded files, as uploaded | Restore from a backup. Without the files, re-uploads and "reprocess" cannot work. The passages already in Postgres still answer questions. |
| OpenSearch | Searchable copies of passage text, vectors and who may read each document | Nothing is lost. Rebuild it with `python -m atlas.reindex`. |
| Keycloak (development) | Demo users, imported from `infra/keycloak/atlas-realm.json` on every start | Nothing is lost in this stack. A real identity provider needs its own backup. |
| Redis | Job queue messages | Stuck jobs are re-sent by the maintenance service. |

Take the backup before every upgrade, and on a schedule that matches how much work you can afford to lose. Nothing here schedules it for you.

## Back up

```
infra/ops/backup.sh /path/to/backups
```

It writes a folder named with the UTC time, containing `atlas.dump` (a Postgres custom-format dump), `s3data.tgz` (the file store) and `SHA256SUMS`. The database is dumped first and the files second, so every document in the dump has its file in the copy. Copy the folder off the machine; a backup on the same disk is not one. The dump holds document text, chat history and email addresses, so store and encrypt it as you would the database itself.

## Check that a backup restores

```
infra/ops/restore-drill.sh /path/to/backups/<timestamp>
```

This restores into scratch copies (database `atlas_drill`, volume `atlas_s3drill`, index `atlas-drill`) and leaves live data alone. It checks the checksums, restores the dump, unpacks the files into a scratch volume, rebuilds a scratch index from the restored database, and compares row counts for ten tables, the number of files in the volume and the passage count with the live system. The file comparison counts files on disk, including SeaweedFS's own bookkeeping; it shows the copy is complete but does not prove an uploaded document can be read back from a restored store. That has not been tested. It also checks that the restored database still shows the app role nothing when no workspace is selected, which proves the row-level security policies came back. It removes the scratch copies and exits non-zero if anything differs. Run it after changing the schema and at least once a quarter.

Last run (2026-12-23, development data: 5 workspaces, 54 documents, 160 passages, 4,325 messages, dump 0.9 MB, files 1.3 MB): every comparison matched. Backup took about 1 second. Restore took 4 seconds for the database and 1 second for the files, and rebuilding the scratch index took 11 seconds. These sizes are tiny; expect the index rebuild to dominate on real data, since it embeds every passage again.

## Restore after losing the database

Git Bash on Windows rewrites paths that start with a slash. Run these with `export MSYS_NO_PATHCONV=1` first.

1. Stop the services that write: `docker compose stop api worker maintenance`.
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
5. Restore the files if the volume was lost too (next section).
6. Rebuild the search index with a wipe. The index may describe documents or sharing that the restored database does not have, and only a wipe removes those entries. The API is still stopped, so use `run`: `docker compose run --rm --no-deps api python -m atlas.reindex --wipe`.
7. Start the services again: `docker compose up -d`.

## Restore after losing the file store

```
docker run --rm -v atlas_s3data:/data -v /path/to/backups/<timestamp>:/backup:ro alpine tar xzf /backup/s3data.tgz -C /data
docker compose restart seaweedfs
```

Then spot-check by opening a document's cited passage and by reprocessing one document.

## Rebuild the search index

```
docker compose exec api python -m atlas.reindex --wipe      # stack running
docker compose run --rm --no-deps api python -m atlas.reindex --wipe      # services stopped
```

The index holds nothing that is not derived. For each document in every workspace the command reads the current version's passages from Postgres, recomputes the vectors, applies the sharing rules as they are in the database now, and writes them. Documents that are deleted are skipped. Without `--wipe` it only adds and updates entries, so anything the index holds for a document that no longer exists, or a share that was removed since, stays. Use it to repair an index that is missing entries. After a restore, or whenever the index may hold too much, use `--wipe`. Search returns nothing until the rebuild reaches each document, so schedule it when that is acceptable.

On 2026-12-23 a wipe and rebuild of the live index took 6 seconds for 48 documents and 160 passages, and the search results for three different users were identical before and after.

If you change the embedding model, set a new `ATLAS_INDEX_NAME` first and then rebuild. An index holds vectors from one model, and the API refuses to start using one built by another. The old index can be deleted once the new one is serving.

## What this does not cover

- No point-in-time recovery. A dump is a snapshot; changes since the last one are lost. Continuous archiving (WAL) is the next step if that matters.
- Backups are not encrypted, scheduled or copied off the machine by anything here.
- Keycloak's own data, in a real deployment, and Redis queue contents.
- Restoring one workspace out of a whole-database dump.
