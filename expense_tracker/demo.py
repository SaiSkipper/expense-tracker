"""Believable example data: a few months of spending in Amman, with budgets, to try the app with."""

from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal

from .db import Database, previous_months
from .models import Kind, Transaction

# (category, description, typical amount, times per month, account)
HABITS = [
    ("Groceries", "Carrefour City Mall", 40, 4, "Card"),
    ("Groceries", "Bakery Al Quds", 3, 6, "Cash"),
    ("Restaurants & Cafés", "Starbucks Abdali", 5, 5, "Card"),
    ("Restaurants & Cafés", "Talabat order", 9, 4, "Card"),
    ("Restaurants & Cafés", "Shawarma Reem", 3.5, 3, "Cash"),
    ("Transport", "Careem ride", 3.5, 7, "Card"),
    ("Transport", "Jopetrol station", 22, 2, "Card"),
    ("Bills & Utilities", "JEPCO electricity bill", 28, 1, "Bank transfer"),
    ("Bills & Utilities", "Miyahuna water bill", 8, 1, "Bank transfer"),
    ("Phone & Internet", "Zain mobile bill", 15, 1, "Bank transfer"),
    ("Phone & Internet", "Orange home internet", 22, 1, "Bank transfer"),
    ("Entertainment", "Netflix", 7.99, 1, "Card"),
    ("Entertainment", "Cinema City", 12, 1, "Card"),
    ("Health", "Pharmacy One", 11, 1, "Cash"),
    ("Shopping", "Amazon order", 35, 1, "Card"),
    ("Education", "Udemy course", 9.99, 0.5, "Card"),
]
BUDGETS = {"Groceries": 180, "Restaurants & Cafés": 80, "Transport": 70, "Bills & Utilities": 45,
           "Phone & Internet": 40, "Entertainment": 25, "Shopping": 50}


def fill_demo(db: Database, today: date | None = None, months: int = 4, seed: int = 11) -> int:
    """Add `months` months of example transactions ending today, and budgets. Returns how many were added."""
    today = today or date.today()
    rng = random.Random(seed)
    added = []
    for year, month in previous_months(today.year, today.month, months):
        last_day = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day
        if (year, month) == (today.year, today.month):
            last_day = today.day

        def day(wanted: int) -> date:
            return date(year, month, min(wanted, last_day))  # noqa: B023 - called right away, inside this loop

        added.append(Transaction(day(1), Decimal("950.000"), Kind.INCOME, "Salary", "Salary - Bright Pixel Studio",
                                 "Bank transfer", source="demo"))
        added.append(Transaction(day(2), Decimal("300.000"), Kind.EXPENSE, "Rent", "Rent transfer",
                                 "Bank transfer", source="demo"))
        if rng.random() < 0.6:
            added.append(Transaction(day(rng.randint(8, 20)), Decimal(rng.choice(["120", "180", "240"])),
                                     Kind.INCOME, "Freelance", "Upwork payment", "Bank transfer", source="demo"))
        for category, description, amount, per_month, account in HABITS:
            times = int(per_month) + (1 if rng.random() < per_month % 1 else 0)
            for _ in range(times):
                when = rng.randint(1, last_day)
                if when > last_day:
                    continue
                value = Decimal(str(round(amount * rng.uniform(0.75, 1.3), 2)))
                added.append(Transaction(day(when), value, Kind.EXPENSE, category, description, account,
                                         source="demo"))
    db.add_many(added, skip_duplicates=False)
    for category, amount in BUDGETS.items():
        db.set_budget(category, Decimal(amount))
    return len(added)
