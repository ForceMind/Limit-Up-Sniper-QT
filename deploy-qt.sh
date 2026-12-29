#!/usr/bin/env bash
# Local source deployment. Example limits: AI_DAILY_BUDGET_CNY=6.0 AI_DAILY_MAX_CALLS=1500
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -f .env ]; then
    (umask 077; cp .env.example .env)
fi
docker compose up --build -d
