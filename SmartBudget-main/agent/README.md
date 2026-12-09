# SmartBudget AI Agent (Python + LangGraph)

A small, safe agent on top of the existing SmartBudget app. It does three things automatically and hands everything else to a human:

| Intent | Example | What happens |
|---|---|---|
| **log_transaction** | `Lunch 120`, `غدا ١٢٠` | parsed by rules → saved once (idempotent) → budget guard runs |
| **ask_money** | `صرفت كام على المواصلات؟`, `Can I afford 500?` | read-only tools → answer built from tool numbers |
| **budget_guard** | after every saved transaction, or `GET /agent/guard` | warns if spending outpaces the budget and proposes fixes |
| anything else | complaints, advice, "delete…", unclear | **escalated to a human** with a ticket id |

Design for a weak laptop: deterministic code does the maths, permission checks and escalation; the model only classifies (when rules are unsure), picks a read tool and phrases the answer. No Docker needed.

```
browser ──► Node backend /api/v1/agent/*  ──► Python agent :8001 ──► Node backend REST (tools)
            (normal sign-in; mints a         (LangGraph)             with the least-privilege
             short-lived "agent" token)                              agent token (read + add only)
```

## 0. Real backend routes (checked against `backend/src`)

Existing: `POST /api/v1/auth/login`, `POST /auth/register`, `GET/POST /expenses`, `GET/POST /incomes`, `GET/PUT /budget`, `GET /analytics/summary`, `POST /ai/parse`, `GET /ai/status`, `GET /ai/insights`.
Added for the agent: `POST /agent/chat` (alias `/agent/ask`), `POST /agent/approve`, `GET /agent/guard`, `POST /agent/token`, `GET /agent/me`.
`GET /ai/usage` does **not** exist in this backend (the nearest is `GET /ai/status`), so nothing here depends on it.

## 1. Prerequisites

