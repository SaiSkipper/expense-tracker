"""Guess the category of a transaction from its description, and learn from the user's corrections.

"CAREEM RIDE 8812 AMMAN" → Transport, "Carrefour City Mall" → Groceries, "راتب شهر 11" → Salary.
A correction ("NOVA GYM" is Health, not Other) is remembered for the shop's name and used from then on.
"""

from __future__ import annotations

import re

from .models import Kind

RULES: list[tuple[str, str]] = [
    ("Salary", r"salary|payroll|wage|راتب|رواتب"),
    ("Freelance", r"upwork|fiverr|freelanc|payoneer|invoice payment|عمل حر"),
    ("Rent", r"\brent\b|landlord|إيجار|ايجار|أجار|اجار"),
    ("Groceries", r"carrefour|safeway|cozmo|sameh mall|supermarket|grocer|hypermarket|lulu|spinneys|"
                  r"بقالة|سوبرماركت|سوبر ماركت|كارفور|مخبز|bakery"),
    ("Restaurants & Cafés", r"restaurant|cafe|café|coffee|starbucks|costa|mcdonald|kfc|burger|pizza|shawarma|"
                            r"talabat|careem food|deliveroo|مطعم|قهوة|كافيه|شاورما|طلبات"),
    ("Transport", r"uber|careem|taxi|bolt|petrol|fuel|gas station|jopetrol|manaseer|total energies|parking|bus|"
                  r"بنزين|تكسي|تاكسي|كريم|مواصلات|محروقات"),
    ("Bills & Utilities", r"electric|jepco|idaco|water|miyahuna|yarmouk water|gas bill|كهرباء|مياه|فاتورة"),
    ("Phone & Internet", r"\bzain\b|orange|umniah|internet|mobile bill|زين|أورنج|اورنج|أمنية|امنية|انترنت"),
    ("Health", r"pharmac|hospital|clinic|doctor|dental|lab test|gym|صيدلية|مستشفى|عيادة|طبيب"),
    ("Education", r"course|udemy|coursera|universit|school|tuition|bookstore|books|جامعة|مدرسة|دورة"),
    ("Entertainment", r"netflix|spotify|shahid|anghami|cinema|playstation|steam|xbox|youtube|سينما"),
    ("Travel", r"airline|airways|royal jordanian|hotel|booking\.com|airbnb|flight|طيران|فندق"),
    ("Shopping", r"amazon|noon|shein|ikea|zara|h&m|\bmall\b|store|shop|متجر|مول"),
    ("Gifts & Donations", r"gift|donation|charity|zakat|هدية|تبرع|زكاة|صدقة"),
]
COMPILED = [(category, re.compile(pattern, re.I)) for category, pattern in RULES]
INCOME_CATEGORY_NAMES = {"Salary", "Freelance", "Other income"}
NOISE = re.compile(r"[\d#*/\\:.,_-]+|\b(pos|purchase|payment|card|visa|mastercard|debit|credit|ref|txn|"
                   r"trx|online|jo|amman|irbid|zarqa|aqaba|jor|jordan)\b", re.I)


def merchant_key(description: str) -> str:
    """The part of a description that names the shop: "POS 4411 CAREEM RIDE AMMAN 12/11" → "careem ride"."""
    words = NOISE.sub(" ", description.lower()).split()
    return " ".join(words[:2])


def guess_category(description: str, kind: Kind, learned: dict[str, str] | None = None) -> str:
    """The best category for a description. Corrections the user made win over the built-in rules."""
    key = merchant_key(description)
    if learned and key and key in learned:
        return learned[key]
    for category, pattern in COMPILED:
        if pattern.search(description):
            if (category in INCOME_CATEGORY_NAMES) == (kind is Kind.INCOME):
                return category
    return "Other income" if kind is Kind.INCOME else "Other"
