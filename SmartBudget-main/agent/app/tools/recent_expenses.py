from __future__ import annotations

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from ..security import AuthContext
from .base import backend, run_tool

NAME = "recent_expenses"
SCOPE = "read"
DESCRIPTION = "The user's most recent expenses (newest first), optionally only one category. limit 1-20."


class Args(BaseModel):
    limit: int = Field(5, ge=1, le=20)
    category: str | None = Field(None, max_length=60)


class Item(BaseModel):
    date: str
    category: str
    amount: float
    note: str  # data minimisation: no ids, no emails


class Result(BaseModel):
    currency: str
    items: list[Item]


def _run(ctx: AuthContext, args: Args) -> Result:
    rows = backend().get("/expenses", token=ctx.token, tool=NAME)  # backend has no paging/filter
    if args.category:
        want = args.category.strip().lower()
        rows = [r for r in rows if r["category"].lower() == want]
    items = [Item(date=r["date"], category=r["category"], amount=r["amount"], note=r.get("description", ""))
             for r in rows[: args.limit]]
    return Result(currency=ctx.currency, items=items)


def execute(args: Args) -> Result:
    return run_tool(NAME, SCOPE, args, _run)


@tool(NAME, args_schema=Args, description=DESCRIPTION)
def recent_expenses(limit: int = 5, category: str | None = None) -> dict:
    return execute(Args(limit=limit, category=category)).model_dump()
