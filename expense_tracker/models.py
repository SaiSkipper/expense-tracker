"""Transactions, categories and money."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum

from .numbers import parse_decimal


class Kind(str, Enum):
    EXPENSE = "expense"
    INCOME = "income"

    @property
    def label(self) -> str:
        return "Expense" if self is Kind.EXPENSE else "Income"

    @classmethod
    def parse(cls, text: str) -> Kind:
        word = str(text or "").strip().lower()
        if word in ("expense", "expenses", "out", "spent", "debit", "dr", "db", "d", "withdrawal", "-", "مصروف",
                    "مصاريف", "مدين", "سحب"):
            return cls.EXPENSE
        if word in ("income", "in", "earned", "credit", "cr", "c", "deposit", "+", "دخل", "دائن", "إيداع", "ايداع"):
            return cls.INCOME
        raise ValueError(f"type {text!r} must be Expense or Income")


# name → colour; the order is the order of the lists in the app
EXPENSE_CATEGORIES = {
    "Groceries": "#16a34a", "Restaurants & Cafés": "#f97316", "Transport": "#2563eb", "Rent": "#7c3aed",
    "Bills & Utilities": "#0891b2", "Phone & Internet": "#0d9488", "Shopping": "#db2777", "Health": "#dc2626",
    "Education": "#4f46e5", "Entertainment": "#ca8a04", "Travel": "#0284c7", "Gifts & Donations": "#be185d",
    "Other": "#6b7280",
}
INCOME_CATEGORIES = {"Salary": "#15803d", "Freelance": "#0f766e", "Other income": "#65a30d"}
ACCOUNTS = ["Cash", "Card", "Bank transfer", "Wallet"]


def category_color(name: str) -> str:
    return EXPENSE_CATEGORIES.get(name) or INCOME_CATEGORIES.get(name) or _color_from_name(name)


def _color_from_name(name: str) -> str:
    """A stable colour for a category the user made up."""
    palette = ["#9333ea", "#c2410c", "#0369a1", "#4d7c0f", "#a21caf", "#b91c1c", "#0e7490", "#854d0e"]
    return palette[sum(map(ord, name)) % len(palette)]


def new_id() -> str:
    return uuid.uuid4().hex[:10]


def clean(text: str) -> str:
    """One line of plain text: Excel refuses control characters, and some bank files contain them."""
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", text).split())


@dataclass
class Transaction:
    date: date
    amount: Decimal  # always positive; kind says which way the money went
    kind: Kind = Kind.EXPENSE
    category: str = "Other"
    description: str = ""
    account: str = ""
    id: str = field(default_factory=new_id)
    source: str = "manual"  # manual, import, sheet, demo

    def __post_init__(self) -> None:
        if not self.amount.is_finite() or self.amount >= MAX_AMOUNT:
            raise ValueError("the amount is too large")
        if money(self.amount) <= 0:
            raise ValueError("the amount must be more than 0")
        self.description, self.account = clean(self.description), clean(self.account)
        self.category = clean(self.category) or ("Other" if self.kind is Kind.EXPENSE else "Other income")

    @property
    def signed(self) -> Decimal:
        return self.amount if self.kind is Kind.INCOME else -self.amount

    def copy(self, **changes: object) -> Transaction:
        return replace(self, **changes)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- money

THREE_DECIMALS = {"JOD", "KWD", "BHD", "OMR", "TND", "LYD", "IQD"}
SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£"}
DEBIT_MARK = re.compile(r"\d\s*(dr|db|debit)\.?\s*$", re.I)  # "12.50 DR": money out
MAX_AMOUNT = Decimal(10) ** 12


def money(value: Decimal) -> Decimal:
    """Round to thousandths (fils), half up, as stored."""
    return value.quantize(Decimal("0.001"), ROUND_HALF_UP)


def format_money(value: Decimal | None, currency: str = "", signed: bool = False) -> str:
    """1234.5 → "1,234.50 JOD"; three decimals only when they matter (12.345 JOD)."""
    if value is None:
        return "–"
    places = 3 if currency in THREE_DECIMALS and value != value.quantize(Decimal("0.01")) else 2
    sign = "+" if signed and value > 0 else "-" if value < 0 else ""
    number = f"{abs(value):,.{places}f}"
    if currency in SYMBOLS:
        return f"{sign}{SYMBOLS[currency]}{number}"
    return f"{sign}{number} {currency}".strip()


def parse_amount(text: object, decimal_comma: bool = False) -> Decimal:
    """Amounts as banks write them: "1,234.50", "-12", "(12.00)", "12.00-", "JOD -5.000", "12.50 DR", "٣٥٫٥".

    Returns a signed Decimal: negative for money going out when the text says so. `decimal_comma` says how to
    read 1,250 and 1.250, which alone can mean either (see numbers.uses_decimal_comma).
    """
    if isinstance(text, float):
        text = f"{text:.6f}" if abs(text) < 1e15 else str(text)  # Excel keeps 39.99 as 39.989999999999995
    value = parse_decimal(text, "amount", decimal_comma)
    if isinstance(text, str) and value > 0 and DEBIT_MARK.search(text):
        value = -value
    return value
