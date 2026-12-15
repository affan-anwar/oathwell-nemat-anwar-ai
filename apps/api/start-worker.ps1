# Starts the background worker (PowerShell): scheduled publishing and the autonomous agents.
# It must use the same apps\api\.env as the API, so the same APP_SECRET_KEY is used.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .env)) { throw "Run start-api.ps1 first. It creates .env." }
Get-Content .env | ForEach-Object {
  if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') { Set-Item -Path "env:$($Matches[1])" -Value $Matches[2] }
}
python -m app.workers.scheduler
