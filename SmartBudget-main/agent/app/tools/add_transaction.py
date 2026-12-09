"""add_transaction: the only tool that writes. Idempotent and approval-gated."""
from __future__ import annotations

import hashlib
import time
from typing import Literal

from langchain_core.tools import tool
from pydantic import BaseModel, Field, field_validator

from .. import audit
from ..config import get_settings
from ..errors import ApprovalRequired
from ..security import AuthContext
from .base import backend, run_tool, today_in

NAME = "add_transaction"
SCOPE = "add_transaction"
DESCRIPTION = ("Record one expense or income. Idempotent: the same transaction sent twice inside "
               "the time window is stored once. Large amounts need human approval.")

DEFAULT_EXPENSE_CATEGORIES = {"Groceries", "Housing", "Transportation", "Dining", "Utilities",
                              "Entertainment", "Health", "Shopping"}


class Args(BaseModel):
    kind: Literal["expense", "income"]
    amount: float = Field(gt=0, le=1_000_000_000)
    category: str = Field(min_length=1, max_length=60)
    note: str = Field("", max_length=200)
    date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    idempotency_key: str | None = Field(None, max_length=128)

    @field_validator("category", "note")
    @classmethod
    def _no_control(cls, v: str) -> str:
        if any(ord(c) < 32 for c in v):
            raise ValueError("control characters are not allowed")
        return v.strip()


class Result(BaseModel):
    created: bool
    duplicate: bool
    kind: str
    amount: float
    category: str
    date: str
    record_id: str | None
    idempotency_key: str


def derive_key(user_id: str, kind: str, amount: float, category: str, date: str, note: str) -> str:
    raw = "|".join([user_id, kind, f"{amount:.2f}", category.strip().lower(), date, note.strip().lower()])
    return hashlib.sha256(raw.encode()).hexdigest()


def _reserve(key: str) -> tuple[bool, str | None]:
    """Atomically claim the key. Returns (claimed, existing_record_id)."""
    window = get_settings().idempotency_window_s
    now = time.time()
    with audit._lock:
        con = audit.connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT ts, record_id FROM idempotency WHERE key=?", (key,)).fetchone()
            if row and now - row[0] < window:
                con.execute("COMMIT")
                return False, row[1]
            con.execute("INSERT OR REPLACE INTO idempotency(key, ts, record_id) VALUES(?,?,NULL)", (key, now))
            con.execute("COMMIT")
            return True, None
        finally:
            con.close()


def _finish(key: str, record_id: str | None) -> None:
    with audit._lock:
        con = audit.connect()
        try:
            if record_id is None:
                con.execute("DELETE FROM idempotency WHERE key=?", (key,))  # failed: allow a retry
            else:
                con.execute("UPDATE idempotency SET record_id=? WHERE key=?", (record_id, key))
            con.commit()
        finally:
            con.close()


def _run(ctx: AuthContext, args: Args) -> Result:
    s = get_settings()
    day = args.date or today_in(ctx).isoformat()
    key = args.idempotency_key or derive_key(ctx.user_id, args.kind, args.amount, args.category, day, args.note)

    # Tool-level approval gate: holds even if the agent or graph is compromised.
    if args.amount > s.high_risk_amount and key not in ctx.approved_keys:
        raise ApprovalRequired(
            f"Amount {args.amount:g} is above {s.high_risk_amount:g}; a human must approve it first."
        )

    claimed, existing = _reserve(key)
    if not claimed:
        return Result(created=False, duplicate=True, kind=args.kind, amount=args.amount,
                      category=args.category, date=day, record_id=existing, idempotency_key=key)

    path, label = ("/expenses", "category") if args.kind == "expense" else ("/incomes", "source")
    body = {label: args.category, "amount": args.amount, "date": day, "description": args.note,
            "frequency": "once"}
    if args.kind == "expense":
        body["customCategory"] = args.category not in DEFAULT_EXPENSE_CATEGORIES
    record_id = None
    try:
        created = backend().post(path, token=ctx.token, json=body, tool=NAME)
        record_id = created["id"]
    finally:
        _finish(key, record_id)
    return Result(created=True, duplicate=False, kind=args.kind, amount=args.amount,
                  category=args.category, date=day, record_id=record_id, idempotency_key=key)


def execute(args: Args) -> Result:
    return run_tool(NAME, SCOPE, args, _run)


@tool(NAME, args_schema=Args, description=DESCRIPTION)
def add_transaction(kind: str, amount: float, category: str, note: str = "",
                    date: str | None = None, idempotency_key: str | None = None) -> dict:
    return execute(Args(kind=kind, amount=amount, category=category, note=note, date=date,
                        idempotency_key=idempotency_key)).model_dump()
