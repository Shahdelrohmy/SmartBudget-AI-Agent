from __future__ import annotations

from datetime import date

from langchain_core.tools import tool
from pydantic import BaseModel

from ..security import AuthContext
from .base import backend, run_tool, today_in

NAME = "daily_limit"
SCOPE = "read"
DESCRIPTION = ("How much the user can still spend per day until the end of the budget period "
               "(budget remaining divided by days left). No arguments.")


class Args(BaseModel):
    pass


class Result(BaseModel):
    has_budget: bool
    currency: str
    remaining: float = 0.0
    days_left: int = 0
    daily_limit: float = 0.0
    period_end: str | None = None


def _run(ctx: AuthContext, args: Args) -> Result:
    b = backend().get("/budget", token=ctx.token, tool=NAME)
    if not b or not b["progress"]["target"]:
        return Result(has_budget=False, currency=ctx.currency)
    p = b["progress"]
    today = today_in(ctx)
    end = date.fromisoformat(p["range"]["end"])
    days_left = max((end - today).days + 1, 1)  # today counts; end date is inclusive
    remaining = round(p["target"] - p["actual"], 2)
    return Result(
        has_budget=True, currency=ctx.currency, remaining=remaining, days_left=days_left,
        daily_limit=round(max(remaining, 0) / days_left, 2), period_end=p["range"]["end"],
    )


def execute(args: Args | None = None) -> Result:
    return run_tool(NAME, SCOPE, args or Args(), _run)


@tool(NAME, args_schema=Args, description=DESCRIPTION)
def daily_limit() -> dict:
    return execute(Args()).model_dump()
