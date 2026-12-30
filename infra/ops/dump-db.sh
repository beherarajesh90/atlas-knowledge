#!/usr/bin/env bash
# Dump the database and count its rows as they are in the same snapshot, so that the restore
# drill can compare a restored copy with what was there, whatever has happened since.
#
#   dump-db.sh <directory>     writes atlas.dump and counts.txt. PG* say where and who.
set -euo pipefail
out=${1:?usage: dump-db.sh <directory>}
tables="tenants users documents document_versions chunks document_acl conversations messages audit_events usage_events"

# The snapshot lasts as long as the transaction that exported it, so that session stays open.
coproc session { psql -qtAX -v ON_ERROR_STOP=1 -d atlas; }
ask() {
  echo "$1" >&"${session[1]}"
  IFS= read -r -t 60 answer <&"${session[0]}"
}
ask "BEGIN ISOLATION LEVEL REPEATABLE READ; SELECT pg_export_snapshot();"
snapshot=$answer
: > "$out/counts.txt"
for table in $tables; do
  ask "SELECT '$table|' || count(*) FROM $table;"
  echo "$answer" >> "$out/counts.txt"
done
pg_dump -d atlas -Fc --no-owner --snapshot="$snapshot" -f "$out/atlas.dump"
echo "COMMIT;" >&"${session[1]}"
