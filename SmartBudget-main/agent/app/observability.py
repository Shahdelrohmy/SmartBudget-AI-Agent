"""Local JSONL trace (always), optional LangSmith, alert thresholds."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field

from . import audit
from .config import apply_langsmith_env, get_settings

log = logging.getLogger("smartbudget.agent")
TIER_ORDER = {"rules": 0, "fast": 1, "main": 2}

import contextvars  # noqa: E402

_trace_var: contextvars.ContextVar["RequestTrace | None"] = contextvars.ContextVar("trace", default=None)


def current_trace() -> "RequestTrace | None":
    return _trace_var.get()


def set_trace(t: "RequestTrace | None"):
    return _trace_var.set(t)


def record_llm(model: str, tokens: int, tier: str) -> None:
    t = current_trace()
    if t:
        t.add_llm(model, tokens, tier)


def langsmith_enabled() -> bool:
    return apply_langsmith_env(get_settings())


@dataclass
class RequestTrace:
    """Collects the 6 trace fields for one request: time, model, tokens,
    latency, tool calls, result."""
    request_id: str
    user_id: str
    started: float = field(default_factory=time.perf_counter)
    models: list[str] = field(default_factory=list)
    tokens: int = 0
    tool_calls: list[dict] = field(default_factory=list)
    tier: str = "rules"

    def add_llm(self, model: str, tokens: int, tier: str) -> None:
        if model not in self.models:
            self.models.append(model)
        self.tokens += tokens
        if TIER_ORDER[tier] > TIER_ORDER[self.tier]:
            self.tier = tier


def finish(trace: RequestTrace, *, intent: str, status: str, iterations: int, result: str) -> list[str]:
    """Write the JSONL line + request_log row, return the alerts raised."""
    s = get_settings()
    latency_ms = (time.perf_counter() - trace.started) * 1000
    cost = trace.tokens / 1000 * s.cost_per_1k_tokens_usd
    ts = time.strftime("%Y-%m-%dT%H:%M:%S")
    line = {
        "time": ts,
        "model": trace.models or ["none (rules only)"],
        "tokens": trace.tokens,
        "latency_ms": round(latency_ms, 1),
        "tool_calls": [t["tool"] for t in trace.tool_calls],
        "result": result,
        # extras that are handy while debugging
        "request_id": trace.request_id, "intent": intent, "tier": trace.tier, "status": status,
    }
    with open(s.trace_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")

    with audit._lock:
        con = audit.connect()
        try:
            con.execute(
                "INSERT INTO request_log(ts,day,request_id,user_id,intent,tier,model,tokens,cost_usd,"
                "iterations,tool_calls,status,latency_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ts, ts[:10], trace.request_id, trace.user_id, intent, trace.tier,
                 ",".join(trace.models), trace.tokens, cost, iterations, len(trace.tool_calls),
                 status, latency_ms),
            )
            con.commit()
        finally:
            con.close()

    alerts: list[str] = []
    if trace.tokens > s.alert_tokens_per_request:
        alerts.append(f"tokens_per_request {trace.tokens} > {s.alert_tokens_per_request}")
    if iterations > s.alert_max_iterations:
        alerts.append(f"iterations {iterations} > {s.alert_max_iterations}")
    day = daily_totals()
    if day["cost_usd"] > s.daily_cost_limit_usd:
        alerts.append(f"daily_cost {day['cost_usd']:.4f} > {s.daily_cost_limit_usd}")
    for a in alerts:
        log.warning("ALERT request=%s %s", trace.request_id, a)
        _recent_alerts.append({"time": ts, "alert": a, "request_id": trace.request_id})
    del _recent_alerts[:-50]
    return alerts


_recent_alerts: list[dict] = []


def daily_totals() -> dict:
    day = time.strftime("%Y-%m-%d")
    with audit._lock:
        con = audit.connect()
        try:
            n, tok, cost = con.execute(
                "SELECT COUNT(*),COALESCE(SUM(tokens),0),COALESCE(SUM(cost_usd),0) FROM request_log WHERE day=?",
                (day,)).fetchone()
        finally:
            con.close()
    return {"day": day, "requests": n, "tokens": tok, "cost_usd": cost}


def tier_share() -> dict:
    with audit._lock:
        con = audit.connect()
        try:
            rows = con.execute("SELECT tier,COUNT(*) FROM request_log GROUP BY tier").fetchall()
        finally:
            con.close()
    total = sum(n for _, n in rows)
    out = {t: {"requests": 0, "share": 0.0} for t in TIER_ORDER}
    for tier, n in rows:
        out[tier] = {"requests": n, "share": round(n / total, 3) if total else 0.0}
    return {"total": total, **out}


def health_alerts() -> dict:
    s = get_settings()
    day = daily_totals()
    active = []
    if day["cost_usd"] > s.daily_cost_limit_usd:
        active.append(f"daily cost {day['cost_usd']:.4f} over limit {s.daily_cost_limit_usd}")
    return {
        "thresholds": {
            "daily_cost_limit_usd": s.daily_cost_limit_usd,
            "tokens_per_request": s.alert_tokens_per_request,
            "iterations": s.alert_max_iterations,
        },
        "today": day,
        "active_daily_alerts": active,
        "recent_alerts": _recent_alerts[-10:],
    }
