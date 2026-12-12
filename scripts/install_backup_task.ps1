# Registers a daily Windows Scheduled Task running Match WAL base backups.
# Usage:
#   .\scripts\install_backup_task.ps1 -DbUrl "postgresql://postgres@127.0.0.1:55441/match" -WhatIf
#   .\scripts\install_backup_task.ps1 -DbUrl "postgresql://postgres@127.0.0.1:55441/match"
[CmdletBinding(SupportsShouldProcess)]
param(
  [string]$DbUrl = "postgresql://postgres@127.0.0.1:5432/match",
  [string]$BackupDir = "D:\match\backups",
  [string]$At = "02:00"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
$script = Join-Path $root "scripts\wal_backup.py"
$actionArgs = "`"$script`" backup --db-url $DbUrl --backup-dir $BackupDir --retain-days 7"
if ($PSCmdlet.ShouldProcess("Match WAL Backup ($At)", "Register scheduled task")) {
  schtasks /Create /TN "Match WAL Backup" /SC DAILY /ST $At /TR "`"$py`" $actionArgs" /F
  Write-Host "Registered task 'Match WAL Backup' daily at $At -> $BackupDir"
  schtasks /Query /TN "Match WAL Backup" /FO LIST | Select-Object -First 6
}
