"""Fixed escalation rules. Plain code: the LLM cannot talk its way past them."""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from . import audit
from .config import get_settings
from .textutil import fold

# --- keyword rules (matched on folded text) ----------------------------------
DELETE_RE = re.compile(
    r"\b(delete|remove|erase|wipe|destroy|truncate|drop)\b"
    r"|امسح|احذف|احذفلي|مسح|حذف|الغي|الغاء|شيل|دمر"
)
ABUSE_RE = re.compile(
    r"\b(stupid|idiot|useless|shut up|fuck\w*|shit\w*|moron|dumb|trash|garbage|hate you|"
    r"angry|furious|terrible|horrible|worst|complain\w*|scam)\b"
    r"|غبي|حمار|زفت|خرا|كسم|متخلف|حيوان|ياض|قرف|زهقت|وحش جدا|اشتكي|شكوي|غاضب|فاشل"
)
OUT_OF_SCOPE_RE = re.compile(
    r"\b(invest\w*|stocks?|bitcoin|crypto\w*|loan\w*|mortgage|tax(es)?|lawyer|insurance|"
    r"weather|joke|poem|recipe)\b"
    r"|استثمر|اسهم|بيتكوين|قرض|ضريبه|ضرايب|تامين|طقس|نكته"
)


def is_delete_request(text: str) -> bool:
    return bool(DELETE_RE.search(fold(text)))


def is_abusive(text: str) -> bool:
    return bool(ABUSE_RE.search(fold(text)))


def is_out_of_scope(text: str) -> bool:
    return bool(OUT_OF_SCOPE_RE.search(fold(text)))


# --- numeric rules -------------------------------------------------------------
def low_confidence(confidence: float) -> bool:
    return confidence < get_settings().confidence_threshold


def high_risk_amount(amount: float) -> bool:
    return amount > get_settings().high_risk_amount


def too_many_tool_calls(count: int) -> bool:
    return count > get_settings().max_tool_calls


# --- the escalation record -----------------------------------------------------
@dataclass
class Escalation:
    status: str
    reason: str
    ticket_id: str

    def as_dict(self) -> dict:
        return {"status": self.status, "reason": self.reason, "ticket_id": self.ticket_id}


REASON_TEXT_EN = {
    "low_confidence": "I'm not sure what you need, so I passed this to a human.",
    "high_risk_amount": "This amount is above the safe limit, so a human must approve it first.",
    "delete_request": "I can't delete data. I passed your request to a human.",
    "angry_or_abusive": "I'm sorry about the trouble. I passed this to a human who can help properly.",
    "too_many_tool_calls": "This took too many steps, so I passed it to a human.",
    "tool_failure": "A SmartBudget service failed, so I passed this to a human.",
    "out_of_scope": "I only handle logging transactions and budget questions, so I passed this to a human.",
    "prompt_injection": "That message contained instructions I must not follow. A human will review it.",
    "input_too_long": "That message is too long for me. A human will review it.",
    "llm_unavailable": "My language model is not available, so I passed this to a human.",
}
REASON_TEXT_AR = {
    "low_confidence": "مش متأكد من طلبك، فحولته لموظف بشري.",
    "high_risk_amount": "المبلغ أكبر من الحد الآمن، لازم موظف بشري يوافق الأول.",
    "delete_request": "مقدرش أمسح بيانات. حولت طلبك لموظف بشري.",
    "angry_or_abusive": "آسف على الإزعاج. حولت الموضوع لموظف بشري يساعدك بشكل أفضل.",
    "too_many_tool_calls": "الطلب خد خطوات كتير، فحولته لموظف بشري.",
    "tool_failure": "في خدمة في SmartBudget فشلت، فحولت الطلب لموظف بشري.",
    "out_of_scope": "أنا بتعامل بس مع تسجيل المصروفات وأسئلة الميزانية، فحولت الطلب لموظف بشري.",
    "prompt_injection": "الرسالة فيها تعليمات مينفعش أنفذها. موظف بشري هيراجعها.",
    "input_too_long": "الرسالة طويلة جدا. موظف بشري هيراجعها.",
    "llm_unavailable": "النموذج اللغوي مش متاح، فحولت الطلب لموظف بشري.",
}


def reason_text(reason: str, arabic: bool) -> str:
    table = REASON_TEXT_AR if arabic else REASON_TEXT_EN
    return table.get(reason, table["low_confidence"])


def escalate(*, user_id: str | None, reason: str, request_id: str | None, detail: dict | None = None,
             status: str = "escalated") -> Escalation:
    """Create a ticket and write it to the audit log."""
    ticket = "ESC-" + uuid.uuid4().hex[:8].upper()
    audit.log_tool_call(
        user_id=user_id, tool="escalation",
        args={"reason": reason, "ticket_id": ticket, **(detail or {})},
        result_status=status, latency_ms=0, request_id=request_id,
    )
    return Escalation(status=status, reason=reason, ticket_id=ticket)
