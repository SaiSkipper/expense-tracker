"""Transactions, categories and money."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import Enum


class Kind(str, Enum):
    EXPENSE = "expense"
    INCOME = "income"

    @property
    def label(self) -> str:
        return "Expense" if self is Kind.EXPENSE else "Income"

    @classmethod
    def parse(cls, text: str) -> Kind:
        word = str(text or "").strip().lower()
        if word in ("expense", "expenses", "out", "spent", "debit", "-", "مصروف", "مصاريف"):
            return cls.EXPENSE
        if word in ("income", "in", "earned", "credit", "+", "دخل"):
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
        if self.amount <= 0:
            raise ValueError("the amount must be more than 0")
        self.description = " ".join(self.description.split())
        self.category = self.category.strip() or ("Other" if self.kind is Kind.EXPENSE else "Other income")

    @property
    def signed(self) -> Decimal:
        return self.amount if self.kind is Kind.INCOME else -self.amount

    def copy(self, **changes: object) -> Transaction:
        return replace(self, **changes)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- money

THREE_DECIMALS = {"JOD", "KWD", "BHD", "OMR", "TND", "LYD", "IQD"}
SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£"}
CURRENCY_WORDS = re.compile(r"[A-Za-z]{2,3}\b|[$€£]|د\.ا|دينار|JD", re.I)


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


def parse_amount(text: object) -> Decimal:
    """Amounts as banks write them: "1,234.50", "-12", "(12.00)", "12.00-", "JOD 5.000", "٣٥٫٥".

    Returns a signed Decimal: negative for money going out when the text says so.
    """
    if isinstance(text, (int, float, Decimal)) and not isinstance(text, bool):
        return Decimal(str(text))
    raw = str(text or "").strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬", "0123456789.,"))
    if not raw:
        raise ValueError("the amount is empty")
    negative = raw.startswith("-") or raw.endswith("-") or (raw.startswith("(") and raw.endswith(")"))
    number = CURRENCY_WORDS.sub("", raw).strip("()-+  ")
    number = number.replace(" ", "").replace(" ", "")
    if "," in number and "." in number:
        number = number.replace(",", "") if number.rfind(".") > number.rfind(",") else \
            number.replace(".", "").replace(",", ".")
    elif number.count(",") == 1 and len(number.split(",")[1]) in (1, 2):
        number = number.replace(",", ".")  # European decimal comma: "12,50"
    else:
        number = number.replace(",", "")
    try:
        value = Decimal(number)
    except InvalidOperation:
        raise ValueError(f"amount {text!r} is not a number") from None
    return -value if negative else value
