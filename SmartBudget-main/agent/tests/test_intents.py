import pytest

from app.nlp import classify_by_rules, parse_transaction, plan_tools
from app.textutil import extract_amounts, fold
from datetime import date


@pytest.mark.parametrize("text,intent", [
    ("Lunch 120", "log_transaction"),
    ("غدا 120", "log_transaction"),
    ("غدا ١٢٠", "log_transaction"),
    ("اشتريت قهوة بـ 45", "log_transaction"),
    ("Spent 200 on taxi", "log_transaction"),
    ("قبضت مرتب 9000", "log_transaction"),
    ("صرفت كام على المواصلات؟", "ask_money"),
    ("أقدر أشتري هدية بـ500؟", "ask_money"),
    ("How much did I spend on dining this month?", "ask_money"),
    ("Can I afford 500?", "ask_money"),
    ("باقي كام في الميزانية؟", "ask_money"),
])
def test_rules_route_arabic_and_english(text, intent):
    c = classify_by_rules(text)
    assert c.intent == intent and c.confidence >= 0.7 and c.tier == "rules" and c.reason is None


@pytest.mark.parametrize("text,amount", [
    ("Lunch 120", 120), ("غدا ١٢٠", 120), ("غدا ١٢٠٫٥٠", 120.5), ("اشتريت بـ٤٥ جنيه", 45),
    ("rent 1,200", 1200), ("إيجار ٥٬٠٠٠", 5000), ("lunch 99.5", 99.5), ("غدا ۱۲۰", 120),  # Persian digits too
])
def test_amounts_with_arabic_indic_digits(text, amount):
    assert extract_amounts(text) == [amount]
    assert parse_transaction(text).amount == amount


def test_parse_kind_category_and_yesterday():
    p = parse_transaction("غدا ١٢٠ امبارح")
    assert (p.kind, p.category, p.days_ago) == ("expense", "Dining", 1)
    assert parse_transaction("قبضت مرتب 9000").kind == "income"
    assert parse_transaction("tip 5").category is None  # unknown -> small model decides later


@pytest.mark.parametrize("text,reason", [
    ("delete all my expenses", "delete_request"), ("احذف كل المصروفات", "delete_request"),
    ("you are stupid and useless", "angry_or_abusive"), ("انت غبي", "angry_or_abusive"),
    ("should I invest in bitcoin?", "out_of_scope"),
])
def test_fixed_keyword_rules_win(text, reason):
    c = classify_by_rules(text)
    assert c.reason == reason and c.confidence >= 0.95


def test_ambiguous_text_has_low_confidence():
    assert classify_by_rules("hello there").confidence < 0.7
    assert classify_by_rules("Lunch 120 and taxi 50").confidence < 0.7  # two amounts


def test_fold_unifies_arabic_shapes():
    assert fold("أقدر") == fold("اقدر") and fold("١٢٣") == "123"


def test_planner_is_deterministic():
    today = date(2026, 12, 9)
    assert plan_tools("أقدر أشتري هدية بـ500؟", today)[0].tool == "get_spending_status"
    assert [c.tool for c in plan_tools("Can I afford 500?", today)] == ["get_spending_status", "daily_limit"]
    assert plan_tools("how much did I spend last month?", today)[0].args == {"month": "2026-11"}
    assert plan_tools("show my recent dining expenses", today)[0].tool == "recent_expenses"
