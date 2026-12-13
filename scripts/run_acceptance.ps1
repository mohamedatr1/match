# Match — one-command acceptance suite (SQLite + PostgreSQL + Redis + live checks).
# Prerequisites: .venv with backend/requirements-dev.txt installed; server optionally
# running on :8011 for live checks (skipped with a warning if unreachable);
# REDIS_URL set to use a real Redis for the queue test (otherwise fakeredis).
# Usage: .\scripts\run_acceptance.ps1 [-SkipLive]
param([switch]$SkipLive)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
$results = @()

function Step($name, $block) {
  Write-Host "`n=== $name ===" -ForegroundColor Cyan
  & $block
  $ok = ($LASTEXITCODE -eq 0)
  $script:results += [PSCustomObject]@{ Step = $name; Passed = $ok }
  Write-Host ($(if ($ok) { "PASS" } else { "FAIL" }) + "  $name") -ForegroundColor $(if ($ok) { "Green" } else { "Red" })
}

Push-Location $root
Step "pytest (SQLite)" { & $py -m pytest backend\tests -q 2>$null | Select-Object -Last 2 }
Step "PostgreSQL verify (embedded)" { & $py scripts\pg_verify.py 2>&1 | Select-String -Pattern "passed|PG VERIFY|n_pairs" | Select-Object -Last 3 }
Step "Backup/restore verify (embedded PG)" { & $py scripts\backup_restore_verify.py 2>$null | Select-Object -Last 3 }
Step "WAL PITR drill (embedded PG)" { & $py -u scripts\wal_restore_verify.py 2>$null | Select-Object -Last 3 }
Step "Frontend build" { npm run build --prefix frontend 2>&1 | Select-Object -Last 2 }
if (-not $SkipLive) {
  Step "Live HTTP E2E (server :8011)" { & $py scripts\e2e_live.py 2>$null | Select-Object -Last 2 }
  Step "Load + race invariants (live)" { & $py scripts\load_test.py 2>&1 | Select-Object -Last 4 }
  Step "Browser smoke (live)" { node frontend\browser_smoke.mjs 2>&1 | Select-Object -Last 3 }
}
Pop-Location

Write-Host "`n===== ACCEPTANCE SUMMARY =====" -ForegroundColor Cyan
$results | Format-Table -AutoSize
if ($results.Where({ -not $_.Passed }).Count -gt 0) { exit 1 }
Write-Host "ALL ACCEPTANCE SUITES PASSED"
