#!/usr/bin/env bash

set -euo pipefail

REGION="us-east-1"
DB_HOST="art-base-staging.cluster-c6hcccgey034.us-east-1.rds.amazonaws.com"
DB_NAME="art_base_staging"
DB_USER="celina"
WEBHOOK_PARAMETER="/iconic/jobs/inventory-engine/teams-webhook"
STATE_FILE="${HOME}/inventory-state/alerts_state.json"

cd "$(dirname "$0")/.."
echo "=== $(date '+%Y-%m-%d %H:%M:%S %Z') start"

# fetch the latest code and inventory mapping, a failed pull must not block the alerts
git pull --ff-only --quiet || echo "WARNING: git pull failed, running the code already on disk"
.venv/bin/pip install --quiet --disable-pip-version-check -r requirements.txt

# secrets are never written to disk, read from Parameter Store at every run
TEAMS_WEBHOOK_URL="$(aws ssm get-parameter --region "$REGION" --name "$WEBHOOK_PARAMETER" \
  --with-decryption --query Parameter.Value --output text)"
export TEAMS_WEBHOOK_URL

# CONNECTING TO DB
PGPASSWORD="$(aws rds generate-db-auth-token --region "$REGION" --hostname "$DB_HOST" \
  --port 5432 --username "$DB_USER")"
export PGPASSWORD
export DATABASE_URL="postgresql://${DB_USER}@${DB_HOST}:5432/${DB_NAME}?sslmode=require"

.venv/bin/python inventory_engine.py --days 30 --state "$STATE_FILE" "$@"
echo "=== $(date '+%Y-%m-%d %H:%M:%S %Z') end"