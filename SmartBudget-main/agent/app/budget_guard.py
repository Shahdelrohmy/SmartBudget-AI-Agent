"""budget_guard: is the user spending faster than the budget allows? (pure code)"""
from __future__ import annotations

from pydantic import BaseModel

from .textutil import is_arabic
from .nlp import label, money
from .tools import daily_limit as dl_tool
from .tools import spending_status as st_tool
from .tools import surplus as sp_tool

PACE_TOLERANCE_PCT = 10  # allowed gap between % spent and % of period elapsed


class GuardReport(BaseModel):
    has_budget: bool
    over_pace: bool = False
    percent_used: float = 0
    percent_elapsed: float = 0
    projected: float = 0
    target: float = 0
    currency: str = ""
    suggestions: list[dict] = []   # machine-readable
    message: str = ""


def evaluate(status: st_tool.Result, daily: dl_tool.Result, surplus: sp_tool.Result, arabic: bool = False) -> GuardReport:
    b = status.budget
    cur = status.currency
    if not b:
        return GuardReport(has_budget=False, currency=cur,
                           message="مفيش ميزانية متسجلة." if arabic else "No budget is set, nothing to guard.")
    over = (b.percent_used > b.percent_of_period_elapsed + PACE_TOLERANCE_PCT) or b.projected > b.target
    rep = GuardReport(has_budget=True, over_pace=over, percent_used=b.percent_used,
                      percent_elapsed=b.percent_of_period_elapsed, projected=b.projected,
                      target=b.target, currency=cur)
    if not over:
        rep.message = (f"ماشي كويس: صرفت {b.percent_used:g}% من الميزانية و{b.percent_of_period_elapsed:g}% من الفترة عدّى."
                       if arabic else
                       f"On track: {b.percent_used:g}% of the budget used, {b.percent_of_period_elapsed:g}% of the period elapsed.")
        return rep

    excess = max(b.projected - b.target, 0)
    top = status.by_category[0] if status.by_category else None
    exhausted = daily.has_budget and daily.remaining <= 0
    if daily.has_budget and not exhausted:
        rep.suggestions.append({"type": "daily_limit", "amount": daily.daily_limit, "days_left": daily.days_left})
        if excess > 0 and daily.days_left:
            rep.suggestions.append({"type": "cut_per_day", "amount": round(excess / daily.days_left, 2)})
    if exhausted:
        rep.suggestions.append({"type": "budget_exhausted", "over_by": round(-daily.remaining, 2)})
    if top:
        rep.suggestions.append({"type": "top_category", "name": top.name, "amount": top.amount})
    if surplus.categories:
        s = surplus.categories[0]
        rep.suggestions.append({"type": "reallocate_from", "name": s.name, "amount": s.surplus})

    parts = []
    if arabic:
        parts.append(f"تنبيه: بتصرف أسرع من الميزانية ({b.percent_used:g}% اتصرف و{b.percent_of_period_elapsed:g}% من الفترة عدّى)")
        if excess > 0:
            parts.append(f"بالمعدل ده هتوصل لـ {money(b.projected, cur)} من {money(b.target, cur)}")
        if exhausted:
            parts.append(f"الميزانية خلصت وتعديتها بـ {money(-daily.remaining, cur)}")
        elif daily.has_budget:
            parts.append(f"حاول متعديش {money(daily.daily_limit, cur)} في اليوم")
        if top:
            parts.append(f"أكبر بند: {label(top.name, True)} ({money(top.amount, cur)})")
        if surplus.categories:
            parts.append(f"ممكن تاخد من {label(surplus.categories[0].name, True)} (فاضل {money(surplus.categories[0].surplus, cur)})")
        rep.message = ". ".join(parts) + "."
    else:
        parts.append(f"Heads up: you're spending faster than your budget ({b.percent_used:g}% used, "
                     f"{b.percent_of_period_elapsed:g}% of the period elapsed)")
        if excess > 0:
            parts.append(f"at this pace you'll reach {money(b.projected, cur)} against {money(b.target, cur)}")
        if exhausted:
            parts.append(f"the budget is used up and you are over by {money(-daily.remaining, cur)}")
        elif daily.has_budget:
            parts.append(f"try to stay under {money(daily.daily_limit, cur)} per day")
        if top:
            parts.append(f"biggest category: {top.name} ({money(top.amount, cur)})")
        if surplus.categories:
            parts.append(f"you could shift from {surplus.categories[0].name} ({money(surplus.categories[0].surplus, cur)} left)")
        rep.message = "; ".join(parts) + "."
    return rep


def run(arabic: bool = False) -> GuardReport:
    """Reads via the tools (so it is authorised + audited like everything else)."""
    return evaluate(st_tool.execute(st_tool.Args()), dl_tool.execute(), sp_tool.execute(), arabic)
