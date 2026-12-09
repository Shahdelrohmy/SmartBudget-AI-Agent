# Linux / macOS shortcuts (Windows: use .\run.ps1 <task>)
PY ?= python3
VENV = .venv
BIN = $(VENV)/bin

.PHONY: setup run run-mock test test-all audit lab
setup:
	$(PY) -m venv $(VENV)
	$(BIN)/pip install -r requirements.txt
	@test -f .env || cp .env.example .env
run:        ## real Ollama
	$(BIN)/uvicorn app.main:app --port 8001
run-mock:   ## fake LLM, no Ollama needed
	MOCK_LLM=true $(BIN)/uvicorn app.main:app --port 8001
test:       ## unit + e2e tests (no services needed)
	$(BIN)/python -m pytest -m "not integration and not ollama" -q
test-all:   ## also the live tests (backend must be running) and the Ollama test (skipped if unreachable)
	$(BIN)/python -m pytest -v -rs
audit:      ## 6-point API audit -> docs/audit_table.md (backend must be running)
	$(BIN)/python scripts/api_audit.py
lab:        ## regenerate docs/lab_notebook.md from real calls (backend + agent must be running)
	$(BIN)/python scripts/lab_notebook.py
