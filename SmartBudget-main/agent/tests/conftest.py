"""Test fixtures. Everything runs with MOCK_LLM and a fake backend unless a test says otherwise."""
from __future__ import annotations

import calendar
import os
import tempfile
from datetime import date

import httpx
import pytest

# Must be set before app.config is imported anywhere. Real env vars beat .env.
_TMP = tempfile.mkdtemp(prefix="sb-agent-test-")
os.environ.update({
    "DATA_DIR": _TMP, "MOCK_LLM": "true", "HIGH_RISK_AMOUNT": "5000", "CONFIDENCE_THRESHOLD": "0.7",
    "MAX_TOOL_CALLS": "5", "MAX_INPUT_CHARS": "500", "LANGCHAIN_TRACING_V2": "false",
    "LANGCHAIN_API_KEY": "", "IDEMPOTENCY_WINDOW_S": "600", "TOOL_BACKOFF_S": "0",
    "LLM_BASE_URL": "http://localhost:11434/v1", "ALERT_TOKENS_PER_REQUEST": "2000",
})

from langgraph.checkpoint.memory import MemorySaver  # noqa: E402

from app import audit  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.graph import build_graph, set_graph  # noqa: E402
from app.llm import set_llm  # noqa: E402
from app.security import AuthContext  # noqa: E402
from app.tools.base import BackendClient, set_backend  # noqa: E402

AGENT_ALLOWED = {("GET", "/agent/me"), ("GET", "/expenses"), ("GET", "/incomes"), ("GET", "/budget"),
                 ("GET", "/analytics/summary"), ("POST", "/expenses"), ("POST", "/incomes")}


