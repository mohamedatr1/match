# Match — start everything without Docker (API + built UI, single origin).
# Default port: 3105  (override with -Port).
# Usage (repo root):  .\scripts\start.ps1               -> builds UI, serves API+UI on http://127.0.0.1:3105
#                     .\scripts\start.ps1 -Port 8011    -> another port
#                     .\scripts\start.ps1 -Dev          -> backend :3105 + Vite dev UI :5174 (hot reload)
# First run (no match.db): migrations + synthetic demo workspace (python -m app.demo_seed).
param([switch]$Dev, [int]$Port = 3105)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
  Write-Host "Creating virtualenv (.venv) and installing backend deps..."
  python -m venv (Join-Path $root ".venv")
  & $py -m pip install -q -r (Join-Path $root "backend\requirements-dev.txt")
}
Set-Location (Join-Path $root "backend")
$env:DATABASE_URL = "sqlite:///./match.db"
if (-not (Test-Path "match.db")) {
  Write-Host "Initialising database (alembic upgrade head) + synthetic demo workspace..."
  & $py -m alembic upgrade head
  & $py -m app.demo_seed
}
if ($Dev) {
  Write-Host "Dev mode: API http://127.0.0.1:$Port/docs  ·  UI http://localhost:5174"
  $api = Start-Process $py -ArgumentList "-m","uvicorn","app.main:app","--port","$Port" -PassThru -NoNewWindow
  try {
    Set-Location (Join-Path $root "frontend")
    if (-not (Test-Path "node_modules")) { npm install }
    npm run dev
  } finally { Stop-Process $api.Id -ErrorAction SilentlyContinue }
} else {
  Write-Host "Building frontend..."
  Push-Location (Join-Path $root "frontend"); npm run build; Pop-Location
  Write-Host "Match is starting: http://127.0.0.1:$Port   (demo workspace: demo@match.local / Demo-pass-123)"
  Start-Process "http://127.0.0.1:$Port"
  & $py -m uvicorn app.main:app --host 127.0.0.1 --port $Port
}
