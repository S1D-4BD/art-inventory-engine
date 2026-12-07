#!/usr/bin/env bash

set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
STATE_DIR="${HOME}/inventory-state"
LOG_DIR="${HOME}/logs"
RUN_HOUR=7

cd "$REPO_DIR"

echo "1/4 Python environment"
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -r requirements.txt

echo "2/4 Alert history, kept outside the repo so git pull never touches it"
mkdir -p "$STATE_DIR" "$LOG_DIR"
if [ ! -f "$STATE_DIR/alerts_state.json" ]; then
  if [ -f data/alerts_state.json ]; then
    cp data/alerts_state.json "$STATE_DIR/alerts_state.json"
  else
    echo '{"sent": {}}' > "$STATE_DIR/alerts_state.json"
  fi
fi

echo "3/4 Tests"
.venv/bin/python -m unittest discover -s tests

echo "4/4 Daily schedule"
chmod +x deploy/daily_run.sh
sudo tee /etc/cron.d/inventory-engine > /dev/null <<EOF
CRON_TZ=America/Toronto
0 ${RUN_HOUR} * * * ec2-user ${REPO_DIR}/deploy/daily_run.sh >> ${LOG_DIR}/inventory-engine.log 2>&1
EOF
sudo chmod 644 /etc/cron.d/inventory-engine

echo "Done. Next run: every day at ${RUN_HOUR}:00 (Montreal)."