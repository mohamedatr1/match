@echo off
REM Match launcher (no Docker). Builds the UI and serves API+UI on http://127.0.0.1:8011
powershell -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1" %*
pause
