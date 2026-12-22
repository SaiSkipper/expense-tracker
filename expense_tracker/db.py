"""SQLite storage: transactions, monthly budgets, learned categories and settings.

Amounts are stored as whole thousandths (12.345 JOD → 12345), so totals are exact.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from .categorize import guess_category, merchant_key
from .models import Kind, Transaction, money

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    id           TEXT PRIMARY KEY,
    date         TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('expense', 'income')),
    amount_milli INTEGER NOT NULL CHECK (amount_milli > 0),
    category     TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    account      TEXT NOT NULL DEFAULT '',
    source       TEXT NOT NULL DEFAULT 'manual',
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS transactions_by_date ON transactions(date);
CREATE TABLE IF NOT EXISTS budgets (category TEXT PRIMARY KEY, amount_milli INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS learned (merchant TEXT PRIMARY KEY, category TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def to_milli(value: Decimal) -> int:
    return int(money(value) * 1000)


def from_milli(value: int) -> Decimal:
    amount = Decimal(value) / 1000
    return amount.quantize(Decimal("0.01") if value % 10 == 0 else Decimal("0.001"))


def month_range(year: int, month: int) -> tuple[date, date]:
    """First day of the month and first day of the next month."""
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1)
    return start, end


def previous_months(year: int, month: int, count: int) -> list[tuple[int, int]]:
    """The `count` months ending with year/month, oldest first."""
    months = []
    for _ in range(count):
        months.append((year, month))
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return months[::-1]


@dataclass(frozen=True)
class CategoryTotal:
    category: str
    spent: Decimal
    budget: Decimal | None
    count: int

    @property
    def left(self) -> Decimal | None:
        return None if self.budget is None else self.budget - self.spent

    @property
    def used(self) -> float | None:
        """0.5 when half the budget is spent, 1.2 when 20 % over."""
        return None if not self.budget else float(self.spent / self.budget)


@dataclass(frozen=True)
class MonthSummary:
    year: int
    month: int
    income: Decimal
    expenses: Decimal
    categories: list[CategoryTotal] = field(default_factory=list)  # expenses by category, biggest first
    income_categories: list[CategoryTotal] = field(default_factory=list)
    count: int = 0

    @property
    def balance(self) -> Decimal:
        return self.income - self.expenses

    @property
    def over_budget(self) -> list[CategoryTotal]:
        return [c for c in self.categories if c.budget is not None and c.spent > c.budget]


class Database:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self.conn:
            self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ transactions

    def add(self, transaction: Transaction) -> Transaction:
        with self.conn:
            self._insert(transaction)
        return transaction

    def _insert(self, t: Transaction) -> None:
        try:
            self.conn.execute(
                "INSERT INTO transactions (id, date, kind, amount_milli, category, description, account, source, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (t.id, t.date.isoformat(), t.kind.value, to_milli(t.amount), t.category, t.description, t.account,
                 t.source, _now()))
        except sqlite3.IntegrityError:
            raise ValueError(f"a transaction with ID {t.id} already exists") from None

    def add_many(self, transactions: list[Transaction], skip_duplicates: bool = True
                 ) -> tuple[list[Transaction], list[Transaction]]:
        """Add in one go. Returns (added, duplicates): a statement imported twice adds nothing the second time."""
        added, duplicates = self.split_duplicates(transactions) if skip_duplicates else (list(transactions), [])
        with self.conn:
            for transaction in added:
                self._insert(transaction)
        return added, duplicates

    def split_duplicates(self, transactions: list[Transaction]) -> tuple[list[Transaction], list[Transaction]]:
        """(new, already here). Two equal rows in one file are two purchases (two bus tickets on one day), so
        as many are taken for old ones as there are in the database, and no more."""
        known = Counter(fingerprint(t) for t in self.transactions())
        new, old = [], []
        for transaction in transactions:
            key = fingerprint(transaction)
            if known[key] > 0:
                known[key] -= 1
                old.append(transaction)
            else:
                new.append(transaction)
        return new, old

    def update(self, transaction: Transaction) -> None:
        """Save changes. A new category for a shop is remembered for its next transactions."""
        old = self.get(transaction.id)
        with self.conn:
            self.conn.execute(
                "UPDATE transactions SET date = ?, kind = ?, amount_milli = ?, category = ?, description = ?, "
                "account = ?, updated_at = ? WHERE id = ?",
                (transaction.date.isoformat(), transaction.kind.value, to_milli(transaction.amount),
                 transaction.category, transaction.description, transaction.account, _now(), transaction.id))
        if old.category != transaction.category:
            self.learn(transaction.description, transaction.category)

    def delete(self, transaction_id: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM transactions WHERE id = ?", (transaction_id,))

    def get(self, transaction_id: str) -> Transaction:
        row = self.conn.execute("SELECT * FROM transactions WHERE id = ?", (transaction_id,)).fetchone()
        if row is None:
            raise ValueError(f"There is no transaction with ID {transaction_id}")
        return _transaction(row)

    def transactions(self, start: date | None = None, end: date | None = None, category: str | None = None,
                     search: str = "", kind: Kind | None = None) -> list[Transaction]:
        """Newest first. `end` is not included, so (1 Dec, 1 Jan) is all of December."""
        where, values = [], []
        if start:
            where.append("date >= ?")
            values.append(start.isoformat())
        if end:
            where.append("date < ?")
            values.append(end.isoformat())
        if category:
            where.append("category = ?")
            values.append(category)
        if kind:
            where.append("kind = ?")
            values.append(kind.value)
        if search.strip():
            where.append(r"(description LIKE ? ESCAPE '\' OR category LIKE ? ESCAPE '\' OR account LIKE ? ESCAPE '\')")
            text = re.sub(r"([\\%_])", r"\\\1", search.strip())  # % and _ mean themselves, not "anything"
            values += [f"%{text}%"] * 3
        sql = "SELECT * FROM transactions" + (" WHERE " + " AND ".join(where) if where else "")
        rows = self.conn.execute(sql + " ORDER BY date DESC, rowid DESC", values).fetchall()
        return [_transaction(row) for row in rows]

    def month(self, year: int, month: int) -> list[Transaction]:
        return self.transactions(*month_range(year, month))

    def months_with_data(self) -> list[tuple[int, int]]:
        rows = self.conn.execute("SELECT DISTINCT substr(date, 1, 7) AS m FROM transactions ORDER BY m").fetchall()
        return [(int(r["m"][:4]), int(r["m"][5:7])) for r in rows]

    def categories_in_use(self) -> list[str]:
        return [r["category"] for r in self.conn.execute(
            "SELECT category FROM transactions GROUP BY category ORDER BY COUNT(*) DESC")]

    # ------------------------------------------------------------------ summaries

    def summary(self, year: int, month: int) -> MonthSummary:
        start, end = month_range(year, month)
        rows = self.conn.execute(
            "SELECT kind, category, SUM(amount_milli) AS total, COUNT(*) AS n FROM transactions "
            "WHERE date >= ? AND date < ? GROUP BY kind, category", (start.isoformat(), end.isoformat())).fetchall()
        budgets = self.budgets()
        spent = {r["category"]: (from_milli(r["total"]), r["n"]) for r in rows if r["kind"] == "expense"}
        earned = {r["category"]: (from_milli(r["total"]), r["n"]) for r in rows if r["kind"] == "income"}
        categories = [CategoryTotal(name, spent.get(name, (Decimal("0"), 0))[0], budgets.get(name),
                                    spent.get(name, (Decimal("0"), 0))[1])
                      for name in set(spent) | set(budgets)]
        categories.sort(key=lambda c: (-c.spent, c.category))
        income_categories = sorted((CategoryTotal(name, total, None, n) for name, (total, n) in earned.items()),
                                   key=lambda c: -c.spent)
        return MonthSummary(year, month, sum((c.spent for c in income_categories), Decimal("0")),
                            sum((c.spent for c in categories), Decimal("0")), categories, income_categories,
                            sum(r["n"] for r in rows))

    def trend(self, year: int, month: int, count: int = 6) -> list[MonthSummary]:
        return [self.summary(y, m) for y, m in previous_months(year, month, count)]

    # ------------------------------------------------------------------ budgets, learning, settings

    def budgets(self) -> dict[str, Decimal]:
        return {r["category"]: from_milli(r["amount_milli"]) for r in self.conn.execute("SELECT * FROM budgets")}

    def set_budget(self, category: str, amount: Decimal | None) -> None:
        with self.conn:
            if amount is None or amount <= 0:
                self.conn.execute("DELETE FROM budgets WHERE category = ?", (category,))
            else:
                self.conn.execute("INSERT INTO budgets (category, amount_milli) VALUES (?, ?) "
                                  "ON CONFLICT(category) DO UPDATE SET amount_milli = excluded.amount_milli",
                                  (category, to_milli(amount)))

    def learned(self) -> dict[str, str]:
        return {r["merchant"]: r["category"] for r in self.conn.execute("SELECT * FROM learned")}

    def learn(self, description: str, category: str) -> None:
        key = merchant_key(description)
        if key:
            with self.conn:
                self.conn.execute("INSERT INTO learned (merchant, category) VALUES (?, ?) "
                                  "ON CONFLICT(merchant) DO UPDATE SET category = excluded.category", (key, category))

    def guess_category(self, description: str, kind: Kind) -> str:
        return guess_category(description, kind, self.learned())

    def setting(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                              "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    @property
    def currency(self) -> str:
        return self.setting("currency", "JOD")


def fingerprint(t: Transaction) -> tuple:
    """Same day, direction, amount and description: the same transaction, e.g. from a statement imported twice."""
    return t.date, t.kind, money(t.amount), " ".join(t.description.lower().split())


def _transaction(row: sqlite3.Row) -> Transaction:
    return Transaction(date.fromisoformat(row["date"]), from_milli(row["amount_milli"]), Kind(row["kind"]),
                       row["category"], row["description"], row["account"], row["id"], row["source"])


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")
