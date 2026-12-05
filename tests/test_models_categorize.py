from datetime import date
from decimal import Decimal

import pytest

from expense_tracker.categorize import guess_category, merchant_key
from expense_tracker.models import Kind, Transaction, format_money, parse_amount


@pytest.mark.parametrize("text, expected", [
    ("12.50", "12.50"),
    ("1,234.50", "1234.50"),
    ("1.234,50", "1234.50"),
    ("12,50", "12.50"),
    ("-12", "-12"),
    ("(12.00)", "-12.00"),
    ("12.00-", "-12.00"),
    ("JOD 5.000", "5.000"),
    ("٣٥٫٥", "35.5"),
    (7, "7"),
    (2.5, "2.5"),
])
def test_parse_amount(text, expected):
    assert parse_amount(text) == Decimal(expected)


@pytest.mark.parametrize("text", ["", "abc", "12..5"])
def test_parse_amount_rejects_bad_text(text):
    with pytest.raises(ValueError):
        parse_amount(text)


def test_format_money():
    assert format_money(Decimal("1234.5"), "JOD") == "1,234.50 JOD"
    assert format_money(Decimal("12.345"), "JOD") == "12.345 JOD"
    assert format_money(Decimal("-3"), "JOD", signed=True) == "-3.00 JOD"
    assert format_money(Decimal("3"), "JOD", signed=True) == "+3.00 JOD"
    assert format_money(None) == "–"


def test_transaction_rules():
    t = Transaction(date(2026, 12, 1), Decimal("4.5"), Kind.EXPENSE, "Groceries", "Bread")
    assert t.signed == Decimal("-4.5")
    assert t.copy(kind=Kind.INCOME).signed == Decimal("4.5")
    assert t.copy(amount=Decimal("1")).id == t.id
    with pytest.raises(ValueError):
        Transaction(date(2026, 12, 1), Decimal("0"), Kind.EXPENSE, "Groceries", "Nothing")


def test_kind_parse_accepts_words():
    assert Kind.parse("Income") is Kind.INCOME
    assert Kind.parse("expense") is Kind.EXPENSE


@pytest.mark.parametrize("description, category", [
    ("POS 4411 CAREEM RIDE AMMAN", "Transport"),
    ("Carrefour City Mall", "Groceries"),
    ("STARBUCKS ABDOUN", "Restaurants & Cafés"),
    ("JEPCO ELECTRICITY BILL", "Bills & Utilities"),
    ("NETFLIX.COM", "Entertainment"),
    ("فاتورة كهرباء", "Bills & Utilities"),
    ("صيدلية الشفاء", "Health"),
])
def test_guess_expense_category(description, category):
    assert guess_category(description, Kind.EXPENSE) == category


def test_guess_income_category():
    assert guess_category("SALARY NOVEMBER", Kind.INCOME) == "Salary"
    assert guess_category("راتب شهر 11", Kind.INCOME) == "Salary"
    assert guess_category("Transfer from Ali", Kind.INCOME) == "Other income"


def test_unknown_expense_is_other():
    assert guess_category("XQZ 1234", Kind.EXPENSE) == "Other"


def test_learned_category_wins():
    key = merchant_key("POS 99 NOVA GYM AMMAN")
    assert key == "nova gym"
    assert guess_category("NOVA GYM 12/11", Kind.EXPENSE, {key: "Sports"}) == "Sports"
