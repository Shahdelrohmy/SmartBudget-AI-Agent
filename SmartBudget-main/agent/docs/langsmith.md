# LangSmith tracing (optional)

LangSmith is **off by default** because it sends traces to a US cloud service (see `compliance.md`). Use it with demo data only.

## Turn it on (3 lines in `agent/.env`)

```
LANGCHAIN_TRACING_V2=true
LANGCHAIN_API_KEY=lsv2_your_key_here
LANGCHAIN_PROJECT=smartbudget-agent
```

Restart the agent. `GET /health` shows `"langsmith": true`, and each request appears as a `smartbudget_agent` run with one child span per graph node (`sanitize_input`, `classify_intent`, `agent_loop`, …).
Create the key at https://smith.langchain.com → Settings → API keys.

## Always-on local trace

Independently of LangSmith, every request appends one line to `agent/data/trace.jsonl` with the 6 fields **time, model, tokens, latency_ms, tool_calls, result** (plus request id, intent and tier). Example line from a real run (mock LLM, so the model name is `mock-llm`):

```json
{"time": "2026-12-09T08:58:39", "model": ["mock-llm"], "tokens": 110, "latency_ms": 20.5, "tool_calls": ["get_spending_status", "daily_limit"], "result": "ok", "request_id": "89e54598-12a0-4121-95e7-5b3498977def", "intent": "ask_money", "tier": "main", "status": "ok"}
```

## Screenshot (to be added by the student)

> **Placeholder.** LangSmith needs a personal API key and network access to smith.langchain.com, which were not available while this project was built, so **no LangSmith run was made and no screenshot exists yet.**
> Take the screenshot from your own session: run 3-4 messages from the demo (a log, a question, an escalation), open the project `smartbudget-agent` in LangSmith, open one run so the node-by-node tree is visible, and save it as `docs/img/langsmith_trace.png`, then replace this block with `![LangSmith trace](img/langsmith_trace.png)`.

## Alert thresholds

Warnings are logged (logger `smartbudget.agent`, level WARNING) and listed in `/health` when: a request uses more than 2000 tokens, a request needs more than 7 iterations, or today's cost passes `DAILY_COST_LIMIT_USD`. With local Ollama the cost is 0 unless you set `COST_PER_1K_TOKENS_USD`.
