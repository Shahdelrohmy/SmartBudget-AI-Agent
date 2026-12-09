"""Tier 1: zero-cost rules (Arabic + English, Arabic-Indic digits)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from . import escalation
from .textutil import extract_amounts, fold, is_arabic, to_ascii_digits

INTENTS = ("log_transaction", "ask_money", "budget_guard", "other")

QUESTION_RE = re.compile(
    r"[?؟]|\b(how much|how many|what|can i|could i|should i|do i|am i|will i|is it|where|when|which)\b"
    r"|\b(كام|قد ايه|قديه|ازاي|هل|ايه|فين|امتي|مين|اقدر|ينفع|يكفي|كفايه)\b"
)
MONEY_RE = re.compile(
    r"\b(budget|spen[dt]|money|afford|buy|cost|left|remaining|expenses?|income|salary|save|saving|"
    r"transport\w*|food|dining|groceries|rent|bills?|categor\w*|daily|per day|limit|surplus)\b"
    r"|صرف|مصروف|فلوس|ميزاني|مواصلات|اكل|ادخر|وفر|اشتري|ادفع|رصيد|باقي|متبقي|اقدر|مرتب|فاتوره|ايجار|فايض|يوميا|النهارده"
)
LOG_VERB_RE = re.compile(
    r"\b(spent|paid|bought|got|received|earned|lunch|dinner|breakfast|coffee|taxi|uber|rent)\b"
    r"|اشتريت|دفعت|صرفت|قبضت|استلمت|غدا|غداء|عشا|فطار|قهوه|تاكسي|اوبر"
)
INCOME_RE = re.compile(
    r"\b(salary|paycheck|payroll|income|bonus|freelance|refund|received|got paid|earned)\b"
    r"|قبضت|مرتب|راتب|استلمت|مكافاه|دخل|فريلانس"
)
AFFORD_RE = re.compile(r"\b(afford|can i (buy|spend|get)|should i (buy|spend|get))\b|اقدر اشتري|اقدر ادفع|ينفع اشتري|اشتري")
LAST_MONTH_RE = re.compile(r"last month|previous month|الشهر اللي فات|الشهر الماضي|الشهر السابق|الشهر اللى فات")
RECENT_RE = re.compile(r"\b(recent|latest)\b|\blast\s+(\d+|few|expenses?|transactions?|purchases?)\b|اخر\s+(مصروفات|عمليات|حاجه|\d+)|اخر")
SURPLUS_RE = re.compile(r"surplus|under budget|left in|saved|فايض|وفرت|لسه فيها")
DAILY_RE = re.compile(r"\b(per day|daily|a day|today)\b|يوميا|في اليوم|النهارده|كل يوم")
YESTERDAY_RE = re.compile(r"yesterday|امبارح|مبارح|اول امس")

EXPENSE_CATEGORIES = {
    "Dining": r"lunch|dinner|breakfast|coffee|restaurant|cafe|pizza|burger|sandwich|takeout|dining|food|غدا|غداء|عشا|عشاء|فطار|فطور|قهوه|اكل|مطعم|كافيه|ساندوتش|اكلات",
    "Groceries": r"grocer\w*|supermarket|market|hypermarket|vegetables|fruit|سوبر ?ماركت|خضار|فاكهه|بقاله|هايبر|بقالة",
    "Transportation": r"uber|taxi|careem|bus|metro|fuel|petrol|gas|transport\w*|train|مواصلات|تاكسي|اوبر|كريم|ميكروباص|بنزين|مترو|اتوبيس|توك توك|موتوسيكل",
    "Utilities": r"electric\w*|water|internet|wifi|phone|bill|utilit\w*|كهربا\w*|مياه|نت|انترنت|غاز|فاتوره|فواتير|رصيد",
    "Housing": r"rent|mortgage|housing|ايجار|سكن",
    "Health": r"doctor|pharmacy|medicine|dentist|gym|health|دكتور|صيدليه|دواء|علاج|كشف|جيم",
    "Entertainment": r"movie|cinema|netflix|game|spotify|concert|entertainment|سينما|فيلم|لعبه|نتفليكس|خروجه|كورة|ترفيه",
    "Shopping": r"clothes|shoes|amazon|mall|gift|shopping|ملابس|هدوم|جزمه|شراء|هديه|هدايا|شوبينج",
}
INCOME_SOURCES = {
    "Salary": r"salary|paycheck|payroll|مرتب|راتب",
    "Freelance": r"freelance|invoice|client|فريلانس|مشروع",
    "Gifts": r"gift|هديه",
    "Refunds": r"refund|استرداد|مرتجع",
}
_CAT_RE = {k: re.compile(v) for k, v in EXPENSE_CATEGORIES.items()}
_SRC_RE = {k: re.compile(v) for k, v in INCOME_SOURCES.items()}
CATEGORY_NAMES = list(EXPENSE_CATEGORIES) + ["Other"]


@dataclass
class Classification:
    intent: str
    confidence: float
    tier: str = "rules"
    reason: str | None = None  # set when a fixed escalation rule already decided


def category_of(text: str, kind: str = "expense") -> str | None:
    f = fold(text)
    table = _SRC_RE if kind == "income" else _CAT_RE
    for name, rx in table.items():
        if rx.search(f):
            return name
    return None


def classify_by_rules(text: str) -> Classification:
    """Cheapest first. Fixed escalation keywords win over everything."""
    f = fold(text)
    if escalation.is_delete_request(text):
        return Classification("other", 1.0, reason="delete_request")
    if escalation.is_abusive(text):
        return Classification("other", 1.0, reason="angry_or_abusive")
    if escalation.is_out_of_scope(text):
        return Classification("other", 0.95, reason="out_of_scope")

    amounts = extract_amounts(text)
    asks = bool(QUESTION_RE.search(f))
    money = bool(MONEY_RE.search(f))
    words = len(f.split())

    if asks and (money or amounts):
        return Classification("ask_money", 0.92)
    if asks:
        return Classification("other", 0.4)
    if len(amounts) == 1:
        if words <= 8:
            return Classification("log_transaction", 0.92 if (LOG_VERB_RE.search(f) or words <= 4) else 0.85)
        if words <= 15:
            return Classification("log_transaction", 0.72)
        return Classification("log_transaction", 0.5)
    if len(amounts) > 1:
        return Classification("log_transaction", 0.55)  # several numbers: ambiguous
    if money:
        return Classification("ask_money", 0.6)  # money talk, no clear question
    return Classification("other", 0.3)


# --------------------------------------------------------------------------- #
@dataclass
class ParsedTransaction:
    kind: str
    amount: float
    category: str | None
    note: str
    date: str | None  # None = today (decided by the tool, in the user's time zone)
    days_ago: int = 0


def parse_transaction(text: str) -> ParsedTransaction | None:
    amounts = extract_amounts(text)
    if len(amounts) != 1 or amounts[0] <= 0:
        return None
    f = fold(text)
    kind = "income" if INCOME_RE.search(f) else "expense"
    note = to_ascii_digits(re.sub(r"\s+", " ", text).strip())[:120]  # same note whichever digits were typed
    return ParsedTransaction(
        kind=kind, amount=amounts[0], category=category_of(text, kind), note=note, date=None,
        days_ago=1 if YESTERDAY_RE.search(f) else 0,
    )


# --------------------------------------------------------------------------- #
@dataclass
class PlannedCall:
    tool: str
    args: dict


def plan_tools(text: str, today: date) -> list[PlannedCall]:
    """Deterministic planner: the fallback when the small model's tool choice is unusable."""
    f = fold(text)
    amounts = extract_amounts(text)
    month = None
    if LAST_MONTH_RE.search(f):
        prev = (today.replace(day=1) - timedelta(days=1))
        month = prev.strftime("%Y-%m")
    calls: list[PlannedCall] = []
    cat = category_of(text)
    if amounts and AFFORD_RE.search(f):
        calls = [PlannedCall("get_spending_status", {}), PlannedCall("daily_limit", {})]
    elif RECENT_RE.search(f) and not SURPLUS_RE.search(f):
        calls = [PlannedCall("recent_expenses", {"limit": 5, **({"category": cat} if cat else {})})]
    elif SURPLUS_RE.search(f):
        calls = [PlannedCall("categories_with_surplus", {})]
    elif DAILY_RE.search(f) and not cat:
        calls = [PlannedCall("daily_limit", {})]
    else:
        calls = [PlannedCall("get_spending_status", {"month": month} if month else {})]
    return calls


