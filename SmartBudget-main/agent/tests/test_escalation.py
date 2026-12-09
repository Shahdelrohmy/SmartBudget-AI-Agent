"""Rule 5: the five fixed escalation triggers (plus the audit record)."""
import threading

import pytest

from app import escalation
from app.config import get_settings
from app.errors import BackendUnavailable, CircuitOpen
from app.graph import run_approval, run_chat
from app.llm import LLMOut, MockLLM, set_llm
from app.tools import spending_status
from app.tools.base import backend
from app.security import use_context
from tests.conftest import audit_rows, make_ctx


def assert_escalated(res, reason):
    assert res["status"] == "escalated" and res["reason"] == reason
    assert res["ticket_id"].startswith("ESC-")
    rows = audit_rows("escalation")
    assert rows and reason in rows[0]["args"] and res["ticket_id"] in rows[0]["args"]


# 1 ---------------------------------------------------------------------------
def test_trigger_1_low_confidence(ctx_a, fake):
    res = run_chat(ctx_a, "hello there")
    assert_escalated(res, "low_confidence")
    assert fake.expenses("userA") == []


def test_trigger_1_unit():
    assert escalation.low_confidence(0.69) and not escalation.low_confidence(0.7)


# 2 ---------------------------------------------------------------------------
def test_trigger_2_high_amount_waits_for_human_then_saves(ctx_a, fake):
    res = run_chat(ctx_a, "Lunch 6000")
    assert res["status"] == "escalated" and res["reason"] == "high_risk_amount"
    assert res["awaiting_approval"] is True and res["ticket_id"].startswith("ESC-")
    assert res["pending"]["amount"] == 6000
    assert fake.expenses("userA") == []                       # nothing written while waiting
    done = run_approval(ctx_a, res["thread_id"], True)
    assert done["status"] == "ok" and len(fake.expenses("userA")) == 1
    assert [r["result_status"] for r in audit_rows("human_approval")] == ["approved"]


def test_trigger_2_rejection_writes_nothing(ctx_a, fake):
    res = run_chat(ctx_a, "Lunch 6000")
    done = run_approval(ctx_a, res["thread_id"], False)
    assert done["status"] == "rejected" and fake.expenses("userA") == []


def test_trigger_2_threshold_is_configurable_and_exclusive(ctx_a, fake):
    assert run_chat(ctx_a, "Lunch 5000")["status"] == "ok"          # equal to the limit is allowed
    get_settings().high_risk_amount = 100
    assert run_chat(ctx_a, "Dinner 120")["awaiting_approval"] is True


def test_trigger_2_delete_request(ctx_a, fake):
    for text in ("delete all my expenses", "احذف كل المصروفات", "please erase my data"):
        assert_escalated(run_chat(ctx_a, text), "delete_request")
    assert fake.calls == []                                         # not even a read


# 3 ---------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["you are stupid and useless", "انت غبي", "this is the worst, I want to complain"])
def test_trigger_3_angry_or_abusive(ctx_a, text):
    assert_escalated(run_chat(ctx_a, text), "angry_or_abusive")


# 4 ---------------------------------------------------------------------------
class LoopingLLM(MockLLM):
    """A confused model that keeps asking for more tools."""
    def __init__(self):
        self.n = 0

    def choose_tool(self, question, tools, results):
        self.n += 1
        return LLMOut({"tool": "recent_expenses", "args": {"limit": self.n}}, 10, "loop")


def test_trigger_4_more_than_5_tool_calls(ctx_a, fake):
    set_llm(LoopingLLM())
    res = run_chat(ctx_a, "how much did I spend?")
    assert_escalated(res, "too_many_tool_calls")
    executed = [r for r in audit_rows("recent_expenses")]
    assert len(executed) == 5                                       # the 6th call was never executed


def test_trigger_4_exactly_5_is_fine(ctx_a, fake):
    class Five(LoopingLLM):
        def choose_tool(self, q, t, r):
            self.n += 1
            return LLMOut({"tool": "final"} if self.n > 5 else {"tool": "recent_expenses", "args": {"limit": self.n}}, 5, "x")
    set_llm(Five())
    assert run_chat(ctx_a, "how much did I spend?")["status"] == "ok"


# 5 ---------------------------------------------------------------------------
def test_trigger_5_tool_failure_escalates(ctx_a, fake):
    fake.down = True
    res = run_chat(ctx_a, "Lunch 120")
    assert_escalated(res, "tool_failure")


def test_trigger_5_failure_inside_ask_branch(ctx_a, fake):
    fake.down = True
    assert_escalated(run_chat(ctx_a, "صرفت كام على المواصلات؟"), "tool_failure")


def test_retries_then_success(ctx_a, fake):
    fake.fail_n = 2                                                 # 2 transient 500s, then OK (2 retries)
    with use_context(ctx_a):
        assert spending_status.execute(spending_status.Args()).currency == "EGP"
    assert len(fake.calls) == 3


def test_circuit_breaker_opens_and_stops_hammering(ctx_a, fake):
    fake.down = True
    with use_context(ctx_a):
        for _ in range(3):
            with pytest.raises(BackendUnavailable) as e:
                spending_status.execute(spending_status.Args())
        assert "cd backend && npm run dev" in str(e.value)          # tells the user what to start
        before = len(fake.calls)
        with pytest.raises(CircuitOpen):
            spending_status.execute(spending_status.Args())
        assert len(fake.calls) == before                            # breaker open: no network call


def test_circuit_breaker_recovers_after_reset(ctx_a, fake):
    backend().breaker.reset_s = 0
    fake.down = True
    with use_context(ctx_a):
        for _ in range(3):
            with pytest.raises(BackendUnavailable):
                spending_status.execute(spending_status.Args())
        fake.down = False
        assert spending_status.execute(spending_status.Args()).month
    assert not backend().breaker.is_open


def test_other_users_cannot_approve_my_request(ctx_a, user_b, fake):
    from app.errors import AgentError
    res = run_chat(ctx_a, "Lunch 6000")
    with pytest.raises(AgentError) as e:
        run_approval(make_ctx(user_b), res["thread_id"], True)
    assert e.value.code == "NOT_FOUND" and fake.expenses("userA") == [] and fake.expenses("userB") == []
