# Starts the API (PowerShell). Safe to run again and again.
#  - First run: creates apps\api\.env with a random APP_SECRET_KEY (the file is ignored by Git).
#  - Applies database migrations, then starts the server on http://localhost:8000
#  - It never asks for or stores an AI key. Add your key in the app: Owner Console > AI Providers.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .env)) {
  $secret = python -c "import secrets; print(secrets.token_urlsafe(48))"
  "APP_SECRET_KEY=$secret" | Out-File -Encoding ascii .env
  Write-Host "Created .env with a new APP_SECRET_KEY. Keep this file. Do not share it."
}
Get-Content .env | ForEach-Object {
  if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') { Set-Item -Path "env:$($Matches[1])" -Value $Matches[2] }
}
alembic upgrade head
uvicorn app.main:app --reload