# --------------------------------------------------------------------------- #
# Deterministic answers (also the safety net for the LLM's wording)
# --------------------------------------------------------------------------- #
AR_NAMES = {"Dining": "الأكل", "Groceries": "البقالة", "Transportation": "المواصلات", "Utilities": "الفواتير",
            "Housing": "السكن", "Health": "الصحة", "Entertainment": "الترفيه", "Shopping": "التسوق",
            "Other": "أخرى", "Salary": "المرتب", "Freelance": "الفريلانس", "Gifts": "الهدايا",
            "Refunds": "المرتجعات", "Investments": "الاستثمارات"}


def label(name: str, arabic: bool) -> str:
    return AR_NAMES.get(name, name) if arabic else name


def money(x: float, cur: str) -> str:
    s = f"{x:,.2f}".rstrip("0").rstrip(".")
    return f"{s} {cur}".strip()


def facts_from_results(results: dict[str, dict]) -> dict:
    return results


def compose_ask(text: str, results: dict[str, dict], currency: str) -> str:
    """Build the answer from tool results only. No model involved."""
    ar = is_arabic(text)
    f = fold(text)
    amounts = extract_amounts(text)
    st, dl, sp, rc = (results.get(k) for k in
                      ("get_spending_status", "daily_limit", "categories_with_surplus", "recent_expenses"))
    cur = currency or ""
    lines: list[str] = []

    if amounts and AFFORD_RE.search(f) and st is not None:
        want = amounts[0]
        b = st.get("budget")
        if not b:
            lines.append("مفيش ميزانية متسجلة، فمقدرش أحكم. " if ar else
                         "You have no budget set, so I can't judge affordability. ")
        else:
            rem = b["remaining"]
            if want <= rem:
                lines.append((f"أيوه، {money(want, cur)} داخلين في ميزانيتك. المتبقي {money(rem, cur)}، "
                              f"يعني هيفضل {money(rem - want, cur)} بعد الشراء.") if ar else
                             (f"Yes, {money(want, cur)} fits your budget. {money(rem, cur)} is left, "
                              f"so you would have {money(rem - want, cur)} after buying."))
            else:
                lines.append((f"لأ، {money(want, cur)} أكتر من المتبقي في ميزانيتك ({money(max(rem, 0), cur)}). "
                              f"هتتعدى الميزانية بـ {money(want - max(rem, 0), cur)}.") if ar else
                             (f"Not within budget: {money(want, cur)} is more than the {money(max(rem, 0), cur)} "
                              f"left. You would go over by {money(want - max(rem, 0), cur)}."))
        if dl and dl.get("has_budget"):
            lines.append((f"حدك اليومي دلوقتي {money(dl['daily_limit'], cur)}." if ar else
                          f"Your daily limit is {money(dl['daily_limit'], cur)}."))
    elif st is not None:
        cat = category_of(text)
        if cat:
            amt = next((c["amount"] for c in st["by_category"] if c["name"].lower() == cat.lower()), 0.0)
            lines.append((f"صرفت {money(amt, cur)} على {label(cat, True)} في {st['month']}." if ar else
                          f"You spent {money(amt, cur)} on {cat} in {st['month']}."))
        else:
            lines.append((f"في {st['month']} صرفت {money(st['expense'], cur)} ودخلك {money(st['income'], cur)}." if ar else
                          f"In {st['month']} you spent {money(st['expense'], cur)} and earned {money(st['income'], cur)}."))
        b = st.get("budget")
        if b:
            lines.append((f"استهلكت {b['percent_used']:g}% من الميزانية ({money(b['spent'], cur)} من {money(b['target'], cur)})." if ar else
                          f"You've used {b['percent_used']:g}% of your budget ({money(b['spent'], cur)} of {money(b['target'], cur)})."))
    elif dl is not None:
        if dl["has_budget"]:
            lines.append((f"تقدر تصرف {money(dl['daily_limit'], cur)} في اليوم لمدة {dl['days_left']} يوم." if ar else
                          f"You can spend {money(dl['daily_limit'], cur)} per day for {dl['days_left']} more days."))
        else:
            lines.append("مفيش ميزانية متسجلة." if ar else "You have no budget set.")
    elif sp is not None:
        if sp["categories"]:
            top = ", ".join(f"{label(c['name'], ar)} ({money(c['surplus'], cur)})" for c in sp["categories"][:3])
            lines.append(f"لسه فاضل في: {top}." if ar else f"Still under budget: {top}.")
        else:
            lines.append("مفيش فئات فيها فايض." if ar else "No category has money left.")
    elif rc is not None:
        if rc["items"]:
            rows = "; ".join(f"{i['date']} {label(i['category'], ar)} {money(i['amount'], cur)}" for i in rc["items"])
            lines.append(f"آخر مصروفاتك: {rows}." if ar else f"Your latest expenses: {rows}.")
        else:
            lines.append("مفيش مصروفات." if ar else "No expenses found.")
    return " ".join(lines).strip()


def numbers_in(text: str) -> set[str]:
    return {n.rstrip("0").rstrip(".") if "." in n else n
            for n in re.findall(r"\d+(?:\.\d+)?", fold(text).replace(",", ""))}


def collect_numbers(obj) -> set[str]:
    """Every number that appears in tool results (as normalised strings)."""
    out: set[str] = set()

    def walk(o):
        if isinstance(o, bool):
            return
        if isinstance(o, (int, float)):
            for v in (o, round(o, 1), round(o, 0)):
                out.update(numbers_in(f"{v:.2f}"))
                out.update(numbers_in(f"{v:g}"))
        elif isinstance(o, str):
            out.update(numbers_in(o))
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)
    walk(obj)
    return out


def answer_is_grounded(answer: str, allowed: set[str]) -> bool:
    """Reject answers with numbers that no tool returned (or the user gave)."""
    return numbers_in(answer) <= allowed
