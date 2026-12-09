"""End to end in MOCK_LLM mode (no Ollama), plus weak-model hardening and observability."""
import json
import logging

import pytest
from fastapi.testclient import TestClient

from app import observability
from app.config import get_settings
from app.errors import LLMUnavailable
from app.graph import run_chat
from app.llm import LLMOut, MockLLM, OpenAICompatLLM, extract_json, set_llm, strip_think
from app.main import app
from tests.conftest import audit_rows, make_ctx


def test_log_transaction_end_to_end(ctx_a, fake):
    res = run_chat(ctx_a, "غدا ١٢٠")
    assert res["status"] == "ok" and res["intent"] == "log_transaction" and res["tier"] == "rules"
    assert fake.expenses("userA")[0]["amount"] == 120 and fake.expenses("userA")[0]["category"] == "Dining"
    assert "الأكل" in res["reply"]
    assert [t["tool"] for t in res["tool_calls"]][0] == "add_transaction"


def test_income_goes_to_the_income_endpoint(ctx_a, fake):
    run_chat(ctx_a, "قبضت مرتب 3000")
    assert fake.users["userA"]["incomes"][0]["category"] == "Salary" and fake.expenses("userA") == []


def test_budget_guard_warns_when_spending_outpaces_budget(user_a, fake):
    fake.users["userA"]["budget"] = {"Dining": 100}
    res = run_chat(make_ctx(user_a), "Dining 4000")
    assert res["status"] == "ok" and "Heads up" in res["reply"] and "over by" in res["reply"]


def test_budget_guard_says_on_track_when_it_is(ctx_a, fake):
    assert "On track" in run_chat(ctx_a, "Lunch 5")["reply"]


def test_ask_money_uses_tool_numbers(ctx_a, fake):
    fake.expenses("userA").append({"id": "x", "category": "Transportation", "amount": 300,
                                   "date": __import__("datetime").date.today().isoformat(), "description": "uber"})
    res = run_chat(ctx_a, "صرفت كام على المواصلات؟")
    assert res["status"] == "ok" and "300" in res["reply"] and res["tier"] == "main"
    assert [t["tool"] for t in res["tool_calls"]] == ["get_spending_status"]


def test_affordability_is_computed_by_code(ctx_a, fake):
    assert "Yes" in run_chat(ctx_a, "Can I afford 500?")["reply"]
    no = run_chat(ctx_a, "Can I afford 99999?")["reply"]
    assert "Not within budget" in no and "over by 94,699" in no     # 5300 budget - 0 spent


def test_user_b_never_sees_user_a_data(ctx_a, user_b, fake):
    run_chat(ctx_a, "Lunch 120")
    res = run_chat(make_ctx(user_b), "How much did I spend on dining?")
    assert "spent 0 EGP on Dining" in res["reply"]


# --- weak-model hardening --------------------------------------------------------
def test_garbage_tool_choice_falls_back_to_the_deterministic_plan(ctx_a, fake):
    class Garbage(MockLLM):
        def choose_tool(self, q, t, r):
            return LLMOut({"tol": "???"}, 5, "g")
    set_llm(Garbage())
    res = run_chat(ctx_a, "Can I afford 500?")
    assert res["status"] == "ok" and [t["tool"] for t in res["tool_calls"]] == ["get_spending_status", "daily_limit"]


def test_llm_down_during_ask_still_answers_from_tools(ctx_a, fake):
    class Down(MockLLM):
        def choose_tool(self, *a):
            raise LLMUnavailable("down")

        def phrase(self, *a):
            raise LLMUnavailable("down")
    set_llm(Down())
    res = run_chat(ctx_a, "How much did I spend on dining?")
    assert res["status"] == "ok" and "spent 0 EGP on Dining" in res["reply"]


def test_llm_down_during_classification_escalates(ctx_a, fake):
    class Down(MockLLM):
        def classify(self, *a):
            raise LLMUnavailable("down")
    set_llm(Down())
    assert run_chat(ctx_a, "hello there")["reason"] == "llm_unavailable"


def test_numbers_without_a_tool_result_are_rejected(ctx_a, fake):
    class Liar(MockLLM):
        def phrase(self, *a):
            return LLMOut("You spent 99999 EGP, wow.", 50, "liar")
    set_llm(Liar())
    res = run_chat(ctx_a, "How much did I spend on dining?")
    assert "99999" not in res["reply"] and "spent 0 EGP on Dining" in res["reply"]   # deterministic fallback


def test_grounded_model_wording_is_accepted(ctx_a, fake):
    class Nice(MockLLM):
        def phrase(self, q, facts, draft, ar):
            return LLMOut("Easy: you spent 0 EGP on Dining this month.", 30, "nice")
    set_llm(Nice())
    assert run_chat(ctx_a, "How much did I spend on dining?")["reply"].startswith("Easy")


def test_think_blocks_and_json_extraction():
    assert strip_think("<think>a</think>hi") == "hi" and strip_think("<think>unfinished") == ""
    assert extract_json('noise {"a": {"b": 1}} tail') == {"a": {"b": 1}} and extract_json("no json") is None


