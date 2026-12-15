$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$raw = (Get-Clipboard -Raw | Out-String)
$m = [regex]::Match($raw, 'sk-[A-Za-z0-9_\-]{20,}')
if (-not $m.Success) { throw "No OpenAI key (text starting with sk-) found in the clipboard. It has $($raw.Trim().Length) characters; contains 'sk-' anywhere: $($raw.Contains('sk-')). Copy the key again with the Copy button in OpenAI's key box." }
$key = $m.Value
Write-Host "Found a key of $($key.Length) characters. Checking it with OpenAI..."
try {
  Invoke-RestMethod -Uri "https://api.openai.com/v1/models" -Headers @{ Authorization = "Bearer $key" } -Method Get -TimeoutSec 20 | Out-Null
} catch {
  $code = if ($_.Exception.Response) { [int]$_.Exception.Response.StatusCode } else { "no response: " + $_.Exception.Message }
  throw "OpenAI did not accept this key (HTTP $code). Nothing was saved."
}
if (-not (Test-Path .env)) {
  $secret = python -c "import secrets; print(secrets.token_urlsafe(48))"
  "APP_SECRET_KEY=$secret" | Out-File -Encoding ascii .env
}
$lines = @(Get-Content .env | Where-Object { $_ -notmatch '^\s*(OPENAI_API_KEY|LLM_PROVIDER)=' })
$lines += "LLM_PROVIDER=openai"
$lines += "OPENAI_API_KEY=$key"
$lines | Set-Content -Encoding ascii .env
Set-Clipboard -Value " "
Write-Host "OpenAI accepted the key. Saved to apps\api\.env and the clipboard was cleared. Now restart the API and worker."