class FakeBackend:
    """In-memory SmartBudget API: per-user data, scope allow-list, failure injection."""

    def __init__(self):
        self.users: dict[str, dict] = {}
        self.tokens: dict[str, tuple[str, str]] = {}
        self.calls: list[tuple[str, str]] = []
        self.served_uids: list[str] = []
        self.down = False
        self.fail_n = 0
        self.transport = httpx.MockTransport(self._handle)

    def add_user(self, uid: str, budget: dict | None = None, currency="EGP"):
        self.users[uid] = {"expenses": [], "incomes": [], "budget": budget, "currency": currency}
        agent, full = f"agent-token-{uid}", f"full-token-{uid}"
        self.tokens[agent] = (uid, "agent")
        self.tokens[full] = (uid, "full")
        return agent, full

    def expenses(self, uid):
        return self.users[uid]["expenses"]

    # -- helpers ---------------------------------------------------------------
    def _progress(self, u):
        if not u["budget"]:
            return None
        today = date.today()
        days = calendar.monthrange(today.year, today.month)[1]
        prefix = today.strftime("%Y-%m")
        by: dict[str, float] = {}
        for e in u["expenses"]:
            if e["date"].startswith(prefix):
                by[e["category"]] = by.get(e["category"], 0) + e["amount"]
        actual, target = sum(by.values()), sum(u["budget"].values())
        elapsed = today.day / days
        names = set(u["budget"]) | set(by)
        return {"interval": "monthly", "range": {"start": f"{prefix}-01", "end": f"{prefix}-{days:02d}"},
                "target": target, "actual": actual, "percent": round(actual / target * 100, 2),
                "elapsed": round(elapsed, 4), "scheduled": 0, "projected": round(actual / elapsed, 2),
                "items": sorted([{"name": n, "target": u["budget"].get(n, 0), "actual": by.get(n, 0)} for n in names],
                                key=lambda i: -i["target"])}

    def _handle(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path.removeprefix("/api/v1")
        self.calls.append((req.method, path))
        if self.down:
            raise httpx.ConnectError("backend down")
        if self.fail_n > 0:
            self.fail_n -= 1
            return httpx.Response(500, json={"error": {"message": "boom"}})
        token = (req.headers.get("authorization") or "").split(" ")[-1]
        if token not in self.tokens:
            return httpx.Response(401, json={"error": {"message": "Authentication required"}})
        uid, scope = self.tokens[token]
        self.served_uids.append(uid)
        if scope == "agent" and (req.method, path) not in AGENT_ALLOWED:
            return httpx.Response(403, json={"error": {"message": "This token is not allowed to do that."}})
        u = self.users[uid]
        if (req.method, path) == ("GET", "/agent/me"):
            return httpx.Response(200, json={"userId": uid, "timezone": "UTC", "currency": u["currency"],
                                             "scope": scope, "scopes": ["read", "add_transaction"] if scope == "agent" else ["full"]})
        if (req.method, path) == ("GET", "/expenses"):
            return httpx.Response(200, json=list(reversed(u["expenses"])))
        if (req.method, path) == ("GET", "/incomes"):
            return httpx.Response(200, json=list(reversed(u["incomes"])))
        if (req.method, path) == ("GET", "/budget"):
            p = self._progress(u)
            return httpx.Response(200, json=None if not p else {"interval": "monthly", "amounts": u["budget"], "progress": p})
        if (req.method, path) == ("GET", "/analytics/summary"):
            month = (req.url.params.get("date") or date.today().isoformat())[:7]
            ex = [e for e in u["expenses"] if e["date"].startswith(month)]
            inc = [e for e in u["incomes"] if e["date"].startswith(month)]
            by: dict[str, float] = {}
            for e in ex:
                by[e["category"]] = by.get(e["category"], 0) + e["amount"]
            cur = {"income": sum(i["amount"] for i in inc), "expense": sum(e["amount"] for e in ex),
                   "byCategory": [{"name": k, "amount": v} for k, v in sorted(by.items(), key=lambda kv: -kv[1])]}
            cur["net"] = cur["income"] - cur["expense"]
            return httpx.Response(200, json={"current": cur, "budget": self._progress(u)})
        if req.method == "POST" and path in ("/expenses", "/incomes"):
            import json
            body = json.loads(req.content)
            if not body.get("amount") or body["amount"] <= 0:
                return httpx.Response(400, json={"error": {"message": "Amount must be greater than 0"}})
            kind = "expense" if path == "/expenses" else "income"
            row = {"id": f"{uid}-{len(u[kind + 's']) + 1}", "kind": kind, "amount": body["amount"],
                   "category": body.get("category") or body.get("source"), "date": body["date"],
                   "description": body.get("description", "")}
            u[kind + "s"].append(row)  # the body's "user" field is ignored, like the real API
            return httpx.Response(201, json=row)
        return httpx.Response(404, json={"error": {"message": "not found"}})


@pytest.fixture(autouse=True)
def _clean_state():
    """Fresh DB tables, graph, LLM, settings for every test."""
    s = get_settings()
    saved = {k: getattr(s, k) for k in ("idempotency_window_s", "tool_backoff_s", "high_risk_amount",
                                         "max_tool_calls", "breaker_failures", "breaker_reset_s")}
    s.tool_backoff_s = 0
    con = audit.connect()
    for t in ("audit_log", "request_log", "idempotency"):
        con.execute(f"DELETE FROM {t}")
    con.commit()
    con.close()
    set_graph(build_graph(MemorySaver()))
    set_llm(None)
    yield
    for k, v in saved.items():
        setattr(s, k, v)
    set_backend(None)
    set_llm(None)


@pytest.fixture
def fake():
    fb = FakeBackend()
    set_backend(BackendClient(base_url="http://fake", transport=fb.transport))
    return fb


@pytest.fixture
def user_a(fake):
    agent, full = fake.add_user("userA", budget={"Dining": 1500, "Transportation": 800, "Groceries": 3000})
    return {"id": "userA", "agent": agent, "full": full}


@pytest.fixture
def user_b(fake):
    agent, full = fake.add_user("userB", budget={"Dining": 1000})
    return {"id": "userB", "agent": agent, "full": full}


def make_ctx(user: dict) -> AuthContext:
    return AuthContext(user_id=user["id"], token=user["agent"], scopes=("read", "add_transaction"),
                       timezone="UTC", currency="EGP")


@pytest.fixture
def ctx_a(user_a):
    return make_ctx(user_a)


def audit_rows(tool=None):
    rows = audit.read_audit(limit=1000)
    return [r for r in rows if tool is None or r["tool"] == tool]
