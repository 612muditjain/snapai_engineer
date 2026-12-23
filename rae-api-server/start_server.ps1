$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".venv")) {
    Write-Host "Creating Python virtual environment..."
    python -m venv .venv
}

& ".\.venv\Scripts\python.exe" -m pip install -r requirements.txt playwright --quiet
Write-Host "Starting SnapAPI Server on http://127.0.0.1:8787 ..."
& ".\.venv\Scripts\python.exe" -m uvicorn app:app --host 127.0.0.1 --port 8787
