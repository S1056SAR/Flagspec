$ErrorActionPreference = "Stop"

if (-not (Get-Command podman -ErrorAction SilentlyContinue)) {
    $podmanInstallDir = Join-Path $env:ProgramFiles "RedHat\Podman"
    if (Test-Path (Join-Path $podmanInstallDir "podman.exe")) {
        $env:PATH = "$podmanInstallDir;$env:PATH"
    } else {
        throw "Podman CLI was not found on PATH or in '$podmanInstallDir'. Add the Podman install directory to PATH or install the Podman CLI."
    }
}

# 1. Verify Podman machine is running (init with 2.5 GB RAM cap if missing)
$machines = @(podman machine list --format json | ConvertFrom-Json)
if ($machines.Count -eq 0) {
    Write-Host "▶ Initializing slim Podman VM (2 vCPU, 2.5 GB RAM for 8 GB host)..." -ForegroundColor Cyan
    podman machine init --cpus 2 --memory 2560
    $machines = @(podman machine list --format json | ConvertFrom-Json)
}
$machine = $machines | Where-Object { $_.Default } | Select-Object -First 1
if ($null -eq $machine) {
    throw "No default Podman machine was found."
}
if ($machine.Running) {
    Write-Host "▶ Podman machine '$($machine.Name)' is already running." -ForegroundColor Cyan
} else {
    podman machine start $machine.Name 2>$null | Out-Null
}

# 2. Download Flagsmith official compose file as docker-compose.yml
Write-Host "▶ Downloading official Flagsmith Compose file..." -ForegroundColor Cyan
Invoke-WebRequest `
  -Uri "https://raw.githubusercontent.com/Flagsmith/flagsmith/main/docker-compose.yml" `
  -OutFile "docker-compose.yml"

# 3. Deterministic startup (avoids podman-compose `service_completed_successfully` race)
Write-Host "▶ Starting Postgres..." -ForegroundColor Cyan
podman compose up -d postgres

Write-Host "▶ Waiting for Postgres readiness..." -ForegroundColor Cyan
for ($i = 0; $i -lt 30; $i++) {
    podman exec flagsmith_postgres pg_isready -d flagsmith -U postgres 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) { break }
    Start-Sleep -Seconds 2
}

Write-Host "▶ Running Flagsmith DB migrations synchronously..." -ForegroundColor Cyan
podman compose run --rm migrate-db

Write-Host "▶ Starting Flagsmith API/UI + Task Processor..." -ForegroundColor Cyan
podman compose up -d flagsmith flagsmith-task-processor

Write-Host "▶ Bootstrapping Flagsmith experimentation project & warehouse..." -ForegroundColor Cyan
flagspec bootstrap --wait-seconds 300

Write-Host "✅ Flagsmith (Podman) + FlagSpec ready." -ForegroundColor Green