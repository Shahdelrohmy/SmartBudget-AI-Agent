"""FastAPI service: POST /agent/chat, POST /agent/approve, GET /agent/guard, GET /health."""
from __future__ import annotations

import logging

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import budget_guard, observability
from .config import get_settings
from .errors import (AgentError, AuthError, BackendRejected, BackendUnavailable, CircuitOpen, LLMUnavailable,
                     PermissionDenied)
from .graph import UnknownThread, run_approval, run_chat
from .llm import get_llm
from .security import authenticate, use_context
from .tools.base import backend

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("smartbudget.agent")

app = FastAPI(title="SmartBudget AI Agent", version="1.0.0")

STATUS = {AuthError: 401, PermissionDenied: 403, BackendUnavailable: 503, CircuitOpen: 503,
          LLMUnavailable: 503, UnknownThread: 404, BackendRejected: 400}


@app.on_event("startup")
def _startup() -> None:
    s = get_settings()
    ls = observability.langsmith_enabled()
    log.info("agent starting | backend=%s | llm=%s (%s) | fast=%s main=%s | langsmith=%s",
             s.backend_url, "MOCK" if s.mock_llm else s.llm_base_url, "mock" if s.mock_llm else "openai-compatible",
             s.ai_model_fast, s.ai_model_main, "on" if ls else "off")
    if not backend().ping():
        log.warning("SmartBudget backend is NOT reachable at %s. Start it: cd backend && npm run dev", s.backend_url)
    if not s.mock_llm and not get_llm().ping():
        log.warning("LLM server NOT reachable at %s. Start it: `ollama serve` then `ollama pull %s` and "
                    "`ollama pull %s` (or set MOCK_LLM=true to demo without Ollama).",
                    s.llm_base_url, s.ai_model_fast, s.ai_model_main)


@app.exception_handler(AgentError)
async def _agent_error(_: Request, exc: AgentError):
    status = next((c for t, c in STATUS.items() if isinstance(exc, t)), 500)
    return JSONResponse(status_code=status, content={"error": {"code": exc.code, "message": exc.detail}})


def _auth(authorization: str | None):
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise AuthError("Missing bearer token. Get one with POST /api/v1/agent/token on the backend.")
    return authenticate(token)


class ChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class ApproveBody(BaseModel):
    thread_id: str = Field(min_length=8, max_length=64)
    approve: bool


@app.post("/agent/chat")
def chat(body: ChatBody, authorization: str | None = Header(None)):
    ctx = _auth(authorization)
    return run_chat(ctx, body.message)


@app.post("/agent/approve")
def approve(body: ApproveBody, authorization: str | None = Header(None)):
    ctx = _auth(authorization)
    return run_approval(ctx, body.thread_id, body.approve)


@app.get("/agent/guard")
def guard(authorization: str | None = Header(None)):
    ctx = _auth(authorization)
    with use_context(ctx):
        return budget_guard.run().model_dump()


@app.get("/health")
def health():
    s = get_settings()
    be = backend().ping()
    llm_ok = True if s.mock_llm else get_llm().ping()
    alerts = observability.health_alerts()
    status = "ok" if be and llm_ok and not alerts["active_daily_alerts"] else "degraded"
    return {
        "status": status,
        "backend": {"url": s.backend_url, "reachable": be,
                    "circuit_open": backend().breaker.is_open,
                    **({} if be else {"hint": "Start MongoDB and the backend: cd backend && npm run dev"})},
        "llm": {"mode": "mock" if s.mock_llm else "openai-compatible", "base_url": s.llm_base_url,
                "fast": s.ai_model_fast, "main": s.ai_model_main, "reachable": llm_ok,
                **({} if llm_ok else {"hint": f"Start Ollama: ollama serve; ollama pull {s.ai_model_fast}; "
                                              f"ollama pull {s.ai_model_main}"})},
        "langsmith": observability.langsmith_enabled(),
        "escalation": {"high_risk_amount": s.high_risk_amount, "confidence_threshold": s.confidence_threshold,
                       "max_tool_calls": s.max_tool_calls},
        "tiers": observability.tier_share(),
        "alerts": alerts,
    }
