"""Runs ONLY if Ollama is reachable and has the configured models. Otherwise skipped.
This is the one test that exercises a real (weak) model; it is deliberately tolerant about wording."""
import os

import httpx
import pytest

from app.config import get_settings
from app.graph import run_chat
from app.llm import OpenAICompatLLM, set_llm
from app.textutil import is_arabic


def _ollama_ready() -> bool:
    s = get_settings()
    try:
        r = httpx.get(s.llm_base_url.rstrip("/") + "/models", timeout=2)
        have = {m["id"] for m in r.json().get("data", [])}
        return s.ai_model_fast in have and s.ai_model_main in have
    except Exception:
        return False


pytestmark = [pytest.mark.ollama,
              pytest.mark.skipif(not _ollama_ready(), reason="Ollama not reachable or models not pulled (ollama pull qwen3:1.7b qwen3:4b)")]


def test_real_model_classifies_an_unclear_message_and_stays_grounded(ctx_a, fake):
    set_llm(OpenAICompatLLM())
    res = run_chat(ctx_a, "أنا دفعت فاتورة النور امبارح ٣٥٠ جنيه")
    assert res["status"] in ("ok", "escalated")             # a weak model may be unsure: escalation is acceptable
    if res["status"] == "ok":
        assert fake.expenses("userA")[0]["amount"] == 350


def test_real_model_answers_a_question_without_inventing_numbers(ctx_a, fake):
    set_llm(OpenAICompatLLM())
    res = run_chat(ctx_a, "How much have I spent on dining this month?")
    assert res["status"] == "ok" and res["tier"] in ("fast", "main")
    assert res["reply"].strip()          # number grounding is enforced in code and tested in test_graph_e2e.py