# --- observability / tiers ---------------------------------------------------------
def test_trace_jsonl_has_the_six_fields(ctx_a, fake):
    run_chat(ctx_a, "How much did I spend on dining?")
    last = json.loads(get_settings().trace_file.read_text().strip().splitlines()[-1])
    assert {"time", "model", "tokens", "latency_ms", "tool_calls", "result"} <= set(last)
    assert last["model"] == ["mock-llm"] and last["tool_calls"] == ["get_spending_status"]


def test_tier_share_is_logged(ctx_a, fake):
    run_chat(ctx_a, "Lunch 120")                      # rules only
    run_chat(ctx_a, "Lunch 121")                      # rules only
    run_chat(ctx_a, "How much did I spend?")          # main phrases
    run_chat(ctx_a, "hello there")                    # small model tried, then escalated
    share = observability.tier_share()
    assert share["total"] == 4
    assert (share["rules"]["requests"], share["fast"]["requests"], share["main"]["requests"]) == (2, 1, 1)
    assert share["rules"]["share"] == 0.5


def test_alerts_tokens_and_iterations(ctx_a, fake, caplog):
    caplog.set_level(logging.WARNING, logger="smartbudget.agent")
    class Hungry(MockLLM):
        def phrase(self, q, f, d, a):
            return LLMOut(d, 2500, "big")
    set_llm(Hungry())
    res = run_chat(ctx_a, "How much did I spend?")
    assert any("tokens_per_request" in a for a in res["alerts"]) and "ALERT" in caplog.text
    t = observability.RequestTrace("r1", "u")
    assert any("iterations 8" in a for a in observability.finish(t, intent="x", status="ok", iterations=8, result="ok"))


def test_daily_cost_alert(ctx_a, fake):
    s = get_settings()
    old = (s.cost_per_1k_tokens_usd, s.daily_cost_limit_usd)
    s.cost_per_1k_tokens_usd, s.daily_cost_limit_usd = 1.0, 0.05
    try:
        res = run_chat(ctx_a, "How much did I spend?")            # ~80 tokens -> $0.08
        assert any("daily_cost" in a for a in res["alerts"])
        assert observability.health_alerts()["active_daily_alerts"]
    finally:
        s.cost_per_1k_tokens_usd, s.daily_cost_limit_usd = old


# --- HTTP API -----------------------------------------------------------------------
@pytest.fixture
def client(fake):
    return TestClient(app)


def test_api_chat_requires_the_agent_token(client, user_a):
    body = {"message": "Lunch 120"}
    assert client.post("/agent/chat", json=body).status_code == 401
    assert client.post("/agent/chat", json=body, headers={"Authorization": "Bearer nope"}).status_code == 401
    r = client.post("/agent/chat", json=body, headers={"Authorization": f"Bearer {user_a['full']}"})
    assert r.status_code == 401 and "least-privilege" in r.json()["error"]["message"]
    ok = client.post("/agent/chat", json=body, headers={"Authorization": f"Bearer {user_a['agent']}"})
    assert ok.status_code == 200 and ok.json()["status"] == "ok"


def test_api_validates_body(client, user_a):
    h = {"Authorization": f"Bearer {user_a['agent']}"}
    assert client.post("/agent/chat", json={"message": ""}, headers=h).status_code == 422
    assert client.post("/agent/chat", json={"message": "x" * 2001}, headers=h).status_code == 422


def test_api_approve_flow_and_guard(client, user_a, fake):
    h = {"Authorization": f"Bearer {user_a['agent']}"}
    pending = client.post("/agent/chat", json={"message": "Lunch 6000"}, headers=h).json()
    assert pending["awaiting_approval"]
    done = client.post("/agent/approve", json={"thread_id": pending["thread_id"], "approve": True}, headers=h)
    assert done.status_code == 200 and done.json()["status"] == "ok"
    assert client.post("/agent/approve", json={"thread_id": pending["thread_id"], "approve": True}, headers=h).status_code == 404
    g = client.get("/agent/guard", headers=h).json()
    assert g["has_budget"] and g["over_pace"] and g["suggestions"]


def test_api_says_what_to_start_when_backend_is_down(client, user_a, fake):
    fake.down = True
    r = client.post("/agent/chat", json={"message": "Lunch 1"}, headers={"Authorization": f"Bearer {user_a['agent']}"})
    assert r.status_code == 503 and "npm run dev" in r.json()["error"]["message"]


def test_health_exposes_alert_thresholds_and_tiers(client, ctx_a):
    run_chat(ctx_a, "Lunch 120")
    h = client.get("/health").json()
    assert h["alerts"]["thresholds"] == {"daily_cost_limit_usd": get_settings().daily_cost_limit_usd,
                                         "tokens_per_request": 2000, "iterations": 7}
    assert h["tiers"]["total"] >= 1 and h["llm"]["mode"] == "mock" and "langsmith" in h
