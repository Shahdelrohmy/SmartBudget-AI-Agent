"""Audit log of every tool call (SQLite, table `audit_log`) + request log."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from typing import Any

from .config import get_settings

_lock = threading.Lock()
_SECRET_KEY = re.compile(r"token|authorization|password|secret|api[_-]?key|cookie|email", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  user_id TEXT,
  tool TEXT NOT NULL,
  args TEXT,
  result_status TEXT NOT NULL,
  latency_ms REAL,
  request_id TEXT
);
CREATE INDEX IF NOT EXISTS audit_user ON audit_log(user_id, ts);
CREATE TABLE IF NOT EXISTS request_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  day TEXT NOT NULL,
  request_id TEXT,
  user_id TEXT,
  intent TEXT,
  tier TEXT,
  model TEXT,
  tokens INTEGER,
  cost_usd REAL,
  iterations INTEGER,
  tool_calls INTEGER,
  status TEXT,
  latency_ms REAL
);
CREATE TABLE IF NOT EXISTS idempotency(
  key TEXT PRIMARY KEY,
  ts REAL NOT NULL,
  record_id TEXT
);
"""


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(get_settings().audit_db, timeout=10)
    con.executescript(SCHEMA)
    return con


def mask(value: Any) -> Any:
    """Recursively replace secret-looking fields with '***'."""
    if isinstance(value, dict):
        return {k: ("***" if _SECRET_KEY.search(str(k)) else mask(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask(v) for v in value]
    if isinstance(value, str) and re.search(r"eyJ[\w-]{8,}\.[\w-]{8,}\.", value):
        return "***"  # a JWT pasted anywhere
    return value


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()) + f".{int(time.time()*1000)%1000:03d}"


def log_tool_call(*, user_id: str | None, tool: str, args: dict, result_status: str,
                  latency_ms: float, request_id: str | None) -> None:
    with _lock:
        con = connect()
        try:
            con.execute(
                "INSERT INTO audit_log(ts,user_id,tool,args,result_status,latency_ms,request_id)"
                " VALUES(?,?,?,?,?,?,?)",
                (now_iso(), user_id, tool, json.dumps(mask(args), ensure_ascii=False, default=str),
                 result_status, round(latency_ms, 2), request_id),
            )
            con.commit()
        finally:
            con.close()


def read_audit(user_id: str | None = None, limit: int = 100) -> list[dict]:
    with _lock:
        con = connect()
        try:
            q = "SELECT ts,user_id,tool,args,result_status,latency_ms,request_id FROM audit_log"
            params: tuple = ()
            if user_id:
                q += " WHERE user_id=?"
                params = (user_id,)
            q += " ORDER BY id DESC LIMIT ?"
            rows = con.execute(q, (*params, limit)).fetchall()
        finally:
            con.close()
    keys = ["ts", "user_id", "tool", "args", "result_status", "latency_ms", "request_id"]
    return [dict(zip(keys, r)) for r in rows]
