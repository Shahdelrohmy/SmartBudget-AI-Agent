"""The LangGraph StateGraph.

sanitize_input -> classify_intent -> route
  log_transaction: parse_note -> check_risk -> [await_human_approval] -> save_transaction
                   -> budget_guard -> compose_reply
  ask_money:       agent_loop (max N tool calls) -> compose_reply
  anything else / any rule that fires: escalate (terminal)

Deterministic code does the math, the permission checks and the escalation
decisions. The LLM classifies (when rules are unsure), picks read tools and
phrases the final answer.
"""
from __future__ import annotations

import sqlite3
import time
import uuid
from datetime import timedelta
from typing import Any, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from . import audit, budget_guard, escalation, nlp, observability
from .config import get_settings
from .errors import AgentError, ApprovalRequired, LLMUnavailable
from .llm import get_llm
from .security import AuthContext, current_context, sanitize, use_context
from .textutil import extract_amounts, is_arabic
from .tools import READ_TOOLS, add_transaction, describe_read_tools
from .tools.base import today_in


class State(TypedDict, total=False):
    # required per-request fields from the spec
    user_id: str
    intent: str
    confidence: float
    tool_call_count: int
    iterations: int
    tokens: int
    escalation_reason: str | None
    # working data
    request_id: str
    text: str
    clean: str
    flags: list[str]
    tier: str
    parsed: dict
    needs_approval: bool
    approved: bool | None
    results: dict
    tool_log: list[dict]
    saved: dict | None
    guard: dict | None
    reply: str
    status: str
    ticket_id: str | None


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _ar(state: State) -> bool:
    return is_arabic(state.get("clean") or state.get("text") or "")


def _llm_used(model: str, tokens: int, tier: str, state: State) -> dict:
    observability.record_llm(model, tokens, tier)
    return {"tokens": state.get("tokens", 0) + tokens}


