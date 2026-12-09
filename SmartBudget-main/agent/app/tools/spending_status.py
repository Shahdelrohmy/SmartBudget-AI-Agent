from __future__ import annotations

import re

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from ..security import AuthContext
from .base import backend, month_start, run_tool

NAME = "get_spending_status"
SCOPE = "read"
DESCRIPTION = ("Totals for one month: income, expenses, net, spending per category and, if the user "
               "has a budget, how much of it is used. month is YYYY-MM (default: this month).")


class Args(BaseModel):
    month: str | None = Field(None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$", description="YYYY-MM")


class CategoryTotal(BaseModel):
    name: str
    amount: float


class BudgetInfo(BaseModel):
    interval: str
    target: float
    spent: float
    remaining: float
    percent_used: float
    percent_of_period_elapsed: float
    projected: float
    period_start: str
    period_end: str


class Result(BaseModel):
    month: str
    currency: str
    income: float
    expense: float
    net: float
    by_category: list[CategoryTotal]
    budget: BudgetInfo | None


def to_budget_info(progress: dict | None) -> BudgetInfo | None:
    if not progress or not progress.get("target"):
        return None
    return BudgetInfo(
        interval=progress["interval"], target=progress["target"], spent=progress["actual"],
        remaining=round(progress["target"] - progress["actual"], 2),
        percent_used=progress["percent"], percent_of_period_elapsed=round(progress["elapsed"] * 100, 1),
        projected=progress["projected"], period_start=progress["range"]["start"],
        period_end=progress["range"]["end"],
    )


def _run(ctx: AuthContext, args: Args) -> Result:
    start = month_start(ctx, args.month)
    data = backend().get("/analytics/summary", token=ctx.token,
                         params={"interval": "monthly", "date": start}, tool=NAME)
    cur = data["current"]
    return Result(
        month=start[:7], currency=ctx.currency, income=cur["income"], expense=cur["expense"], net=cur["net"],
        by_category=[CategoryTotal(name=c["name"], amount=c["amount"]) for c in cur["byCategory"]],
        budget=to_budget_info(data.get("budget")),
    )


def execute(args: Args) -> Result:
    return run_tool(NAME, SCOPE, args, _run)


@tool(NAME, args_schema=Args, description=DESCRIPTION)
def get_spending_status(month: str | None = None) -> dict:
    return execute(Args(month=month)).model_dump()
