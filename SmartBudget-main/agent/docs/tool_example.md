# Tool wrapper example: `daily_limit`

Every tool is one file in `app/tools/` with the same shape (MCP-style): a name, a description, Pydantic arguments, a typed result, and a LangChain `@tool` wrapper. This one is the shortest read tool (`app/tools/daily_limit.py`):

```python
NAME = "daily_limit"
SCOPE = "read"                      # the tool re-checks this scope itself
DESCRIPTION = ("How much the user can still spend per day until the end of the budget period "
               "(budget remaining divided by days left). No arguments.")

class Args(BaseModel):
    pass

class Result(BaseModel):            # typed result: the graph never sees raw JSON
    has_budget: bool
    currency: str
    remaining: float = 0.0
    days_left: int = 0
    daily_limit: float = 0.0
    period_end: str | None = None

def _run(ctx: AuthContext, args: Args) -> Result:
    b = backend().get("/budget", token=ctx.token, tool=NAME)     # timeout, 2 retries, breaker inside
    if not b or not b["progress"]["target"]:
        return Result(has_budget=False, currency=ctx.currency)
    p = b["progress"]
    days_left = max((date.fromisoformat(p["range"]["end"]) - today_in(ctx)).days + 1, 1)
    remaining = round(p["target"] - p["actual"], 2)
    return Result(has_budget=True, currency=ctx.currency, remaining=remaining, days_left=days_left,
                  daily_limit=round(max(remaining, 0) / days_left, 2), period_end=p["range"]["end"])

def execute(args=None) -> Result:
    return run_tool(NAME, SCOPE, args or Args(), _run)           # auth check + audit row, always

@tool(NAME, args_schema=Args, description=DESCRIPTION)
def daily_limit() -> dict:
    return execute(Args()).model_dump()
```

What `run_tool` (in `app/tools/base.py`) adds around every tool, so no tool can forget it:

1. `require_scope(SCOPE)`: the user id and scopes come from the authenticated token (never from model output); a missing scope raises `PermissionDenied` before any network call.
2. Runs the function; typed errors (`AuthError`, `PermissionDenied`, `BackendUnavailable`, `CircuitOpen`, `BackendRejected`, `ApprovalRequired`) propagate.
3. Writes one `audit_log` row (tool, masked args, status, latency, request id) in a `finally`, success or failure.

`BackendClient` supplies the timeout (10 s), 2 retries with exponential backoff for timeouts/5xx/429, and a circuit breaker (opens after 3 consecutive failed calls, half-opens after 30 s). 4xx answers are not retried and do not trip the breaker.

`add_transaction` follows the same pattern and additionally derives an idempotency key (`sha256(user | kind | amount | category | date | note)`), refuses a repeat inside the window (default 10 min, stored in SQLite with an atomic claim), and refuses amounts above `HIGH_RISK_AMOUNT` unless a human approved that exact key.
