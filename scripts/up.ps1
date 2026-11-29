$ErrorActionPreference = "Stop"

Write-Host "▶ Downloading official Flagsmith self-hosted Docker Compose..." -ForegroundColor Cyan
Invoke-WebRequest `
  -Uri "https://raw.githubusercontent.com/Flagsmith/flagsmith/main/docker-compose.yml" `
  -OutFile "docker-compose.flagsmith.yml"

Write-Host "▶ Starting Self-Hosted Flagsmith (with EXPERIMENTATION_ENABLED=true)..." -ForegroundColor Cyan
docker compose -f docker-compose.flagsmith.yml up -d

Write-Host "▶ Waiting for Flagsmith liveness and bootstrapping experimentation warehouse..." -ForegroundColor Cyan
flagspec bootstrap --wait-seconds 300

Write-Host "✅ Flagsmith + FlagSpec environment ready (.flagspec.env written)." -ForegroundColor Green