#!/usr/bin/env bash
# Prove a backup restores, without touching live data.
#
#   infra/ops/restore-drill.sh <backup directory>     (the timestamped one that backup.sh made)
#
# Restores the dump into a scratch database (atlas_drill) and the files into a scratch volume,
# rebuilds a scratch search index (atlas-drill) from the restored database, then compares counts
# with the live system and checks row-level security survived. Everything scratch is removed at
# the end, pass or fail.
set -euo pipefail
export MSYS_NO_PATHCONV=1  # Git Bash on Windows rewrites /tmp paths otherwise; harmless elsewhere
SRC=${1:?usage: restore-drill.sh <backup directory>}
cd "$(dirname "$0")/../.."
SRC_ABS=$(cd "$SRC" && (pwd -W 2>/dev/null || pwd))
PSQL="docker compose exec -T postgres psql -U atlas_admin -v ON_ERROR_STOP=1 -tA"
fail=0
cleanup() {
  $PSQL -d postgres -c "DROP DATABASE IF EXISTS atlas_drill WITH (FORCE)" >/dev/null 2>&1 || true
  docker volume rm -f atlas_s3drill >/dev/null 2>&1 || true
  curl -s -X DELETE localhost:9200/atlas-drill >/dev/null 2>&1 || true
}
trap cleanup EXIT

(cd "$SRC" && sha256sum -c SHA256SUMS) || { echo "checksum mismatch: the backup is damaged"; exit 1; }

t0=$(date +%s)
cleanup
$PSQL -d postgres -c "CREATE DATABASE atlas_drill OWNER atlas_owner" >/dev/null
docker compose exec -T postgres sh -c 'cat > /tmp/atlas.dump' < "$SRC/atlas.dump"
docker compose exec -T postgres pg_restore -U atlas_admin -d atlas_drill --no-owner --role=atlas_owner /tmp/atlas.dump
docker compose exec -T postgres rm -f /tmp/atlas.dump
$PSQL -d atlas_drill -c "GRANT CONNECT ON DATABASE atlas_drill TO atlas_app" >/dev/null
t1=$(date +%s)

docker run --rm -v atlas_s3drill:/data -v "$SRC_ABS":/backup:ro alpine \
  tar xzf /backup/s3data.tgz -C /data
t2=$(date +%s)

docker compose run --rm --no-deps -T api sh -c \
  'ATLAS_DATABASE_URL=$(echo "$ATLAS_DATABASE_URL" | sed "s#/atlas\$#/atlas_drill#") ATLAS_INDEX_NAME=atlas-drill python -m atlas.reindex' 2>&1 | grep -E "reindex_done" || true
t3=$(date +%s)
curl -s -X POST localhost:9200/atlas-drill/_refresh >/dev/null

check() {  # name, live value, restored value
  if [ "$2" = "$3" ]; then echo "  ok    $1: $2"; else echo "  FAIL  $1: live $2, restored $3"; fail=1; fi
}
echo "comparison (live vs restored):"
for table in tenants users documents document_versions chunks document_acl conversations messages audit_events usage_events; do
  check "$table rows" "$($PSQL -d atlas -c "SELECT count(*) FROM $table")" "$($PSQL -d atlas_drill -c "SELECT count(*) FROM $table")"
done
check "files" \
  "$(docker run --rm -v atlas_s3data:/data:ro alpine sh -c 'find /data -type f | wc -l')" \
  "$(docker run --rm -v atlas_s3drill:/data:ro alpine sh -c 'find /data -type f | wc -l')"
live_idx=$(curl -s localhost:9200/atlas-chunks-v1/_count | python -c "import sys,json;print(json.load(sys.stdin)['count'])")
new_idx=$(curl -s localhost:9200/atlas-drill/_count | python -c "import sys,json;print(json.load(sys.stdin)['count'])")
check "index passages" "$live_idx" "$new_idx"
# The restored database must still refuse to show anything without a workspace context.
rls=$($PSQL -d atlas_drill -c "SET ROLE atlas_app; SELECT count(*) FROM documents")
rls=$(echo "$rls" | tail -1)
check "documents visible to the app role with no workspace" "0" "$rls"
echo "timing: database restore $((t1 - t0))s, files $((t2 - t1))s, index rebuild $((t3 - t2))s"
exit $fail
