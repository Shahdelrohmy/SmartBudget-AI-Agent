"""LLM access: any OpenAI-compatible endpoint (Ollama by default) + a mock.

The graph only talks to the four task methods below, so a weak model can be
swapped or faked without touching graph logic.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import httpx

from .config import get_settings
from .errors import LLMUnavailable
from .security import SYSTEM_PREAMBLE, wrap_user_text
from .textutil import extract_amounts

_THINK = re.compile(r"<think>.*?(</think>|$)", re.S | re.I)


def strip_think(text: str) -> str:
    return _THINK.sub("", text or "").strip()


def extract_json(text: str) -> dict | None:
    """First balanced {...} in the text, parsed; None if there is none."""
    text = strip_think(text)
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            if depth == 0:
                try:
                    obj = json.loads(text[start:i + 1])
                    return obj if isinstance(obj, dict) else None
                except json.JSONDecodeError:
                    break
        start = text.find("{", start + 1)
    return None


@dataclass
class LLMOut:
    value: Any
    tokens: int
    model: str


class BaseLLM:
    def classify(self, text: str) -> LLMOut: ...
    def pick_category(self, text: str, categories: list[str]) -> LLMOut: ...
    def choose_tool(self, question: str, tools: list[dict], results: dict) -> LLMOut: ...
    def phrase(self, question: str, facts: dict, draft: str, arabic: bool) -> LLMOut: ...


# --------------------------------------------------------------------------- #
class OpenAICompatLLM(BaseLLM):
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.s = get_settings()
        self.http = httpx.Client(timeout=self.s.llm_timeout_s, transport=transport)

    # -- low level -------------------------------------------------------------
    def _chat(self, model: str, system: str, user: str, *, max_tokens: int, json_mode: bool = False) -> tuple[str, int]:
        s = self.s
        if model.lower().startswith("qwen3"):
            user += " /no_think"  # skip the slow "thinking" phase on small Qwen3 models
        body: dict[str, Any] = {
            "model": model, "temperature": 0.1, "max_tokens": max_tokens, "stream": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if s.send_ollama_options:
            body["options"] = {"num_ctx": s.llm_num_ctx}
        url = s.llm_base_url.rstrip("/") + "/chat/completions"
        try:
            r = self.http.post(url, json=body, headers={"Authorization": f"Bearer {s.llm_api_key}"})
            if r.status_code == 400 and json_mode:  # some servers lack response_format
                body.pop("response_format")
                r = self.http.post(url, json=body, headers={"Authorization": f"Bearer {s.llm_api_key}"})
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise LLMUnavailable(
                f"Cannot reach the LLM at {s.llm_base_url}. Start Ollama with `ollama serve`, then run "
                f"`ollama pull {s.ai_model_fast}` and `ollama pull {s.ai_model_main}`."
            ) from None
        except httpx.TimeoutException:
            raise LLMUnavailable(f"The model {model} did not answer within {s.llm_timeout_s:g}s "
                                 "(first call loads the model; try again, or use a smaller model).") from None
        if r.status_code == 404:
            raise LLMUnavailable(f"Model '{model}' not found on the server. Run `ollama pull {model}`.")
        if r.status_code >= 400:
            raise LLMUnavailable(f"LLM server error {r.status_code}: {r.text[:200]}")
        data = r.json()
        text = strip_think(data["choices"][0]["message"].get("content") or "")
        usage = data.get("usage") or {}
        tokens = usage.get("total_tokens") or (len(system + user + text) // 4)
        return text, int(tokens)

    # -- tasks ----------------------------------------------------------------
    def classify(self, text: str) -> LLMOut:
        system = (SYSTEM_PREAMBLE + ' Classify the user message. Answer ONLY JSON: '
                  '{"intent": "log_transaction" | "ask_money" | "other", "confidence": 0.0-1.0}. '
                  'log_transaction = the user reports spending or earning an amount. '
                  'ask_money = a question about their spending or budget. '
                  'other = anything else (complaints, advice, deleting data, unclear).')
        out, tok = self._chat(self.s.ai_model_fast, system, wrap_user_text(text), max_tokens=60, json_mode=True)
        obj = extract_json(out) or {}
        intent = obj.get("intent") if obj.get("intent") in ("log_transaction", "ask_money", "other") else "other"
        try:
            conf = max(0.0, min(1.0, float(obj.get("confidence", 0.0))))
        except (TypeError, ValueError):
            conf = 0.0
        if not obj:
            conf = 0.0
        return LLMOut({"intent": intent, "confidence": conf}, tok, self.s.ai_model_fast)

    def pick_category(self, text: str, categories: list[str]) -> LLMOut:
        system = (SYSTEM_PREAMBLE + " Pick the best expense category. Answer ONLY JSON: "
                  '{"category": "<one of: ' + ", ".join(categories) + '>"}.')
        out, tok = self._chat(self.s.ai_model_fast, system, wrap_user_text(text), max_tokens=30, json_mode=True)
        cat = (extract_json(out) or {}).get("category")
        return LLMOut(cat if cat in categories else "Other", tok, self.s.ai_model_fast)

    def choose_tool(self, question: str, tools: list[dict], results: dict) -> LLMOut:
        system = (SYSTEM_PREAMBLE + " Decide which tool to call next to answer the question, or finish. "
                  'Answer ONLY JSON: {"tool": "<name>", "args": {...}} or {"tool": "final"}. '
                  "Tools: " + json.dumps(tools, ensure_ascii=False))
        user = wrap_user_text(question) + "\n<facts>" + json.dumps(results, ensure_ascii=False) + "</facts>"
        out, tok = self._chat(self.s.ai_model_fast, system, user, max_tokens=80, json_mode=True)
        return LLMOut(extract_json(out), tok, self.s.ai_model_fast)

    def phrase(self, question: str, facts: dict, draft: str, arabic: bool) -> LLMOut:
        system = (SYSTEM_PREAMBLE + " Write a short, friendly answer (at most 3 sentences) to the user's "
                  "question using ONLY the numbers in <facts>. Do not add advice that is not in the facts. "
                  + ("Answer in Egyptian Arabic." if arabic else "Answer in English."))
        user = (wrap_user_text(question) + "\n<facts>" + json.dumps(facts, ensure_ascii=False)
                + "</facts>\n<draft>" + draft + "</draft>")
        out, tok = self._chat(self.s.ai_model_main, system, user, max_tokens=200)
        return LLMOut(out, tok, self.s.ai_model_main)

    def ping(self) -> bool:
        try:
            return self.http.get(self.s.llm_base_url.rstrip("/") + "/models", timeout=2).status_code < 500
        except httpx.HTTPError:
            return False


# --------------------------------------------------------------------------- #
class MockLLM(BaseLLM):
    """Deterministic stand-in: demos and tests run without Ollama."""
    name = "mock-llm"

    def classify(self, text: str) -> LLMOut:
        if extract_amounts(text):
            r = {"intent": "log_transaction", "confidence": 0.8}
        elif "?" in text or "؟" in text:
            r = {"intent": "ask_money", "confidence": 0.8}
        else:
            r = {"intent": "other", "confidence": 0.3}
        return LLMOut(r, 20, self.name)

    def pick_category(self, text: str, categories: list[str]) -> LLMOut:
        return LLMOut("Other", 10, self.name)

    def choose_tool(self, question: str, tools: list[dict], results: dict) -> LLMOut:
        from datetime import date
        from .nlp import plan_tools
        for call in plan_tools(question, date.today()):
            if call.tool not in results:
                return LLMOut({"tool": call.tool, "args": call.args}, 30, self.name)
        return LLMOut({"tool": "final"}, 10, self.name)

    def phrase(self, question: str, facts: dict, draft: str, arabic: bool) -> LLMOut:
        return LLMOut(draft, 40, self.name)


_override: BaseLLM | None = None


def set_llm(llm: BaseLLM | None) -> None:
    global _override
    _override = llm


def get_llm() -> BaseLLM:
    if _override is not None:
        return _override
    return MockLLM() if get_settings().mock_llm else _real()


_real_instance: OpenAICompatLLM | None = None


def _real() -> OpenAICompatLLM:
    global _real_instance
    if _real_instance is None:
        _real_instance = OpenAICompatLLM()
    return _real_instance
