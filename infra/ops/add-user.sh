#!/usr/bin/env bash
# Add a person who can sign in, on a server set up with docker-compose.prod.yml. The console
# isn't reachable from outside, so this is how accounts are made.
#
#   infra/ops/add-user.sh <username> <email> <first name> <last name>
#
# Prints a password that has to be changed at the first sign-in. Set ATLAS_USER_PASSWORD to
# choose one that doesn't. The address is recorded as verified, so make sure it is theirs:
# connectors give access by it.
set -euo pipefail
export MSYS_NO_PATHCONV=1
[ $# -eq 4 ] || { echo "usage: add-user.sh <username> <email> <first name> <last name>"; exit 1; }
cd "$(dirname "$0")/../.."
compose=(docker compose -f docker-compose.yml -f docker-compose.prod.yml)
kcadm() { "${compose[@]}" exec -T keycloak /opt/keycloak/bin/kcadm.sh "$@" --config /tmp/kcadm.config; }
json() { local s=${1//\\/\\\\}; printf '"%s"' "${s//\"/\\\"}"; }

# The administrator's password is read inside the container, from the environment, so it is on
# no command line. Keycloak takes a minute or two to answer on a new server.
sign_in() {
  "${compose[@]}" exec -T keycloak sh -c 'KC_CLI_PASSWORD="$KC_BOOTSTRAP_ADMIN_PASSWORD" \
    /opt/keycloak/bin/kcadm.sh config credentials --server http://localhost:8080/idp \
    --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME" --config /tmp/kcadm.config' </dev/null >/dev/null 2>&1
}
trap '"${compose[@]}" exec -T keycloak rm -f /tmp/kcadm.config >/dev/null 2>&1 || true' EXIT
for attempt in $(seq 1 40); do
  sign_in && break
  [ "$attempt" -lt 40 ] || { echo "can't sign in to Keycloak: is the server setup running?"; exit 1; }
  sleep 4
done

if [ -n "${ATLAS_USER_PASSWORD:-}" ]; then
  password=$ATLAS_USER_PASSWORD temporary=false actions=""
else
  password=$(head -c 18 /dev/urandom | base64 | tr '+/' 'xy') temporary=true actions='"UPDATE_PASSWORD"'
fi
# One request with the password in it: if Keycloak refuses the password, no account is made.
printf '{"username":%s,"email":%s,"firstName":%s,"lastName":%s,"enabled":true,"emailVerified":true,"requiredActions":[%s],"credentials":[{"type":"password","value":%s,"temporary":%s}]}' \
  "$(json "$1")" "$(json "$2")" "$(json "$3")" "$(json "$4")" "$actions" "$(json "$password")" "$temporary" \
  | kcadm create users -r atlas -f -
if [ "$temporary" = true ]; then
  echo "password for $1, to be changed at first sign-in: $password"
fi
