# Run from repo root:  .\scripts\generate-secrets.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$venvPy = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    Write-Host "Creating .venv and installing dependencies..."
    Push-Location $root
    python -m venv .venv
    & .\.venv\Scripts\pip install -q -r requirements.txt
    Pop-Location
}
$fernet = & $venvPy -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
$session = & $venvPy -c "import secrets; print(secrets.token_urlsafe(32))"
Write-Host ""
Write-Host "Copy these lines into your .env file (replace old values):"
Write-Host ""
Write-Host "SESSION_SECRET=$session"
Write-Host "TOKEN_FERNET_KEY=$fernet"
Write-Host ""
Write-Host "APP_PASSWORD is NOT generated here — pick your own login password and add:"
Write-Host "APP_PASSWORD=YourChosenPassword"
Write-Host ""