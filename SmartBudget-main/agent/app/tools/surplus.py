from __future__ import annotations

from langchain_core.tools import tool
from pydantic import BaseModel

from ..security import AuthContext
from .base import backend, run_tool

NAME = "categories_with_surplus"
SCOPE = "read"
DESCRIPTION = ("Budget categories that are still under their limit this period, with how much is "
               "left in each (largest first). No arguments.")


class Args(BaseModel):
    pass


class Surplus(BaseModel):
    name: str
    budget: float
    spent: float
    surplus: float


class Result(BaseModel):
    has_budget: bool
    currency: str
    categories: list[Surplus]


def _run(ctx: AuthContext, args: Args) -> Result:
    b = backend().get("/budget", token=ctx.token, tool=NAME)
    if not b:
        return Result(has_budget=False, currency=ctx.currency, categories=[])
    rows = [
        Surplus(name=i["name"], budget=i["target"], spent=i["actual"], surplus=round(i["target"] - i["actual"], 2))
        for i in b["progress"]["items"] if i["target"] > 0 and i["actual"] < i["target"]
    ]
    rows.sort(key=lambda r: r.surplus, reverse=True)
    return Result(has_budget=True, currency=ctx.currency, categories=rows)


def execute(args: Args | None = None) -> Result:
    return run_tool(NAME, SCOPE, args or Args(), _run)


@tool(NAME, args_schema=Args, description=DESCRIPTION)
def categories_with_surplus() -> dict:
    return execute(Args()).model_dump()
