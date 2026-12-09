"""Backend REST client + the audited/authorised tool runner.

Every tool call goes through `run_tool`, which
  1. re-checks the scope on its own (tool-level auth, checklist #3),
  2. runs the tool,
  3. writes an audit_log row (checklist #7), whatever happened.
"""
from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

import httpx

from .. import audit
from ..config import get_settings
from ..errors import (
    AgentError, AuthError, BackendRejected, BackendUnavailable, CircuitOpen, PermissionDenied,
)
from ..security import AuthContext, current_context, require_scope


class CircuitBreaker:
    """Opens after N consecutive failures; lets one trial through after the reset time."""

    def __init__(self, failures: int, reset_s: float):
        self.failures, self.reset_s = failures, reset_s
        self._count, self._opened_at = 0, None
        self._lock = threading.Lock()

    def before(self) -> None:
        with self._lock:
            if self._opened_at is None:
                return
            if time.monotonic() - self._opened_at >= self.reset_s:
                self._opened_at = None  # half-open: allow a trial call
                self._count = self.failures - 1
                return
            raise CircuitOpen()

    def success(self) -> None:
        with self._lock:
            self._count, self._opened_at = 0, None

    def failure(self) -> None:
        with self._lock:
            self._count += 1
            if self._count >= self.failures:
                self._opened_at = time.monotonic()

    @property
    def is_open(self) -> bool:
        return self._opened_at is not None


class BackendClient:
    def __init__(self, base_url: str | None = None, transport: httpx.BaseTransport | None = None):
        s = get_settings()
        self.base = (base_url or s.backend_url).rstrip("/") + "/api/v1"
        self.root = (base_url or s.backend_url).rstrip("/")
        self.s = s
        self.breaker = CircuitBreaker(s.breaker_failures, s.breaker_reset_s)
        self.http = httpx.Client(timeout=s.tool_timeout_s, transport=transport)

    def _request(self, method: str, path: str, *, token: str, params=None, json=None, tool="") -> Any:
        self.breaker.before()
        last: Exception | None = None
        for attempt in range(self.s.tool_retries + 1):
            try:
                r = self.http.request(
                    method, self.base + path, params=params, json=json,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                )
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last = e
            else:
                if r.status_code < 400:
                    self.breaker.success()
                    return r.json() if r.content else None
                msg = _error_message(r)
                if r.status_code == 401:
                    self.breaker.success()
                    raise AuthError(msg)
                if r.status_code == 403:
                    self.breaker.success()
                    raise PermissionDenied(msg)
                if r.status_code < 500 and r.status_code != 429:
                    self.breaker.success()  # the backend is healthy; the request was bad
                    raise BackendRejected(f"{r.status_code}: {msg}")
                last = BackendUnavailable(f"{r.status_code}: {msg}")
            if attempt < self.s.tool_retries:
                time.sleep(self.s.tool_backoff_s * (2 ** attempt))
        self.breaker.failure()
        if isinstance(last, BackendUnavailable):
            raise last
        raise BackendUnavailable(
            f"SmartBudget backend is not reachable at {self.root}. "
            "Start MongoDB and the backend: `cd backend && npm run dev` (or `npm run dev:memory`)."
        )

    def get(self, path: str, *, token: str, params=None, tool="") -> Any:
        return self._request("GET", path, token=token, params=params, tool=tool)

    def post(self, path: str, *, token: str, json=None, tool="") -> Any:
        return self._request("POST", path, token=token, json=json, tool=tool)

    def ping(self) -> bool:
        try:
            return self.http.get(self.root + "/health", timeout=2).status_code < 500
        except httpx.HTTPError:
            return False


def _error_message(r: httpx.Response) -> str:
    try:
        return str(r.json().get("error", {}).get("message", r.text[:200]))
    except Exception:
        return r.text[:200]


_client: BackendClient | None = None
_client_lock = threading.Lock()


def backend() -> BackendClient:
    global _client
    with _client_lock:
        if _client is None:
            _client = BackendClient()
        return _client


def set_backend(client: BackendClient | None) -> None:
    """Tests inject a client (or None to reset)."""
    global _client
    _client = client


# --------------------------------------------------------------------------- #
def today_in(ctx: AuthContext) -> date:
    try:
        return datetime.now(ZoneInfo(ctx.timezone)).date()
    except Exception:
        return date.today()


def month_start(ctx: AuthContext, month: str | None) -> str:
    return f"{month}-01" if month else today_in(ctx).replace(day=1).isoformat()


def run_tool(name: str, scope: str, args: Any, fn: Callable[[AuthContext, Any], Any]) -> Any:
    """Authorise, execute, audit. `args` is the validated Pydantic model."""
    t0 = time.perf_counter()
    status = "ok"
    ctx = None
    try:
        ctx = require_scope(scope)
        return fn(ctx, args)
    except AgentError as e:
        status = e.code.lower()
        raise
    except Exception:
        status = "error"
        raise
    finally:
        try:
            uid = ctx.user_id if ctx else getattr(_safe_ctx(), "user_id", None)
            rid = ctx.request_id if ctx else getattr(_safe_ctx(), "request_id", None)
            audit.log_tool_call(
                user_id=uid, tool=name, args=args.model_dump() if hasattr(args, "model_dump") else {},
                result_status=status, latency_ms=(time.perf_counter() - t0) * 1000, request_id=rid,
            )
        except Exception:  # auditing must never break the request, but must be loud
            import logging
            logging.getLogger("smartbudget.agent").exception("AUDIT WRITE FAILED for tool %s", name)


def _safe_ctx():
    try:
        return current_context()
    except AgentError:
        return None