def _call(state: State, name: str, fn, *args) -> tuple[Any, dict]:
    """Run one tool, log it into state, count it. Raises AgentError upward."""
    t0 = time.perf_counter()
    status = "ok"
    try:
        return fn(*args), {}
    except AgentError as e:
        status = e.code.lower()
        raise
    finally:
        entry = {"tool": name, "status": status, "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
        trace = observability.current_trace()
        if trace:
            trace.tool_calls.append(entry)
        state.setdefault("tool_log", []).append(entry)
        state["tool_call_count"] = state.get("tool_call_count", 0) + 1


def _escalate(reason: str, **extra) -> dict:
    return {"escalation_reason": reason, **extra}


def _after(next_node: str):
    return lambda s: "escalate" if s.get("escalation_reason") else next_node


# --------------------------------------------------------------------------- #
# nodes
# --------------------------------------------------------------------------- #
def sanitize_input(state: State) -> dict:
    s = sanitize(state["text"])
    out: dict = {"clean": s.text, "flags": s.flags}
    if s.injection:
        out["escalation_reason"] = "prompt_injection"
    elif s.too_long:
        out["escalation_reason"] = "input_too_long"
    elif not s.text:
        out["escalation_reason"] = "low_confidence"
    return out


def classify_intent(state: State) -> dict:
    cfg = get_settings()
    c = nlp.classify_by_rules(state["clean"])
    out: dict = {}
    if c.reason:  # a fixed escalation keyword rule already decided
        return {"intent": c.intent, "confidence": c.confidence, "tier": "rules", "escalation_reason": c.reason}

    if escalation.low_confidence(c.confidence):  # tier 2: small model, only when rules are unsure
        try:
            r = get_llm().classify(state["clean"])
            out.update(_llm_used(r.model, r.tokens, "fast", state))
            if r.value["confidence"] > c.confidence:
                c = nlp.Classification(r.value["intent"], r.value["confidence"], "fast")
        except LLMUnavailable:
            if escalation.low_confidence(c.confidence):
                out["escalation_reason"] = "llm_unavailable"
    out.update(intent=c.intent, confidence=c.confidence, tier=c.tier)
    if "escalation_reason" not in out:
        if escalation.low_confidence(c.confidence):
            out["escalation_reason"] = "low_confidence"
        elif c.intent == "other":
            out["escalation_reason"] = "out_of_scope"
    return out


def route_intent(state: State) -> str:
    if state.get("escalation_reason"):
        return "escalate"
    return {"log_transaction": "parse_note", "ask_money": "agent_loop"}.get(state["intent"], "escalate")


def parse_note(state: State) -> dict:
    ctx = current_context()
    p = nlp.parse_transaction(state["clean"])
    if p is None:
        return _escalate("low_confidence")
    out: dict = {}
    category = p.category
    if category is None and p.kind == "expense":
        try:
            r = get_llm().pick_category(state["clean"], nlp.CATEGORY_NAMES)
            out.update(_llm_used(r.model, r.tokens, "fast", state))
            category = r.value
        except LLMUnavailable:
            category = "Other"
    category = category or "Other"
    day = (today_in(ctx) - timedelta(days=p.days_ago)).isoformat()
    key = add_transaction.derive_key(ctx.user_id, p.kind, p.amount, category, day, p.note)
    out["parsed"] = {"kind": p.kind, "amount": p.amount, "category": category, "note": p.note,
                     "date": day, "key": key}
    return out


def check_risk(state: State) -> dict:
    p = state["parsed"]
    if not escalation.high_risk_amount(p["amount"]):
        return {"needs_approval": False}
    esc = escalation.escalate(user_id=state["user_id"], reason="high_risk_amount",
                              request_id=state.get("request_id"), status="pending_approval",
                              detail={"amount": p["amount"], "kind": p["kind"]})
    return {"needs_approval": True, "ticket_id": esc.ticket_id}


def route_risk(state: State) -> str:
    if state.get("escalation_reason"):
        return "escalate"
    return "await_human_approval" if state.get("needs_approval") else "save_transaction"


def await_human_approval(state: State) -> dict:
    # Nothing with side effects may run before interrupt(): this node re-executes on resume.
    p = state["parsed"]
    decision = interrupt({
        "type": "approval", "ticket_id": state.get("ticket_id"),
        "kind": p["kind"], "amount": p["amount"], "category": p["category"], "note": p["note"],
    })
    approved = bool(decision.get("approved"))
    ctx = current_context()
    if approved:
        ctx.approved_keys.add(p["key"])  # graph-only; the tool re-checks this itself
    audit.log_tool_call(user_id=state["user_id"], tool="human_approval", args={"ticket_id": state.get("ticket_id")},
                        result_status="approved" if approved else "rejected", latency_ms=0,
                        request_id=state.get("request_id"))
    return {"approved": approved}


def route_approval(state: State) -> str:
    return "save_transaction" if state.get("approved") else "compose_reply"


def save_transaction(state: State) -> dict:
    p = state["parsed"]
    args = add_transaction.Args(kind=p["kind"], amount=p["amount"], category=p["category"], note=p["note"],
                                date=p["date"], idempotency_key=p["key"])
    try:
        res, _ = _call(state, add_transaction.NAME, add_transaction.execute, args)
    except ApprovalRequired:
        return _escalate("high_risk_amount", tool_log=state["tool_log"], tool_call_count=state["tool_call_count"])
    except AgentError:
        return _escalate("tool_failure", tool_log=state["tool_log"], tool_call_count=state["tool_call_count"])
    return {"saved": res.model_dump(), "tool_log": state["tool_log"], "tool_call_count": state["tool_call_count"]}


def budget_guard_node(state: State) -> dict:
    if state["saved"]["duplicate"]:
        return {"guard": None}
    try:
        g = budget_guard.run(_ar(state))
        # run() uses three tools; count them like any other tool call
        for name in ("get_spending_status", "daily_limit", "categories_with_surplus"):
            entry = {"tool": name, "status": "ok", "latency_ms": None}  # timed inside budget_guard
            state.setdefault("tool_log", []).append(entry)
            if observability.current_trace():
                observability.current_trace().tool_calls.append(entry)
        return {"guard": g.model_dump(), "tool_log": state["tool_log"],
                "tool_call_count": state.get("tool_call_count", 0) + 3}
    except AgentError:
        return _escalate("tool_failure")


def agent_loop(state: State) -> dict:
    cfg = get_settings()
    ctx = current_context()
    llm = get_llm()
    results: dict = {}
    fallback = nlp.plan_tools(state["clean"], today_in(ctx))
    tool_desc = describe_read_tools()
    out: dict = {"tokens": state.get("tokens", 0)}
    iterations = bad = 0
    state.setdefault("tool_log", [])
    state["tool_call_count"] = state.get("tool_call_count", 0)

    while True:
        iterations += 1
        if iterations > 2 * cfg.max_tool_calls + 2:
            return _escalate("too_many_tool_calls", iterations=iterations)
        choice = None
        if bad < 2:
            try:
                r = llm.choose_tool(state["clean"], tool_desc, results)
                out["tokens"] += r.tokens
                observability.record_llm(r.model, r.tokens, "fast")
                choice = r.value
            except LLMUnavailable:
                bad = 2
        name = (choice or {}).get("tool") if isinstance(choice, dict) else None
        args = (choice or {}).get("args") or {} if isinstance(choice, dict) else {}
        if name != "final" and (name not in READ_TOOLS or not isinstance(args, dict)):
            bad += 1  # unusable answer from a weak model: use the deterministic plan instead
            nxt = next((c for c in fallback if c.tool not in results), None)
            name, args = (nxt.tool, nxt.args) if nxt else ("final", {})
        if name == "final":
            if results:
                break
            nxt = next((c for c in fallback if c.tool not in results), None)  # never answer without data
            name, args = (nxt.tool, nxt.args) if nxt else (None, {})
            if name is None:
                return _escalate("low_confidence", iterations=iterations)

        if escalation.too_many_tool_calls(state["tool_call_count"] + 1):
            return _escalate("too_many_tool_calls", iterations=iterations,
                             tool_call_count=state["tool_call_count"] + 1, tool_log=state["tool_log"])
        module = READ_TOOLS[name]
        try:
            parsed_args = module.Args(**args)
        except (ValidationError, TypeError):
            bad += 1
            parsed_args = module.Args()  # safe defaults beat failing on a weak model's typo
        try:
            res, _ = _call(state, name, module.execute, parsed_args)
        except AgentError:
            return _escalate("tool_failure", iterations=iterations, tool_log=state["tool_log"],
                             tool_call_count=state["tool_call_count"])
        results[name] = res.model_dump()
        if all(c.tool in results for c in fallback) and bad >= 2:
            break
    out.update(results=results, iterations=iterations, tool_log=state["tool_log"],
               tool_call_count=state["tool_call_count"])
    return out


def compose_reply(state: State) -> dict:
    ctx = current_context()
    ar = _ar(state)
    out: dict = {"status": "ok"}

    if state.get("approved") is False:
        out.update(status="rejected", reply="تم إلغاء العملية." if ar else "Cancelled. Nothing was saved.")
        return out

    if state.get("saved") is not None:
        sv = state["saved"]
        if sv["duplicate"]:
            out["reply"] = ("العملية دي متسجلة قبل كده من شوية، فمضفتهاش تاني." if ar else
                            "This looks like a duplicate of a transaction you just logged, so I did not add it again.")
            return out
        kind_ar = "مصروف" if sv["kind"] == "expense" else "دخل"
        base = (f"تم تسجيل {kind_ar}: {nlp.label(sv['category'], True)} {nlp.money(sv['amount'], ctx.currency)} بتاريخ {sv['date']}."
                if ar else f"Saved {sv['kind']}: {sv['category']} {nlp.money(sv['amount'], ctx.currency)} on {sv['date']}.")
        g = state.get("guard")
        out["reply"] = f"{base} {g['message']}" if g and g.get("has_budget") else base
        return out

    results = state.get("results") or {}
    draft = nlp.compose_ask(state["clean"], results, ctx.currency)
    reply = draft
    try:
        r = get_llm().phrase(state["clean"], results, draft, ar)  # tier 3: main model, wording only
        allowed = nlp.collect_numbers(results) | nlp.numbers_in(state["clean"])
        if r.value and nlp.answer_is_grounded(r.value, allowed):
            reply = r.value
            out.update(_llm_used(r.model, r.tokens, "main", state))
        else:
            out.update(_llm_used(r.model, r.tokens, "main", state))
            observability.log.warning("phrasing rejected (ungrounded numbers) request=%s", state.get("request_id"))
    except LLMUnavailable:
        pass  # the deterministic draft is a complete answer
    out["reply"] = reply or ("مفيش بيانات كفاية." if ar else "I don't have enough data to answer.")
    return out


def escalate_node(state: State) -> dict:
    reason = state.get("escalation_reason") or "low_confidence"
    esc = escalation.escalate(
        user_id=state.get("user_id"), reason=reason, request_id=state.get("request_id"),
        detail={"intent": state.get("intent"), "confidence": state.get("confidence"),
                "tool_calls": state.get("tool_call_count", 0)},
    )
    ar = _ar(state)
    reply = escalation.reason_text(reason, ar)
    if state.get("saved"):  # the write already happened; only a later step failed
        reply = ("اتسجلت العملية، لكن " + reply) if ar else ("The transaction was saved, but: " + reply)
    return {"status": "escalated", "ticket_id": esc.ticket_id, "reply": reply, "escalation_reason": reason}


# --------------------------------------------------------------------------- #
def build_graph(checkpointer=None):
    g = StateGraph(State)
    for name, fn in [("sanitize_input", sanitize_input), ("classify_intent", classify_intent),
                     ("parse_note", parse_note), ("check_risk", check_risk),
                     ("await_human_approval", await_human_approval), ("save_transaction", save_transaction),
                     ("budget_guard", budget_guard_node), ("agent_loop", agent_loop),
                     ("compose_reply", compose_reply), ("escalate", escalate_node)]:
        g.add_node(name, fn)
    g.add_edge(START, "sanitize_input")
    g.add_conditional_edges("sanitize_input", _after("classify_intent"), ["classify_intent", "escalate"])
    g.add_conditional_edges("classify_intent", route_intent, ["parse_note", "agent_loop", "escalate"])
    g.add_conditional_edges("parse_note", _after("check_risk"), ["check_risk", "escalate"])
    g.add_conditional_edges("check_risk", route_risk, ["await_human_approval", "save_transaction", "escalate"])
    g.add_conditional_edges("await_human_approval", route_approval, ["save_transaction", "compose_reply"])
    g.add_conditional_edges("save_transaction", _after("budget_guard"), ["budget_guard", "escalate"])
    g.add_conditional_edges("budget_guard", _after("compose_reply"), ["compose_reply", "escalate"])
    g.add_conditional_edges("agent_loop", _after("compose_reply"), ["compose_reply", "escalate"])
    g.add_edge("compose_reply", END)
    g.add_edge("escalate", END)
    return g.compile(checkpointer=checkpointer or MemorySaver())


_graph = None


def get_graph():
    global _graph
    if _graph is None:
        from langgraph.checkpoint.sqlite import SqliteSaver
        conn = sqlite3.connect(get_settings().checkpoint_db, check_same_thread=False)
        _graph = build_graph(SqliteSaver(conn))
    return _graph


def set_graph(g) -> None:
    global _graph
    _graph = g


# --------------------------------------------------------------------------- #
# runners used by the API (and the tests)
# --------------------------------------------------------------------------- #
def _response(thread_id: str, st: dict, interrupts, trace: observability.RequestTrace, alerts: list[str]) -> dict:
    pending = None
    if interrupts:
        payload = interrupts[0].value
        pending = {k: payload[k] for k in ("kind", "amount", "category", "note")}
        return {
            "status": "escalated", "reason": "high_risk_amount", "awaiting_approval": True,
            "ticket_id": payload["ticket_id"], "thread_id": thread_id, "request_id": thread_id,
            "pending": pending, "reply": escalation.reason_text("high_risk_amount", is_arabic(st.get("clean", ""))),
            "intent": st.get("intent"), "confidence": st.get("confidence"), "tier": trace.tier,
            "tool_calls": trace.tool_calls, "tokens": trace.tokens, "alerts": alerts,
        }
    resp = {
        "status": st.get("status", "ok"), "reply": st.get("reply", ""), "awaiting_approval": False,
        "thread_id": thread_id, "request_id": thread_id, "intent": st.get("intent"),
        "confidence": st.get("confidence"), "tier": trace.tier, "tool_calls": st.get("tool_log", []),
        "tokens": trace.tokens, "iterations": st.get("iterations", 0), "alerts": alerts,
    }
    if st.get("status") == "escalated":
        resp.update(reason=st.get("escalation_reason"), ticket_id=st.get("ticket_id"))
    return resp


def _finish(trace, st, interrupted, status, result) -> list[str]:
    return observability.finish(trace, intent=st.get("intent") or "unknown", status=status,
                                iterations=st.get("iterations", 0), result=result)


def run_chat(ctx: AuthContext, message: str) -> dict:
    thread_id = str(uuid.uuid4())
    ctx.request_id = thread_id
    trace = observability.RequestTrace(thread_id, ctx.user_id)
    tok_t = observability.set_trace(trace)
    config = {"configurable": {"thread_id": thread_id}, "run_name": "smartbudget_agent"}
    try:
        with use_context(ctx):
            init: State = {"user_id": ctx.user_id, "request_id": thread_id, "text": message, "tool_call_count": 0,
                           "iterations": 0, "tokens": 0, "escalation_reason": None, "tool_log": [], "results": {}}
            st = get_graph().invoke(init, config)
            interrupts = st.get("__interrupt__")
            status = "pending_approval" if interrupts else st.get("status", "ok")
            alerts = _finish(trace, st, bool(interrupts), status, status)
            return _response(thread_id, st, interrupts, trace, alerts)
    finally:
        observability._trace_var.reset(tok_t)


class UnknownThread(AgentError):
    code = "NOT_FOUND"
    user_message = "No pending request with that id."


def run_approval(ctx: AuthContext, thread_id: str, approve: bool) -> dict:
    g = get_graph()
    config = {"configurable": {"thread_id": thread_id}, "run_name": "smartbudget_agent_resume"}
    snap = g.get_state(config)
    # Another user's thread is indistinguishable from a missing one.
    if not snap.values or snap.values.get("user_id") != ctx.user_id or not snap.next:
        raise UnknownThread()
    ctx.request_id = thread_id
    trace = observability.RequestTrace(thread_id + "-approval", ctx.user_id)
    tok_t = observability.set_trace(trace)
    try:
        with use_context(ctx):
            st = g.invoke(Command(resume={"approved": approve}), config)
            status = st.get("status", "ok")
            alerts = _finish(trace, st, False, status, status)
            return _response(thread_id, st, None, trace, alerts)
    finally:
        observability._trace_var.reset(tok_t)
