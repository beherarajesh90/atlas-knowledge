#!/usr/bin/env bash
# The backup service: every few hours, the database and the uploaded files, keeping the last few.
# It writes the same folders as backup.sh, so restore-drill.sh checks either.
#
#   backup-service.sh          run for as long as the container does
#   backup-service.sh once     take one backup now and stop
#   backup-service.sh healthy  fail when the newest backup is more than two turns old
set -euo pipefail
umask 077  # a backup holds everything
every=${ATLAS_BACKUP_EVERY_HOURS:-24}
keep=${ATLAS_BACKUP_KEEP:-7}
for number in "$every" "$keep"; do
  [[ $number =~ ^[1-9][0-9]*$ ]] || { echo "ATLAS_BACKUP_EVERY_HOURS and ATLAS_BACKUP_KEEP are whole numbers, 1 or more"; exit 1; }
done
# Only folders this script and backup.sh name are ever counted or removed.
complete() { find /backups -mindepth 1 -maxdepth 1 -type d -name '????????T??????Z' | sort; }

take() {
  local stamp partial status=0
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  partial=/backups/.partial-$stamp
  mkdir -p "$partial"
  # Database first, so that every document in the dump has its file in the copy.
  bash /ops/dump-db.sh "$partial"
  # On a server Keycloak keeps the accounts in a database of its own.
  if [ -n "$(psql -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = 'keycloak'")" ]; then
    pg_dump -d keycloak -Fc --no-owner -f "$partial/keycloak.dump"
  fi
  tar czf "$partial/s3data.tgz" -C /files . || status=$?
  # 1 means a file changed while it was read, which the store does as it runs.
  [ "$status" -le 1 ]
  (cd "$partial" && sha256sum -- *.dump s3data.tgz counts.txt > SHA256SUMS)
  # Owned by whoever owns the folder they are written to, so that person can read and copy them.
  chown -R --reference=/backups "$partial" 2>/dev/null || true
  mv "$partial" "/backups/$stamp"
  echo "backup: $stamp"
  complete | head -n "-$keep" | while IFS= read -r old; do
    rm -rf -- "$old"
    echo "removed: ${old##*/}"
  done
}

age() { echo $(($(date +%s) - $(stat -c %Y "$1"))); }

if [ "${1:-}" = once ]; then
  take
  exit 0
fi
if [ "${1:-}" = healthy ]; then
  newest=$(complete | tail -n 1)
  [ -n "$newest" ] && [ "$(age "$newest")" -lt $((every * 7200)) ]
  exit
fi
while true; do
  newest=$(complete | tail -n 1)
  # Judged by the newest folder, so that restarts don't push older backups out.
  if [ -z "$newest" ] || [ "$(age "$newest")" -ge $((every * 3600)) ]; then
    # A failure is tried again at the next look; what is left of it is removed first.
    rm -rf -- /backups/.partial-*
    # In a process of its own: inside `take ||` bash would carry on past a failed dump.
    bash "$0" once || echo "backup failed"
  fi
  sleep 600
done
