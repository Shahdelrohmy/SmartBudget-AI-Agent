# Architecture

## The graph

```mermaid
flowchart TD
    S([START]) --> A[sanitize_input]
    A -->|injection or too long| E[escalate]
    A --> B[classify_intent<br/>rules, then small model if unsure]
    B -->|delete / angry / out of scope<br/>confidence below 0.7| E
    B -->|log_transaction| P[parse_note]
    B -->|ask_money| L["agent_loop<br/>LLM picks read tools<br/>max 5 tool calls"]
    P --> R[check_risk]
    R -->|amount above HIGH_RISK_AMOUNT| H{{await_human_approval<br/>interrupt}}
    R --> W[save_transaction<br/>idempotent]
    H -->|approved| W
    H -->|rejected| C
    W -->|tool failure| E
    W --> G[budget_guard]
    G -->|tool failure| E
    G --> C[compose_reply]
    L -->|more than 5 calls / tool failure| E
    L --> C
    C --> Z([END])
    E --> Z
```

Every arrow into `escalate` is a fixed rule in code (`app/escalation.py` and the routing functions in `app/graph.py`). `escalate` writes a ticket (`ESC-xxxxxxxx`) to the audit log and returns `{status: "escalated", reason, ticket_id}`.

State carried through the graph (and checkpointed): `user_id, intent, confidence, tool_call_count, iterations, tokens, escalation_reason`, plus working data (cleaned text, parsed transaction, tool results, reply).

## The three tiers (cost and speed)

| Tier | What | When | Cost |
|---|---|---|---|
| 1. Rules | Regex classifier for Arabic + English, Arabic-Indic digits, category keywords, deterministic planner and answer templates | every request first | zero |
| 2. Small model (`AI_MODEL_FAST`, qwen3:1.7b) | classify when rules are unsure; choose a read tool; guess a category | only when needed | low |
| 3. Main model (`AI_MODEL_MAIN`, qwen3:4b) | phrase the final answer of `ask_money` | last step only, and the result is checked | highest |

Each request records the highest tier it used (`request_log`), and `/health` shows the share per tier.

## Design choices

**Why LangGraph.** The task is a workflow with branches, a human-in-the-loop pause and a hard cap on steps, not a free-form chat. LangGraph gives explicit nodes and conditional edges (the "IF"s), per-request state, **checkpointing** (a pending approval survives a restart; stored in SQLite) and `interrupt()` for the approval step, and it traces to LangSmith for free. The doctor suggested it, and it avoids a hand-written state machine.

**Why tiered models.** The student's machine has no GPU. A 4B model on an i7-6600U is slow, so the expensive model must be the exception. Most messages are decided by rules in microseconds; the small model is only a fallback; the big model only improves wording and can be skipped without losing correctness (the deterministic draft is a complete answer).

**Why deterministic tools and code do the important work.** Small models are unreliable at tool calling and arithmetic. So:
* The model never computes: totals, remaining budget, daily limit and affordability come from tool results and code (`app/nlp.py`, `app/budget_guard.py`).
* The model never decides permissions: the user id comes from the authenticated token, each tool re-checks its own scope, and large amounts need a human approval that the tool itself enforces.
* The model's answer is untrusted: if it contains a number that no tool returned, it is discarded and the deterministic answer is used.
* A bad tool choice (invalid JSON, unknown tool, a write tool) falls back to a rule-based plan. The model can only pick from four read-only tools; writes are called by graph code only.

**Why a separate least-privilege token.** The browser talks to the Node backend with the normal session. The backend mints a 10-minute token with scope `agent` and hands only that to the agent service. That token can read what the tools need and add a transaction; a `DELETE`, a profile read or any other route is `403` (see `security_report.md`).

**Why `tools/` is its own layer.** It is the only code that knows SmartBudget's REST API. Each tool has the same shape (name, description, Pydantic args, typed result), so another system (for example an ERP adapter) could be added as one more module without touching the graph. None is implemented.

## Deployment shape

```
Browser (React)  ──►  Node/Express :5000  ──►  Python FastAPI + LangGraph :8001  ──►  Ollama :11434
                         │   ▲                        │
                         ▼   └────────────────────────┘  (tools call the REST API with the agent token)
                      MongoDB
```
Files written by the agent (`agent/data/`): `agent.sqlite` (audit_log, request_log, idempotency), `checkpoints.sqlite` (LangGraph), `trace.jsonl`.
