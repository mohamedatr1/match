# Match — start everything without Docker.
# IMPORTANT: canonical Match ports are API/UI :8011 (single-origin) and Vite dev :5174.
# (Port 8000 on this machine may be held by another app — that was the cause of the
#  login "Not Found": requests hit the wrong server.)
# Usage (repo root):  .\scripts\start.ps1          -> builds UI, serves API+UI on http://127.0.0.1:8011
#                     .\scripts\start.ps1 -Dev     -> backend :8011 + Vite dev UI :5174 (hot reload)
param([switch]$Dev)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
  Write-Host "Creating virtualenv (.venv) and installing backend deps..."
  python -m venv (Join-Path $root ".venv")
  & $py -m pip install -q -r (Join-Path $root "backend\requirements.txt")
}
Set-Location (Join-Path $root "backend")
$env:DATABASE_URL = "sqlite:///./match.db"
if (-not (Test-Path "match.db")) {
  Write-Host "Initialising database (alembic upgrade head) + synthetic demo seed..."
  & $py -m alembic upgrade head
  & $py -m app.seed
}
if ($Dev) {
  Write-Host "Dev mode: API http://127.0.0.1:8011/docs  ·  UI http://localhost:5174"
  $api = Start-Process $py -ArgumentList "-m","uvicorn","app.main:app","--port","8011" -PassThru -NoNewWindow
  try {
    Set-Location (Join-Path $root "frontend")
    if (-not (Test-Path "node_modules")) { npm install }
    npm run dev
  } finally { Stop-Process $api.Id -ErrorAction SilentlyContinue }
} else {
  Write-Host "Building frontend..."
  Push-Location (Join-Path $root "frontend"); npm run build; Pop-Location
  Write-Host "Match is starting: http://127.0.0.1:8011   (login demo@match.local / Demo-pass-123 after seed)"
  Start-Process "http://127.0.0.1:8011"
  & $py -m uvicorn app.main:app --host 127.0.0.1 --port 8011
}
