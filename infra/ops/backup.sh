#!/usr/bin/env bash
# Back up everything that cannot be rebuilt: the Postgres database and the uploaded files.
# The search index is not backed up: `python -m atlas.reindex` rebuilds it.
#
#   infra/ops/backup.sh <directory>      writes <directory>/<UTC timestamp>/ with atlas.dump,
#                                        counts.txt, s3data.tgz and SHA256SUMS
#
# The database is dumped first and the files second, so every document row in the dump has its
# file in the copy. A file uploaded in between is an orphan, which is harmless.
set -euo pipefail
umask 077  # a backup holds everything
export MSYS_NO_PATHCONV=1  # Git Bash on Windows rewrites /tmp paths otherwise; harmless elsewhere
OUT=${1:?usage: backup.sh <directory>}
cd "$(dirname "$0")/../.."
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
# Written under another name and renamed at the end, so that an interrupted one never counts.
PART=$OUT/.manual-$STAMP
mkdir -p "$PART"
DEST=$(cd "$PART" && (pwd -W 2>/dev/null || pwd))

start=$(date +%s)
docker compose exec -T postgres sh -c 'rm -rf /tmp/atlas-backup && mkdir /tmp/atlas-backup'
docker compose exec -T -e PGUSER=atlas_admin postgres bash -s /tmp/atlas-backup < infra/ops/dump-db.sh
for file in atlas.dump counts.txt; do
  docker compose exec -T postgres cat "/tmp/atlas-backup/$file" > "$PART/$file"
done
docker compose exec -T postgres rm -rf /tmp/atlas-backup
# On a server Keycloak keeps the accounts in a database of its own.
if [ -n "$(docker compose exec -T postgres psql -U atlas_admin -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = 'keycloak'")" ]; then
  docker compose exec -T postgres pg_dump -U atlas_admin -d keycloak -Fc --no-owner > "$PART/keycloak.dump"
fi
mid=$(date +%s)
docker run --rm -v atlas_s3data:/data:ro -v "$DEST":/backup alpine \
  tar czf /backup/s3data.tgz -C /data .
end=$(date +%s)
(cd "$PART" && sha256sum -- *.dump s3data.tgz counts.txt > SHA256SUMS)

mv "$PART" "$OUT/$STAMP"
echo "backup: $OUT/$STAMP"
echo "  database  $(du -h "$OUT/$STAMP/atlas.dump" | cut -f1) in $((mid - start))s"
echo "  files     $(du -h "$OUT/$STAMP/s3data.tgz" | cut -f1) in $((end - mid))s"
