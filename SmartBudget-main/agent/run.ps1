# Windows PowerShell shortcuts:  .\run.ps1 setup | run | run-mock | test | test-all | audit | lab
param([Parameter(Position = 0)][string]$Task = "help")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$py = ".\.venv\Scripts\python.exe"

switch ($Task) {
  "setup" {
    python -m venv .venv
    & $py -m pip install -r requirements.txt
    if (-not (Test-Path .env)) { Copy-Item .env.example .env }
  }
  "run"      { & $py -m uvicorn app.main:app --port 8001 }
  "run-mock" { $env:MOCK_LLM = "true"; & $py -m uvicorn app.main:app --port 8001 }
  "test"     { & $py -m pytest -m "not integration and not ollama" -q }
  "test-all" { & $py -m pytest -v -rs }
  "audit"    { & $py scripts\api_audit.py }
  "lab"      { & $py scripts\lab_notebook.py }
  default    { Write-Host "Tasks: setup | run | run-mock | test | test-all | audit | lab" }
}
