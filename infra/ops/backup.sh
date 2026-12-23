#!/usr/bin/env bash
# Back up everything that cannot be rebuilt: the Postgres database and the uploaded files.
# The search index is not backed up: `python -m atlas.reindex` rebuilds it.
#
#   infra/ops/backup.sh <directory>      writes <directory>/<UTC timestamp>/{atlas.dump,s3data.tgz,SHA256SUMS}
#
# The database is dumped first and the files second, so every document row in the dump has its
# file in the copy. A file uploaded in between is an orphan, which is harmless.
set -euo pipefail
export MSYS_NO_PATHCONV=1  # Git Bash on Windows rewrites /tmp paths otherwise; harmless elsewhere
OUT=${1:?usage: backup.sh <directory>}
cd "$(dirname "$0")/../.."
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$OUT/$STAMP"
DEST=$(cd "$OUT/$STAMP" && (pwd -W 2>/dev/null || pwd))

start=$(date +%s)
docker compose exec -T postgres pg_dump -U atlas_admin -d atlas -Fc --no-owner > "$OUT/$STAMP/atlas.dump"
mid=$(date +%s)
docker run --rm -v atlas_s3data:/data:ro -v "$DEST":/backup alpine \
  tar czf /backup/s3data.tgz -C /data .
end=$(date +%s)
(cd "$OUT/$STAMP" && sha256sum atlas.dump s3data.tgz > SHA256SUMS)

echo "backup: $OUT/$STAMP"
echo "  database  $(du -h "$OUT/$STAMP/atlas.dump" | cut -f1) in $((mid - start))s"
echo "  files     $(du -h "$OUT/$STAMP/s3data.tgz" | cut -f1) in $((end - mid))s"