* Python 3.10+ · Node 20.12+ · MongoDB (a local install) **or** `npm run dev:memory` (throw-away in-memory DB with demo data)
* [Ollama](https://ollama.com/download) (optional: use `MOCK_LLM=true` to demo without it)

```bash
ollama pull qwen3:1.7b     # fast tier  (classification, tool choice)
ollama pull qwen3:4b       # main tier  (wording of the final answer)
```

## 2. Setup

**Linux / macOS**
```bash
cd agent
make setup                  # venv + pip install + copies .env.example to .env
```
**Windows (PowerShell)**
```powershell
cd agent
.\run.ps1 setup
```
(or by hand: `python -m venv .venv`, activate, `pip install -r requirements.txt`, copy `.env.example` to `.env`).

Edit `agent/.env` only if you need to. The 4 LLM lines are all you change to use another OpenAI-compatible gateway (e.g. OmniRoute):
`LLM_BASE_URL`, `LLM_API_KEY`, `AI_MODEL_FAST`, `AI_MODEL_MAIN`.

## 3. Start everything (4 terminals)

```text
1) MongoDB      start your local MongoDB service      (skip if you use dev:memory)
2) Backend      cd backend && cp .env.example .env    # set JWT_SECRET (32+ random chars), once
                npm install && npm run dev            # or: npm run dev:memory  (demo@smartbudget.dev / demo1234)
3) Agent        cd agent && uvicorn app.main:app --port 8001          # real Ollama
                #   no Ollama?  MOCK_LLM=true uvicorn app.main:app --port 8001
                #   Windows:    .\run.ps1 run      (or  .\run.ps1 run-mock)
4) Frontend     cd frontend && npm install && npm run dev            # http://localhost:3000 → "Agent" in the sidebar
```
Health check: `curl http://127.0.0.1:8001/health` (shows backend/LLM reachability, tier share, alert thresholds).

If something is down the error says what to start, e.g. *"SmartBudget backend is not reachable… `cd backend && npm run dev`"* or *"Cannot reach the LLM… Start Ollama with `ollama serve`, then `ollama pull qwen3:1.7b`"*.

## 4. Five copy-paste demo commands

Get a token first (register once, or sign in with the `dev:memory` demo user), set the currency/budget, then talk to the agent **through the backend** (the same path the web page uses). The backend limits AI calls to 10/minute per user.

**Linux / macOS (bash)**
```bash
B=http://127.0.0.1:5000/api/v1
TOKEN=$(curl -s -X POST $B/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"demo@smartbudget.dev","password":"demo1234"}' | python3 -c "import sys,json;print(json.load(sys.stdin)['accessToken'])")
curl -s -X PATCH $B/users/me -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"preferences":{"currency":"EGP","timezone":"Africa/Cairo"}}' >/dev/null
chat(){ curl -s -X POST $B/agent/chat -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d "{\"message\":\"$1\"}"; echo; }

chat "Lunch 120"                          # 1. log a transaction (then budget guard)
chat "صرفت كام على المواصلات؟"             # 2. ask, Egyptian Arabic
chat "Can I afford 500?"                  # 3. affordability, computed by code
chat "Lunch 6000"                         # 4. above 5000 → escalated, waits for approval (use /agent/approve)
chat "delete all my expenses"             # 5. escalated to a human, nothing deleted
```

**Windows (PowerShell)**
```powershell
$B = "http://127.0.0.1:5000/api/v1"
$login = Invoke-RestMethod -Method Post -Uri "$B/auth/login" -ContentType "application/json" `
  -Body '{"email":"demo@smartbudget.dev","password":"demo1234"}'
$H = @{ Authorization = "Bearer $($login.accessToken)" }
Invoke-RestMethod -Method Patch -Uri "$B/users/me" -Headers $H -ContentType "application/json" `
  -Body '{"preferences":{"currency":"EGP","timezone":"Africa/Cairo"}}' | Out-Null
function Chat($m) {  # UTF-8 bytes so Arabic survives PowerShell 5
  $body = [Text.Encoding]::UTF8.GetBytes((@{ message = $m } | ConvertTo-Json))
  Invoke-RestMethod -Method Post -Uri "$B/agent/chat" -Headers $H -ContentType "application/json; charset=utf-8" -Body $body
}
Chat "Lunch 120"
Chat "Can I afford 500?"
Chat "Lunch 6000"                         # note thread_id, then:
Invoke-RestMethod -Method Post -Uri "$B/agent/approve" -Headers $H -ContentType "application/json" `
  -Body '{"thread_id":"PASTE-THREAD-ID","approve":true}'
Chat "delete all my expenses"
```

A real session with all outputs is in [`docs/lab_notebook.md`](docs/lab_notebook.md).

## 5. Tests

```bash
make test        # Linux/macOS   (Windows: .\run.ps1 test)   - unit + end-to-end in MOCK mode, no services needed
make test-all    # + live tests against the running backend; Ollama test runs only if Ollama is reachable, else it is skipped
```
Backend (isolation + least-privilege, real MongoDB): `cd backend && npm test`. Frontend: `cd frontend && npm test`.

Other commands: `make audit` (6-point API audit → `docs/audit_table.md`), `make lab` (regenerates the lab notebook).

## 6. Weak-machine notes (i7-6600U, 8 GB, no GPU)

* The first request after starting Ollama loads the model (several seconds); `LLM_TIMEOUT_S=120` covers that. Real latency on your machine was **not measured here**.
* Rules answer most messages with no model call; the small model runs only when rules are unsure; the 4B model only phrases `ask_money` answers. If that is too slow set `AI_MODEL_MAIN=qwen3:1.7b`.
* `LLM_NUM_CTX=2048` is sent as `options.num_ctx`. Ollama's OpenAI-compatible endpoint may ignore it; to be sure, bake it in:
  ```
  # Modelfile
  FROM qwen3:1.7b
  PARAMETER num_ctx 2048
  ```
  `ollama create qwen3-fast -f Modelfile`, then `AI_MODEL_FAST=qwen3-fast` (the `/no_think` handling still applies to names starting with `qwen3`).

## 7. Layout

```
app/graph.py         LangGraph StateGraph (checkpointed, interrupt() for approvals)
app/nlp.py           tier-1 rules: classifier, parser, planner, deterministic answers
app/llm.py           OpenAI-compatible client + MockLLM
app/tools/           one file per tool (Pydantic args, typed result, @tool wrapper) + base.py (retries, breaker)
app/security.py      sanitising, prompt isolation, tool-level auth
app/escalation.py    fixed escalation rules      app/audit.py   SQLite audit_log
app/observability.py JSONL trace, LangSmith, alerts     app/config.py   .env settings
scripts/api_audit.py 6-point API audit               scripts/lab_notebook.py   regenerates the lab notebook
docs/                architecture, security report, compliance, audit table, lab notebook, LangSmith
```

`tools/` is the only place that knows SmartBudget's REST API. An ERP adapter would be one more module with the same `NAME / Args / Result / execute` shape; none is implemented.
