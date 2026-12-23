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
  docker rm -f atlas-drill-seaweed >/dev/null 2>&1 || true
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

# Start a second SeaweedFS on the restored files and read every document back through the app's
# own storage code, comparing each file's hash with the one recorded in the restored database.
SW_IMAGE=$(docker compose config --images | grep seaweedfs)
docker run -d --name atlas-drill-seaweed --network atlas_default -v atlas_s3drill:/data \
  -e AWS_ACCESS_KEY_ID="$(docker compose exec -T seaweedfs printenv AWS_ACCESS_KEY_ID)" \
  -e AWS_SECRET_ACCESS_KEY="$(docker compose exec -T seaweedfs printenv AWS_SECRET_ACCESS_KEY)" \
  "$SW_IMAGE" server -dir=/data -s3 -master.volumeSizeLimitMB=256 >/dev/null
for _ in $(seq 1 30); do
  docker exec atlas-drill-seaweed wget -qO- http://127.0.0.1:9333/cluster/status >/dev/null 2>&1 && break
  sleep 2
done
sleep 5  # the S3 gateway comes up a moment after the master
t3=$(date +%s)
echo "files (restored store, read back through the app's storage code):"
$PSQL -d atlas_drill -F'|' -c "SELECT v.storage_key, v.content_hash FROM document_versions v
  JOIN documents d ON d.id = v.document_id AND d.tenant_id = v.tenant_id WHERE d.status <> 'deleted'" \
  | docker compose run --rm --no-deps -T \
      -e ATLAS_STORAGE_ENDPOINT=http://atlas-drill-seaweed:8333 \
      -v "$(pwd -W 2>/dev/null || pwd)/infra/ops/verify-files.py:/verify-files.py:ro" \
      api python /verify-files.py || fail=1
t4=$(date +%s)

# Rebuild a scratch search index from the restored database.
docker compose run --rm --no-deps -T api sh -c \
  'ATLAS_DATABASE_URL=$(echo "$ATLAS_DATABASE_URL" | sed "s#/atlas\$#/atlas_drill#") ATLAS_INDEX_NAME=atlas-drill python -m atlas.reindex' 2>&1 | grep -E "reindex_done" || true
t5=$(date +%s)
curl -s -X POST localhost:9200/atlas-drill/_refresh >/dev/null

check() {  # name, live value, restored value
  if [ "$2" = "$3" ]; then echo "  ok    $1: $2"; else echo "  FAIL  $1: live $2, restored $3"; fail=1; fi
}
echo "comparison (live vs restored):"
for table in tenants users documents document_versions chunks document_acl conversations messages audit_events usage_events; do
  check "$table rows" "$($PSQL -d atlas -c "SELECT count(*) FROM $table")" "$($PSQL -d atlas_drill -c "SELECT count(*) FROM $table")"
done
live_idx=$(curl -s localhost:9200/atlas-chunks-v1/_count | python -c "import sys,json;print(json.load(sys.stdin)['count'])")
new_idx=$(curl -s localhost:9200/atlas-drill/_count | python -c "import sys,json;print(json.load(sys.stdin)['count'])")
check "index passages" "$live_idx" "$new_idx"
# The restored database must still refuse to show anything without a workspace context.
rls=$($PSQL -d atlas_drill -c "SET ROLE atlas_app; SELECT count(*) FROM documents")
rls=$(echo "$rls" | tail -1)
check "documents visible to the app role with no workspace" "0" "$rls"
echo "timing: database restore $((t1 - t0))s, files $((t2 - t1))s, file read-back $((t4 - t3))s, index rebuild $((t5 - t4))s"
exit $fail
