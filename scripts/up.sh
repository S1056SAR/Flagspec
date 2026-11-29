#!/usr/bin/env bash
set -euo pipefail

echo "▶ Fetching official Flagsmith self-hosted Docker Compose..."
curl -fsSL https://raw.githubusercontent.com/Flagsmith/flagsmith/main/docker-compose.yml -o docker-compose.flagsmith.yml

echo "▶ Starting Self-Hosted Flagsmith (with EXPERIMENTATION_ENABLED=true)..."
docker compose -f docker-compose.flagsmith.yml up -d

echo "▶ Waiting for Flagsmith liveness and bootstrapping experimentation warehouse..."
flagspec bootstrap --wait-seconds 300
echo "✅ Flagsmith + FlagSpec environment ready (.flagspec.env written)."