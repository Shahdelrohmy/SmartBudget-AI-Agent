"""Run against the REAL SmartBudget backend + MongoDB (skipped if the backend is not running).

    cd backend && npm run dev:memory        # or: real MongoDB + npm run dev
    cd agent && python -m pytest -m integration -v
"""
import os
import uuid

import httpx
import pytest

from app.errors import AuthError
from app.graph import run_chat
from app.security import authenticate, use_context
from app.tools import recent_expenses, spending_status
from app.tools.base import set_backend

BACKEND = os.environ.get("BACKEND_URL", "http://127.0.0.1:5000")
API = BACKEND + "/api/v1"


def _up():
    try:
        return httpx.get(BACKEND + "/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not _up(), reason=f"SmartBudget backend not reachable at {BACKEND} (start it first)")]


class Account:
    def __init__(self):
        self.http = httpx.Client(base_url=API, timeout=10)
        r = self.http.post("/auth/register", json={"name": "T", "email": f"t-{uuid.uuid4().hex[:10]}@example.com",
                                                   "password": "password123"})
        r.raise_for_status()
        self.user_id = r.json()["user"]["id"]
        self.full = r.json()["accessToken"]
        self.http.patch("/users/me", headers=self.h(self.full), json={"preferences": {"currency": "EGP", "timezone": "Africa/Cairo"}})
        self.agent = self.http.post("/agent/token", headers=self.h(self.full)).json()["token"]

    @staticmethod
    def h(token):
        return {"Authorization": f"Bearer {token}"}

    def set_budget(self, amounts):
        self.http.put("/budget", headers=self.h(self.full), json={"interval": "monthly", "amounts": amounts}).raise_for_status()

    def expenses(self, token=None):
        r = self.http.get("/expenses", headers=self.h(token or self.full))
        return r


@pytest.fixture
def two_accounts():
    set_backend(None)  # real client
    return Account(), Account()


def test_isolation_user_a_cannot_touch_user_b(two_accounts):
    a, b = two_accounts
    ctx_a = authenticate(a.agent)
    assert ctx_a.user_id == a.user_id
    assert run_chat(ctx_a, "Lunch 111")["status"] == "ok"
    a_rows = a.expenses().json()
    assert len(a_rows) == 1 and a_rows[0]["amount"] == 111
    secret_id = a_rows[0]["id"]

    # B, with every kind of token, sees nothing of A's...
    assert b.expenses().json() == [] and b.expenses(b.agent).json() == []
    # ...and cannot change or delete it (404: indistinguishable from "not found")
    assert b.http.delete(f"/expenses/{secret_id}", headers=b.h(b.full)).status_code == 404
    assert b.http.patch(f"/expenses/{secret_id}", headers=b.h(b.full), json={"amount": 1}).status_code == 404
    # B's agent tools return B's (empty) data
    with use_context(authenticate(b.agent)):
        assert recent_expenses.execute(recent_expenses.Args()).items == []
        assert spending_status.execute(spending_status.Args()).expense == 0
    assert a.expenses().json()[0]["amount"] == 111


def test_least_privilege_delete_with_agent_token_is_403(two_accounts):
    a, _ = two_accounts
    run_chat(authenticate(a.agent), "Lunch 222")
    rid = a.expenses().json()[0]["id"]
    r = a.http.delete(f"/expenses/{rid}", headers=a.h(a.agent))
    assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"
    assert a.http.patch(f"/expenses/{rid}", headers=a.h(a.agent), json={"amount": 1}).status_code == 403
    assert a.http.get("/users/me", headers=a.h(a.agent)).status_code == 403
    assert a.http.delete("/budget", headers=a.h(a.agent)).status_code == 403
    assert len(a.expenses().json()) == 1                    # still there
    assert a.http.delete(f"/expenses/{rid}", headers=a.h(a.full)).status_code == 204   # the full token can


def test_agent_refuses_the_users_full_token(two_accounts):
    a, _ = two_accounts
    with pytest.raises(AuthError):
        authenticate(a.full)


def test_full_flow_against_real_backend(two_accounts):
    a, _ = two_accounts
    a.set_budget({"Dining": 1500, "Transportation": 800})
    ctx = authenticate(a.agent)
    saved = run_chat(ctx, "Lunch 120")
    assert saved["status"] == "ok" and "Saved expense" in saved["reply"]
    assert run_chat(ctx, "Lunch 120")["reply"].startswith("This looks like a duplicate")
    assert len(a.expenses().json()) == 1                    # idempotent against the real database
    answer = run_chat(ctx, "How much did I spend on dining?")
    assert "120" in answer["reply"] and answer["status"] == "ok"
    pending = run_chat(ctx, "Dining 6000")
    assert pending["awaiting_approval"] and len(a.expenses().json()) == 1
    assert run_chat(ctx, "delete everything")["reason"] == "delete_request"
    assert len(a.expenses().json()) == 1
