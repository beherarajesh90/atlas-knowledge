#!/usr/bin/env bash
# Prove a backup restores, without touching live data.
#
#   infra/ops/restore-drill.sh <backup directory>     (the timestamped one that backup.sh made)
#
# Restores the dump into a scratch database (atlas_drill) and the files into a scratch volume,
# reads every file back, rebuilds a scratch search index (atlas-drill) on the engine in use, and
# checks the row counts against those taken with the dump and that row-level security survived.
# Nothing is compared with the live system, which has moved on: things were added and purged.
# Everything scratch is removed at the end, pass or fail.
set -euo pipefail
export MSYS_NO_PATHCONV=1  # Git Bash on Windows rewrites /tmp paths otherwise; harmless elsewhere
SRC=${1:?usage: restore-drill.sh <backup directory>}
cd "$(dirname "$0")/../.."
SRC_ABS=$(cd "$SRC" && (pwd -W 2>/dev/null || pwd))
PSQL="docker compose exec -T postgres psql -U atlas_admin -v ON_ERROR_STOP=1 -tA"
fail=0
# Runs verify-index.py inside the stack against the scratch index.
drill_index() {
  docker compose run --rm --no-deps -T -e ATLAS_INDEX_NAME=atlas-drill \
    -v "$(pwd -W 2>/dev/null || pwd)/infra/ops/verify-index.py:/verify-index.py:ro" \
    api python /verify-index.py "$@"
}
cleanup() {
  $PSQL -d postgres -c "DROP DATABASE IF EXISTS atlas_drill WITH (FORCE)" >/dev/null 2>&1 || true
  $PSQL -d postgres -c "DROP DATABASE IF EXISTS atlas_drill_kc WITH (FORCE)" >/dev/null 2>&1 || true
  docker rm -f atlas-drill-seaweed >/dev/null 2>&1 || true
  docker volume rm -f atlas_s3drill >/dev/null 2>&1 || true
  drill_index --delete </dev/null >/dev/null 2>&1 || true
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
# The store's keys go through the environment, so they are on no command line.
AWS_ACCESS_KEY_ID="$(docker compose exec -T seaweedfs printenv AWS_ACCESS_KEY_ID)" \
AWS_SECRET_ACCESS_KEY="$(docker compose exec -T seaweedfs printenv AWS_SECRET_ACCESS_KEY)" \
docker run -d --name atlas-drill-seaweed --network atlas_default -v atlas_s3drill:/data \
  -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY \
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

# Rebuild a scratch search index from the restored database, on whichever engine is in use.
DRILL_DB='ATLAS_DATABASE_URL=$(echo "$ATLAS_DATABASE_URL" | sed "s#/atlas\$#/atlas_drill#")'
docker compose run --rm --no-deps -T -e ATLAS_INDEX_NAME=atlas-drill api sh -c \
  "$DRILL_DB python -m atlas.reindex" 2>&1 | grep -E "reindex_done" || { echo "  FAIL  the index could not be rebuilt"; fail=1; }
t5=$(date +%s)
echo "search index:"
$PSQL -d atlas_drill -F'|' -c "SELECT d.tenant_id, d.id, count(c.id) FROM documents d
  JOIN chunks c ON c.document_id = d.id AND c.version_id = d.current_version_id
  WHERE d.status <> 'deleted' GROUP BY d.tenant_id, d.id" \
  | drill_index || fail=1

check() {  # name, value when backed up, restored value
  if [ "$2" = "$3" ]; then echo "  ok    $1: $2"; else echo "  FAIL  $1: $2 when backed up, $3 restored"; fail=1; fi
}
echo "rows (taken with the dump vs restored):"
if [ -f "$SRC/counts.txt" ]; then
  while IFS='|' read -r table count; do
    check "$table rows" "$count" "$($PSQL -d atlas_drill -c "SELECT count(*) FROM $table" </dev/null)"
  done < <(tr -d '\r' < "$SRC/counts.txt")
else
  echo "  none  this backup was made before counts were recorded"
fi
# The restored database must still refuse to show anything without a workspace context.
rls=$($PSQL -d atlas_drill -c "SET ROLE atlas_app; SELECT count(*) FROM documents")
rls=$(echo "$rls" | tail -1)
check "documents visible to the app role with no workspace" "0" "$rls"
has_keycloak=$($PSQL -d postgres -c "SELECT count(*) FROM pg_database WHERE datname = 'keycloak'" </dev/null)
if [ "$has_keycloak" = 1 ] && [ ! -f "$SRC/keycloak.dump" ]; then
  echo "  FAIL  sign-in accounts: this server has a keycloak database and the backup has no dump of it"
  fail=1
fi
if [ -f "$SRC/keycloak.dump" ]; then
  $PSQL -d postgres -c "CREATE DATABASE atlas_drill_kc" >/dev/null
  docker compose exec -T postgres sh -c 'cat > /tmp/keycloak.dump' < "$SRC/keycloak.dump"
  docker compose exec -T postgres pg_restore -U atlas_admin -d atlas_drill_kc --no-owner /tmp/keycloak.dump
  docker compose exec -T postgres rm -f /tmp/keycloak.dump
  realms=$($PSQL -d atlas_drill_kc -c "SELECT count(*) FROM realm WHERE name IN ('master', 'atlas')" </dev/null)
  check "sign-in realms" "2" "$realms"
  accounts=$($PSQL -d atlas_drill_kc -c "SELECT count(*) FROM user_entity" </dev/null)
  if [ "$accounts" -ge 1 ]; then echo "  ok    sign-in accounts restored: $accounts"; else echo "  FAIL  no sign-in accounts restored"; fail=1; fi
fi
echo "timing: database restore $((t1 - t0))s, files $((t2 - t1))s, file read-back $((t4 - t3))s, index rebuild $((t5 - t4))s"
exit $fail
