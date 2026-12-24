#!/usr/bin/env bash
# Deploy script for the billing service.
# Rollback: run ./deploy.sh --rollback within 30 minutes of a release to restore the previous image.
set -euo pipefail
if [ "${1:-}" = "--rollback" ]; then
  docker compose up -d billing@previous
else
  docker compose pull billing && docker compose up -d billing
fi
