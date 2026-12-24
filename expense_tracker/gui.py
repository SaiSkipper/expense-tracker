"""Desktop app for Expense Tracker, built with Tkinter.

Start it with:  expense-tracker-app   or   python -m expense_tracker.gui
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import tkinter as tk
import traceback
import webbrowser
from calendar import month_name
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .cli import DATABASE_FILE, KEY_FILE_NAME
from .db import Database, MonthSummary, month_range
from .demo import fill_demo
from .importer import ImportResult, import_file, parse_date
from .models import (
    ACCOUNTS,
    EXPENSE_CATEGORIES,
    INCOME_CATEGORIES,
    Kind,
    Transaction,
    category_color,
    format_money,
    parse_amount,
)
from .report import excel_report

COLORS = {"bg": "#f3f4f6", "card": "#ffffff", "border": "#e5e7eb", "text": "#111827", "muted": "#6b7280",
          "accent": "#2563eb", "good": "#16a34a", "bad": "#dc2626", "warn": "#d97706", "track": "#eef0f3",
          "banner": "#fef3c7", "income": "#16a34a", "spent": "#ef4444"}
FONT = ("Segoe UI", 10)
FONT_SMALL = ("Segoe UI", 9)
FONT_BOLD = ("Segoe UI Semibold", 10)
FONT_TITLE = ("Segoe UI Semibold", 16)
FONT_BIG = ("Segoe UI Semibold", 20)
CURRENCIES = ["JOD", "USD", "EUR", "GBP", "SAR", "AED", "EGP", "KWD", "QAR", "TRY"]

SHEETS_STEPS = [
    ("Create a Google Cloud project and turn on the Google Sheets API",
     "https://console.cloud.google.com/apis/library/sheets.googleapis.com"),
    ("Create a service account, then Keys → Add key → JSON, and download the key file",
     "https://console.cloud.google.com/iam-admin/serviceaccounts"),
    ("Choose the key file below", ""),
    ("Create a Google Sheet, press Share, add the service account's address as Editor, and paste the sheet's link",
     "https://sheets.new"),
]


def run_in_background(widget: tk.Misc, work: Callable[[], object], done: Callable[[object, Exception | None], None]
                      ) -> None:
    """Run slow network work in a thread so the window does not freeze; call done() back on the Tk thread."""
    box: dict[str, object] = {}

    def target() -> None:
        try:
            box["result"] = work()
        except Exception as error:  # reported to the user by done()
            box["error"] = error

    thread = threading.Thread(target=target, daemon=True)
    thread.start()

    def check() -> None:
        if thread.is_alive():
            widget.after(100, check)
        else:
            done(box.get("result"), box.get("error"))  # type: ignore[arg-type]

    widget.after(100, check)


def budget_color(used: float | None) -> str:
    if used is None:
        return "#9ca3af"
    return COLORS["bad"] if used > 1 else COLORS["warn"] if used >= 0.8 else COLORS["good"]


def shift_month(year: int, month: int, step: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + step
    return index // 12, index % 12 + 1


# --------------------------------------------------------------------------- charts

class CategoryBars(tk.Canvas):
    """Spending per category, each with its budget as a progress bar. Click a category to filter the list."""

    ROW = 40

    def __init__(self, master: tk.Misc, on_click: Callable[[str], None]) -> None:
        super().__init__(master, bg=COLORS["card"], highlightthickness=0)
        self.on_click = on_click
        self.summary: MonthSummary | None = None
        self.currency = ""
        self.selected = ""
        self.bind("<Configure>", lambda _e: self.draw())
        self.bind("<Button-1>", self.click)
        self.bind("<MouseWheel>", lambda e: self.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.bind("<Button-4>", lambda _e: self.yview_scroll(-1, "units"))  # Linux
        self.bind("<Button-5>", lambda _e: self.yview_scroll(1, "units"))

    def show(self, summary: MonthSummary, currency: str, selected: str = "") -> None:
        self.summary, self.currency, self.selected = summary, currency, selected
        self.draw()

    def draw(self) -> None:
        self.delete("all")
        width = max(self.winfo_width(), 200)
        rows = [c for c in self.summary.categories if c.spent or c.budget] if self.summary else []
        if not rows:
            self.create_text(width / 2, 40, text="No spending this month yet", fill=COLORS["muted"], font=FONT)
            return
        for index, total in enumerate(rows):
            top = 6 + index * self.ROW
            if total.category == self.selected:
                self.create_rectangle(0, top - 4, width, top + self.ROW - 8, fill="#eff6ff", outline="")
            self.create_oval(4, top + 4, 14, top + 14, fill=category_color(total.category), outline="")
            self.create_text(22, top + 9, text=total.category, anchor="w", font=FONT_BOLD, fill=COLORS["text"])
            over = total.used is not None and total.used > 1
            right = format_money(total.spent, self.currency)
            if total.budget is not None:
                right += f"  of {format_money(total.budget, self.currency)}"
            if over:
                right += f"  ·  {format_money(-total.left, self.currency)} over"  # type: ignore[operator]
            self.create_text(width - 6, top + 9, text=right, anchor="e", font=FONT_SMALL,
                             fill=COLORS["bad" if over else "muted"])
            bar_top, bar_left, bar_right = top + 22, 22, width - 6
            self.create_rectangle(bar_left, bar_top, bar_right, bar_top + 8, fill=COLORS["track"], outline="")
            if total.budget:
                share = min(float(total.spent / total.budget), 1.0)
                color = budget_color(total.used)
            else:
                biggest = max(c.spent for c in rows) or Decimal("1")
                share, color = float(total.spent / biggest), category_color(total.category)
            if share > 0:
                self.create_rectangle(bar_left, bar_top, bar_left + (bar_right - bar_left) * share, bar_top + 8,
                                      fill=color, outline="")
        self.configure(scrollregion=(0, 0, width, 6 + len(rows) * self.ROW))
        if len(rows) * self.ROW < self.winfo_height():
            self.yview_moveto(0)  # everything fits: no scrolling left over from a longer month
        self.rows = rows

    def click(self, event: tk.Event) -> None:
        rows = getattr(self, "rows", [])
        index = int((self.canvasy(event.y) - 2) // self.ROW)
        if 0 <= index < len(rows):
            name = rows[index].category
            self.on_click("" if name == self.selected else name)


class MonthsChart(tk.Canvas):
    """Income and spending of the last six months, side by side."""

    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master, bg=COLORS["card"], highlightthickness=0, height=170)
        self.months: list[MonthSummary] = []
        self.current = (0, 0)
        self.bind("<Configure>", lambda _e: self.draw())

    def show(self, months: list[MonthSummary], current: tuple[int, int]) -> None:
        self.months, self.current = months, current
        self.draw()

    def draw(self) -> None:
        self.delete("all")
        if not self.months:
            return
        width, height = max(self.winfo_width(), 200), max(self.winfo_height(), 120)
        top, bottom = 22, height - 22
        biggest = max(max(m.income, m.expenses) for m in self.months) or Decimal("1")
        slot = (width - 10) / len(self.months)
        self.create_rectangle(8, 4, 18, 14, fill=COLORS["income"], outline="")
        self.create_text(22, 9, text="Income", anchor="w", font=FONT_SMALL, fill=COLORS["muted"])
        self.create_rectangle(80, 4, 90, 14, fill=COLORS["spent"], outline="")
        self.create_text(94, 9, text="Spent", anchor="w", font=FONT_SMALL, fill=COLORS["muted"])
        for index, month in enumerate(self.months):
            x = 10 + slot * index + slot / 2
            bar = min(slot * 0.28, 22)
            for offset, value, color in ((-bar, month.income, COLORS["income"]), (0, month.expenses, COLORS["spent"])):
                h = float(value / biggest) * (bottom - top)
                self.create_rectangle(x + offset, bottom - h, x + offset + bar, bottom, fill=color, outline="")
            bold = (month.year, month.month) == self.current
            self.create_text(x, bottom + 4, text=month_name[month.month][:3], anchor="n",
                             font=FONT_BOLD if bold else FONT_SMALL, fill=COLORS["text" if bold else "muted"])
        self.create_line(8, bottom, width - 4, bottom, fill=COLORS["border"])


# --------------------------------------------------------------------------- dialogs

class Dialog(tk.Toplevel):
    def __init__(self, app: App, title: str) -> None:
        super().__init__(app.root)
        self.app = app
        self.title(title)
        self.configure(bg=COLORS["bg"], padx=22, pady=18)
        self.transient(app.root)
        self.resizable(False, False)
        self.columnconfigure(1, weight=1)

    def label(self, row: int, text: str) -> None:
        ttk.Label(self, text=text).grid(row=row, column=0, sticky="w", pady=4, padx=(0, 12))


class TransactionDialog(Dialog):
    """Add or edit one transaction. The category follows the description until you choose one yourself."""

    def __init__(self, app: App, transaction: Transaction | None = None) -> None:
        super().__init__(app, "Edit transaction" if transaction else "Add a transaction")
        self.transaction = transaction
        self.category_chosen = transaction is not None
        self.kind = tk.StringVar(value=(transaction.kind if transaction else Kind.EXPENSE).value)
        kinds = ttk.Frame(self)
        kinds.grid(row=0, column=1, sticky="w", pady=(0, 6))
        for kind in Kind:
            ttk.Radiobutton(kinds, text=kind.label, value=kind.value, variable=self.kind,
                            command=self.kind_changed).pack(side="left", padx=(0, 14))
        self.label(1, "Amount")
        self.amount = ttk.Entry(self, width=16, font=("Segoe UI", 12))
        self.amount.grid(row=1, column=1, sticky="w")
        self.label(2, "Description")
        self.description = ttk.Entry(self, width=40)
        self.description.grid(row=2, column=1, sticky="ew")
        self.description.bind("<KeyRelease>", lambda _e: self.suggest_category())
        self.label(3, "Category")
        self.category = ttk.Combobox(self, width=28)
        self.category.grid(row=3, column=1, sticky="w")
        self.category.bind("<<ComboboxSelected>>", lambda _e: setattr(self, "category_chosen", True))
        self.category.bind("<KeyRelease>", lambda _e: setattr(self, "category_chosen", True))
        self.label(4, "Date")
        self.when = ttk.Entry(self, width=16)
        self.when.grid(row=4, column=1, sticky="w")
        self.label(5, "Paid with")
        self.account = ttk.Combobox(self, width=20, values=ACCOUNTS)
        self.account.grid(row=5, column=1, sticky="w")
        self.error = ttk.Label(self, style="Error.TLabel")
        self.error.grid(row=6, column=0, columnspan=2, sticky="w", pady=(6, 0))

        buttons = ttk.Frame(self)
        buttons.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(buttons, text="Save", style="Accent.TButton", command=self.save).pack(side="right", padx=8)
        if transaction:
            ttk.Button(buttons, text="Delete", command=self.delete).pack(side="left")
        else:
            ttk.Button(buttons, text="Save and add another", command=lambda: self.save(another=True)).pack(
                side="right")

        if transaction:
            self.amount.insert(0, f"{transaction.amount}")
            self.description.insert(0, transaction.description)
            self.category.set(transaction.category)
            self.when.insert(0, transaction.date.isoformat())
            self.account.set(transaction.account)
        else:
            year, month = app.month
            today = date.today()
            default = today if (today.year, today.month) == (year, month) else month_range(year, month)[0]
            self.when.insert(0, default.isoformat())
            self.account.set("Card")
        self.kind_changed()
        self.bind("<Return>", lambda _e: self.save())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.amount.focus_set()
        self.grab_set()

    def selected_kind(self) -> Kind:
        return Kind(self.kind.get())

    def kind_changed(self) -> None:
        names = list(INCOME_CATEGORIES if self.selected_kind() is Kind.INCOME else EXPENSE_CATEGORIES)
        own = [c for c in self.app.db.categories_in_use() if c not in EXPENSE_CATEGORIES and c not in INCOME_CATEGORIES]
        self.category.configure(values=names + own)
        if not self.category_chosen or self.category.get() not in names + own:
            self.category_chosen = False
            self.suggest_category()

    def suggest_category(self) -> None:
        if not self.category_chosen:
            self.category.set(self.app.db.guess_category(self.description.get(), self.selected_kind()))

    def read(self) -> Transaction:
        try:
            amount = abs(parse_amount(self.amount.get()))
        except ValueError:
            raise ValueError("Enter the amount, e.g. 12.50") from None
        if amount == 0:
            raise ValueError("The amount must be more than 0")
        when = parse_date(self.when.get()) if self.when.get().strip() else date.today()
        values = dict(date=when, amount=amount, kind=self.selected_kind(), category=self.category.get().strip(),
                      description=self.description.get().strip() or self.category.get().strip(),
                      account=self.account.get().strip())
        if self.transaction:
            return self.transaction.copy(**values)
        return Transaction(**values)  # type: ignore[arg-type]

    def save(self, another: bool = False) -> None:
        try:
            transaction = self.read()
        except ValueError as error:
            self.error.configure(text=str(error))
            return
        if self.transaction:
            self.app.db.update(transaction)
        else:
            self.app.db.add(transaction)
        self.app.show_month(transaction.date.year, transaction.date.month)
        self.app.status.set(f"Saved {transaction.description}, {format_money(transaction.amount, self.app.currency)}.")
        if another:
            for entry in (self.amount, self.description):
                entry.delete(0, "end")
            self.category_chosen = False
            self.suggest_category()
            self.error.configure(text="")
            self.amount.focus_set()
        else:
            self.destroy()

    def delete(self) -> None:
        if self.transaction and messagebox.askyesno("Delete", f"Delete {self.transaction.description}?",
                                                    parent=self):
            self.app.db.delete(self.transaction.id)
            self.destroy()
            self.app.refresh()


class ImportDialog(Dialog):
    """Shows what will be imported (and what was already imported) before saving anything."""

    def __init__(self, app: App, path: Path, result: ImportResult) -> None:
        super().__init__(app, f"Import {path.name}")
        self.resizable(True, True)
        self.result = result
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        fresh, _old = app.db.split_duplicates(result.transactions)
        self.fresh = fresh
        currency = app.currency
        ttk.Label(self, style="Bold.TLabel", text=(
            f"{len(result.transactions)} transactions found: spent {format_money(result.total_spent, currency)}, "
            f"received {format_money(result.total_received, currency)}")).grid(row=0, column=0, sticky="w")
        details = [*result.notes]
        if len(fresh) < len(result.transactions):
            details.append(f"{len(result.transactions) - len(fresh)} were imported before and are skipped (grey)")
        details += [f"Row {row}: {reason}" for row, reason in result.issues[:8]]
        if len(result.issues) > 8:
            details.append(f"…and {len(result.issues) - 8} more rows that could not be read")
        ttk.Label(self, style="Muted.TLabel", text="\n".join(details), justify="left").grid(
            row=1, column=0, sticky="w", pady=(2, 8))
        frame = ttk.Frame(self)
        frame.grid(row=2, column=0, sticky="nsew")
        tree = ttk.Treeview(frame, columns=("Date", "Description", "Category", "Amount"), show="headings", height=14)
        for name, width, anchor in (("Date", 95, "w"), ("Description", 330, "w"), ("Category", 160, "w"),
                                    ("Amount", 120, "e")):
            tree.heading(name, text=name)
            tree.column(name, width=width, anchor=anchor)
        tree.tag_configure("old", foreground="#9ca3af")
        tree.tag_configure("income", foreground=COLORS["good"])
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        fresh_ids = {t.id for t in fresh}
        for t in result.transactions:
            tag = "old" if t.id not in fresh_ids else "income" if t.kind is Kind.INCOME else ""
            tree.insert("", "end", values=(t.date.isoformat(), t.description, t.category,
                                           format_money(t.signed, currency, signed=True)), tags=(tag,))
        buttons = ttk.Frame(self)
        buttons.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right")
        button = ttk.Button(buttons, text=f"Import {len(fresh)} transaction{'s' if len(fresh) != 1 else ''}",
                            style="Accent.TButton", command=self.save)
        button.pack(side="right", padx=8)
        if not fresh:
            button.state(["disabled"])
        self.grab_set()

    def save(self) -> None:
        added, _duplicates = self.app.db.add_many(self.fresh, skip_duplicates=False)  # sorted out above
        self.destroy()
        if added:
            newest = max(t.date for t in added)
            self.app.show_month(newest.year, newest.month)
        self.app.status.set(f"Imported {len(added)} transactions.")


class BudgetsDialog(Dialog):
    def __init__(self, app: App) -> None:
        super().__init__(app, "Monthly budgets")
        budgets = app.db.budgets()
        summary = app.db.summary(*app.month)
        spent = {c.category: c.spent for c in summary.categories}
        ttk.Label(self, text="How much may each category cost per month? Leave empty for no budget.",
                  style="Muted.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        self.entries: dict[str, ttk.Entry] = {}
        names = list(EXPENSE_CATEGORIES) + [c for c in budgets if c not in EXPENSE_CATEGORIES]
        for row, name in enumerate(names, start=1):
            ttk.Label(self, text=name).grid(row=row, column=0, sticky="w", pady=2, padx=(0, 12))
            entry = ttk.Entry(self, width=12)
            if name in budgets:
                entry.insert(0, f"{budgets[name]:g}")
            entry.grid(row=row, column=1, sticky="w")
            ttk.Label(self, style="Muted.TLabel", text=f"spent {format_money(spent.get(name, Decimal('0')), app.currency)}"
                      f" in {month_name[app.month[1]]}").grid(row=row, column=2, sticky="w", padx=(10, 0))
            self.entries[name] = entry
        bottom = len(names) + 1
        ttk.Label(self, text="Currency").grid(row=bottom, column=0, sticky="w", pady=(12, 0))
        self.currency = ttk.Combobox(self, width=8, values=CURRENCIES)
        self.currency.set(app.currency)
        self.currency.grid(row=bottom, column=1, sticky="w", pady=(12, 0))
        self.error = ttk.Label(self, style="Error.TLabel")
        self.error.grid(row=bottom + 1, column=0, columnspan=3, sticky="w", pady=(6, 0))
        buttons = ttk.Frame(self)
        buttons.grid(row=bottom + 2, column=0, columnspan=3, sticky="e", pady=(8, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(buttons, text="Save", style="Accent.TButton", command=self.save).pack(side="right", padx=8)
        self.grab_set()

    def save(self) -> None:
        values: dict[str, Decimal | None] = {}
        for name, entry in self.entries.items():
            text = entry.get().strip()
            try:
                values[name] = abs(parse_amount(text)) if text else None
            except ValueError:
                self.error.configure(text=f"{name}: {text!r} is not an amount")
                return
        currency = self.currency.get().strip().upper()
        if not currency.isalpha() or len(currency) != 3:
            self.error.configure(text="Currency: a three-letter code such as JOD or USD")
            return
        for name, amount in values.items():
            self.app.db.set_budget(name, amount)
        self.app.db.set_setting("currency", currency)
        self.destroy()
        self.app.refresh()


class SheetsDialog(Dialog):
    """Connect a Google Sheet step by step, test it and sync."""

    def __init__(self, app: App) -> None:
        super().__init__(app, "Google Sheets")
        db = app.db
        self.key_path = db.setting("google_key")
        ttk.Label(self, text="Sync with Google Sheets", style="Title.TLabel").grid(row=0, column=0, columnspan=2,
                                                                                  sticky="w")
        ttk.Label(self, style="Muted.TLabel", wraplength=600, justify="left", text=(
            "Add expenses from your phone in the sheet, and see your summary there. Sync brings both sides "
            "together: rows added or changed in the sheet come into the app, and the app's changes go to the sheet."
        )).grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 10))
        steps = ttk.Frame(self, style="Card.TFrame", padding=(14, 10))
        steps.grid(row=2, column=0, columnspan=2, sticky="ew")
        for index, (text, link) in enumerate(SHEETS_STEPS, start=1):
            ttk.Label(steps, text=f"{index}.", style="CardBold.TLabel").grid(row=index, column=0, sticky="nw")
            ttk.Label(steps, text=text, style="Card.TLabel", wraplength=470, justify="left").grid(
                row=index, column=1, sticky="w", padx=(4, 8), pady=2)
            if link:
                opener = ttk.Label(steps, text="Open ↗", style="Link.TLabel", cursor="hand2")
                opener.grid(row=index, column=2, sticky="ne")
                opener.bind("<Button-1>", lambda _e, url=link: webbrowser.open(url))

        ttk.Label(self, text="Key file").grid(row=3, column=0, sticky="w", pady=(12, 2), padx=(0, 10))
        key_row = ttk.Frame(self)
        key_row.grid(row=3, column=1, sticky="ew", pady=(12, 2))
        self.key_label = ttk.Label(key_row, style="Muted.TLabel", text="not chosen")
        self.key_label.pack(side="left")
        ttk.Button(key_row, text="Choose…", command=self.choose_key).pack(side="right")
        ttk.Label(self, text="Share with").grid(row=4, column=0, sticky="w", pady=2)
        email_row = ttk.Frame(self)
        email_row.grid(row=4, column=1, sticky="ew", pady=2)
        self.email = ttk.Entry(email_row, width=52)
        self.email.pack(side="left", fill="x", expand=True)
        ttk.Button(email_row, text="Copy", command=self.copy_email).pack(side="right", padx=(6, 0))
        ttk.Label(self, text="Sheet link").grid(row=5, column=0, sticky="w", pady=2)
        self.sheet = ttk.Entry(self, width=60)
        self.sheet.insert(0, db.setting("google_sheet"))
        self.sheet.grid(row=5, column=1, sticky="ew", pady=2)
        self.result = ttk.Label(self, style="Muted.TLabel", wraplength=600, justify="left")
        self.result.grid(row=6, column=0, columnspan=2, sticky="w", pady=(10, 0))
        last = db.setting("google_last_sync")
        if last:
            self.result.configure(text=f"Last sync: {last}")
        buttons = ttk.Frame(self)
        buttons.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        self.test_button = ttk.Button(buttons, text="Test connection", command=self.test)
        self.test_button.pack(side="left")
        ttk.Button(buttons, text="Close", command=self.destroy).pack(side="right")
        self.sync_button = ttk.Button(buttons, text="Save and sync now", style="Accent.TButton", command=self.sync)
        self.sync_button.pack(side="right", padx=8)
        self.show_key()
        self.grab_set()

    def show_key(self) -> None:
        from .sheets import SyncError, service_account_email

        self.email.configure(state="normal")
        self.email.delete(0, "end")
        if self.key_path:
            try:
                self.email.insert(0, service_account_email(Path(self.key_path)))
                self.key_label.configure(text="✓ key file chosen", style="Good.TLabel")
            except SyncError as error:
                self.key_label.configure(text="✗ " + str(error)[:70], style="Error.TLabel")
        self.email.configure(state="readonly")

    def choose_key(self) -> None:
        from .sheets import SyncError, service_account_email

        chosen = filedialog.askopenfilename(parent=self, title="The service account's JSON key",
                                            filetypes=[("JSON key", "*.json")])
        if not chosen:
            return
        try:
            service_account_email(Path(chosen))
        except SyncError as error:
            self.result.configure(text=str(error), style="Error.TLabel")
            return
        target = self.app.db.path.parent / KEY_FILE_NAME
        if Path(chosen).resolve() != target.resolve():
            shutil.copyfile(chosen, target)  # kept with the data, so moving the download does not break sync
        self.key_path = str(target)
        self.show_key()

    def copy_email(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.email.get())
        self.result.configure(text="Copied. Paste it in the sheet's Share window and choose Editor.",
                              style="Muted.TLabel")

    def settings(self) -> tuple[Path, str] | None:
        if not self.key_path:
            self.result.configure(text="Choose the service account's key file first (step 3).", style="Error.TLabel")
            return None
        if not self.sheet.get().strip():
            self.result.configure(text="Paste the link of your Google Sheet (step 4).", style="Error.TLabel")
            return None
        return Path(self.key_path), self.sheet.get().strip()

    def busy(self, on: bool, text: str = "") -> None:
        for button in (self.test_button, self.sync_button):
            button.state(["disabled" if on else "!disabled"])
        if text:
            self.result.configure(text=text, style="Muted.TLabel")

    def test(self) -> None:
        from .sheets import check_connection

        chosen = self.settings()
        if not chosen:
            return
        self.busy(True, "Connecting to Google…")

        def done(title: object, error: Exception | None) -> None:
            if not self.winfo_exists():
                return
            self.busy(False)
            self.result.configure(text=f"✗ {error}" if error else f"✓ Connected to \"{title}\". Press Save and sync.",
                                  style="Error.TLabel" if error else "Good.TLabel")

        run_in_background(self, lambda: check_connection(*chosen), done)

    def sync(self) -> None:
        chosen = self.settings()
        if not chosen:
            return
        self.app.db.set_setting("google_key", str(chosen[0]))
        self.app.db.set_setting("google_sheet", chosen[1])
        self.busy(True, "Syncing…")

        def finished(text: str, ok: bool) -> None:
            if self.winfo_exists():
                self.busy(False)
                self.result.configure(text=text, style="Good.TLabel" if ok else "Error.TLabel")

        self.app.sync(finished)


# --------------------------------------------------------------------------- main window

class App:
    def __init__(self, root: tk.Tk, database: Path = DATABASE_FILE) -> None:
        self.root = root
        self.home_db = Database(database)
        self.db = self.home_db
        self.demo_folder: Path | None = None
        today = date.today()
        self.month = (today.year, today.month)
        self.filter_category = ""
        self.syncing = False

        root.title("Expense Tracker")
        root.geometry("1280x820")
        root.minsize(1060, 680)
        root.configure(bg=COLORS["bg"])
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._setup_style()
        self._build()
        self.refresh()

    @property
    def currency(self) -> str:
        return self.db.currency

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=FONT, background=COLORS["bg"], foreground=COLORS["text"])
        for name, color in (("Muted", COLORS["muted"]), ("Error", COLORS["bad"]), ("Good", COLORS["good"])):
            style.configure(f"{name}.TLabel", foreground=color)
            style.configure(f"Card{name}.TLabel", foreground=color, background=COLORS["card"])
        style.configure("Title.TLabel", font=FONT_TITLE)
        style.configure("Bold.TLabel", font=FONT_BOLD)
        style.configure("Month.TLabel", font=("Segoe UI Semibold", 13))
        style.configure("Card.TFrame", background=COLORS["card"])
        style.configure("Card.TLabel", background=COLORS["card"])
        style.configure("CardBold.TLabel", background=COLORS["card"], font=FONT_BOLD)
        style.configure("Big.TLabel", background=COLORS["card"], font=FONT_BIG)
        style.configure("Link.TLabel", background=COLORS["card"], foreground=COLORS["accent"])
        style.configure("Banner.TFrame", background=COLORS["banner"])
        style.configure("Banner.TLabel", background=COLORS["banner"], foreground="#78350f")
        style.configure("TButton", padding=(12, 6))
        style.configure("Nav.TButton", padding=(8, 4))
        style.configure("Accent.TButton", background=COLORS["accent"], foreground="white", borderwidth=0)
        style.map("Accent.TButton", background=[("active", "#1d4ed8"), ("disabled", "#93c5fd")],
                  foreground=[("disabled", "#eff6ff")])
        style.configure("Treeview", rowheight=28, background=COLORS["card"], fieldbackground=COLORS["card"])
        style.configure("Treeview.Heading", font=FONT_BOLD, background="#f9fafb", relief="flat")
        style.map("Treeview", background=[("selected", "#dbeafe")], foreground=[("selected", COLORS["text"])])
        style.configure("TRadiobutton", background=COLORS["bg"])

    def _build(self) -> None:
        header = ttk.Frame(self.root, padding=(16, 12, 16, 6))
        header.pack(fill="x")
        ttk.Label(header, text="Expense Tracker", style="Title.TLabel").pack(side="left")
        nav = ttk.Frame(header)
        nav.pack(side="left", padx=28)
        ttk.Button(nav, text="◀", width=3, style="Nav.TButton", command=lambda: self.step_month(-1)).pack(side="left")
        self.month_label = ttk.Label(nav, style="Month.TLabel", width=15, anchor="center")
        self.month_label.pack(side="left", padx=6)
        ttk.Button(nav, text="▶", width=3, style="Nav.TButton", command=lambda: self.step_month(1)).pack(side="left")
        for text, command in (("Google Sheets…", lambda: SheetsDialog(self)), ("Budgets…", lambda: BudgetsDialog(self)),
                              ("Excel report…", self.excel_report), ("Import…", self.import_file)):
            ttk.Button(header, text=text, command=command).pack(side="right", padx=(8, 0))
        ttk.Button(header, text="+ Add", style="Accent.TButton", command=lambda: TransactionDialog(self)).pack(
            side="right")

        self.banner = ttk.Frame(self.root, style="Banner.TFrame", padding=(16, 8))
        ttk.Label(self.banner, style="Banner.TLabel", text="Example data: four months of made-up spending, to try "
                  "everything. Nothing here touches your own data.").pack(side="left")
        ttk.Button(self.banner, text="Back to my data", command=self.leave_demo).pack(side="right")

        bottom = ttk.Frame(self.root, padding=(16, 4, 16, 8))
        bottom.pack(side="bottom", fill="x")
        self.status = tk.StringVar(value="")
        ttk.Label(bottom, textvariable=self.status, style="Muted.TLabel").pack(side="left")

        self.body = ttk.Frame(self.root, padding=(16, 0, 16, 4))
        self.body.pack(fill="both", expand=True)

        self.welcome = ttk.Frame(self.body)
        inner = ttk.Frame(self.welcome)
        inner.place(relx=0.5, rely=0.42, anchor="center")
        ttk.Label(inner, text="Know where your money goes", style="Title.TLabel").pack()
        ttk.Label(inner, style="Muted.TLabel", justify="center", text=(
            "Add what you spend, or import your bank statement (CSV or Excel). Set a budget per category,\n"
            "get an Excel report every month, and sync with Google Sheets to add expenses from your phone."
        )).pack(pady=(6, 18))
        buttons = ttk.Frame(inner)
        buttons.pack()
        ttk.Button(buttons, text="+ Add an expense", style="Accent.TButton",
                   command=lambda: TransactionDialog(self)).pack(side="left")
        ttk.Button(buttons, text="Import a bank statement…", command=self.import_file).pack(side="left", padx=8)
        ttk.Button(buttons, text="Try with example data", command=self.enter_demo).pack(side="left")

        self.dashboard = ttk.Frame(self.body)
        self.dashboard.columnconfigure(0, weight=3, uniform="d")
        self.dashboard.columnconfigure(1, weight=2, uniform="d")
        self.dashboard.rowconfigure(1, weight=1)

        cards = ttk.Frame(self.dashboard)
        cards.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        self.cards = {}
        for index, (key, title) in enumerate((("income", "Income"), ("spent", "Spent"), ("saved", "Saved"),
                                              ("budget", "Budgets"))):
            cards.columnconfigure(index, weight=1, uniform="c")
            card = ttk.Frame(cards, style="Card.TFrame", padding=(16, 10))
            card.grid(row=0, column=index, sticky="ew", padx=(0 if index == 0 else 10, 0))
            ttk.Label(card, text=title, style="CardMuted.TLabel").pack(anchor="w")
            value = ttk.Label(card, style="Big.TLabel")
            value.pack(anchor="w")
            note = ttk.Label(card, style="CardMuted.TLabel")
            note.pack(anchor="w")
            self.cards[key] = (value, note)

        left = ttk.Frame(self.dashboard)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, 12))
        left.rowconfigure(1, weight=1)
        left.columnconfigure(0, weight=1)
        tools = ttk.Frame(left)
        tools.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(tools, text="Search").pack(side="left")
        self.search = tk.StringVar()
        self.search.trace_add("write", lambda *_: self.fill_table())
        ttk.Entry(tools, textvariable=self.search, width=24).pack(side="left", padx=(6, 12))
        self.filter_label = ttk.Label(tools, style="Muted.TLabel", cursor="hand2")
        self.filter_label.pack(side="left")
        self.filter_label.bind("<Button-1>", lambda _e: self.set_filter(""))
        frame = ttk.Frame(left)
        frame.grid(row=1, column=0, sticky="nsew")
        columns = (("Date", 92, "w"), ("Description", 250, "w"), ("Category", 150, "w"), ("Paid with", 95, "w"),
                   ("Amount", 115, "e"))
        self.tree = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings", selectmode="browse")
        for name, width, anchor in columns:
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width, anchor=anchor, stretch=name == "Description")
        self.tree.tag_configure("income", foreground=COLORS["good"])
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda _e: self.edit_selected())
        self.tree.bind("<Return>", lambda _e: self.edit_selected())
        self.tree.bind("<Delete>", lambda _e: self.delete_selected())

        right = ttk.Frame(self.dashboard, style="Card.TFrame", padding=(16, 12))
        right.grid(row=1, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        ttk.Label(right, text="Spending by category", style="CardBold.TLabel").grid(row=0, column=0, sticky="w",
                                                                                   pady=(0, 6))
        self.bars = CategoryBars(right, self.set_filter)
        self.bars.grid(row=1, column=0, sticky="nsew")
        ttk.Label(right, text="Last six months", style="CardBold.TLabel").grid(row=2, column=0, sticky="w",
                                                                              pady=(10, 4))
        self.months_chart = MonthsChart(right)
        self.months_chart.grid(row=3, column=0, sticky="ew")

    # ------------------------------------------------------------------ showing a month

    def refresh(self) -> None:
        has_data = bool(self.db.months_with_data())
        if not has_data and self.demo_folder is None:
            self.dashboard.pack_forget()
            self.welcome.pack(fill="both", expand=True)
        else:
            self.welcome.pack_forget()
            self.dashboard.pack(fill="both", expand=True)
        year, month = self.month
        self.month_label.configure(text=f"{month_name[month]} {year}")
        summary = self.db.summary(year, month)
        self._fill_cards(summary)
        self.bars.show(summary, self.currency, self.filter_category)
        self.months_chart.show(self.db.trend(year, month, 6), self.month)
        self.fill_table()

    def _fill_cards(self, summary: MonthSummary) -> None:
        currency = self.currency
        self.cards["income"][0].configure(text=format_money(summary.income, currency), foreground=COLORS["good"])
        self.cards["income"][1].configure(text=f"{sum(c.count for c in summary.income_categories)} payments in")
        self.cards["spent"][0].configure(text=format_money(summary.expenses, currency), foreground=COLORS["text"])
        share = f"{summary.expenses / summary.income:.0%} of income" if summary.income else \
            f"{sum(c.count for c in summary.categories)} expenses"
        self.cards["spent"][1].configure(text=share)
        self.cards["saved"][0].configure(text=format_money(summary.balance, currency, signed=True),
                                         foreground=COLORS["good"] if summary.balance >= 0 else COLORS["bad"])
        self.cards["saved"][1].configure(text="more in than out" if summary.balance >= 0 else "more out than in")
        with_budget = [c for c in summary.categories if c.budget is not None]
        over = summary.over_budget
        if not with_budget:
            self.cards["budget"][0].configure(text="–", foreground=COLORS["muted"])
            self.cards["budget"][1].configure(text="none set: press Budgets…")
        else:
            self.cards["budget"][0].configure(text=f"{len(with_budget) - len(over)} of {len(with_budget)} OK",
                                              foreground=COLORS["bad"] if over else COLORS["good"])
            self.cards["budget"][1].configure(text=("over: " + ", ".join(c.category for c in over[:2])
                                                    + ("…" if len(over) > 2 else "")) if over else "all within budget")

    def fill_table(self) -> None:
        start, end = month_range(*self.month)
        rows = self.db.transactions(start, end, self.filter_category or None, self.search.get())
        self.tree.delete(*self.tree.get_children())
        for t in rows:
            self.tree.insert("", "end", iid=t.id, tags=("income",) if t.kind is Kind.INCOME else (), values=(
                t.date.strftime("%d %b"), t.description, t.category, t.account,
                format_money(t.signed, self.currency, signed=True)))
        self.filter_label.configure(text=f"Showing {self.filter_category} only  ✕" if self.filter_category else
                                    f"{len(rows)} transactions")

    def set_filter(self, category: str) -> None:
        self.filter_category = category
        self.bars.show(self.db.summary(*self.month), self.currency, category)
        self.fill_table()

    def show_month(self, year: int, month: int) -> None:
        self.month = (year, month)
        self.refresh()

    def step_month(self, step: int) -> None:
        self.show_month(*shift_month(*self.month, step))

    def selected(self) -> Transaction | None:
        selection = self.tree.selection()
        return self.db.get(selection[0]) if selection else None

    def edit_selected(self) -> None:
        transaction = self.selected()
        if transaction:
            TransactionDialog(self, transaction)

    def delete_selected(self) -> None:
        transaction = self.selected()
        if transaction and messagebox.askyesno("Delete", f"Delete {transaction.description} "
                                               f"({format_money(transaction.amount, self.currency)})?",
                                               parent=self.root):
            self.db.delete(transaction.id)
            self.refresh()

    # ------------------------------------------------------------------ files

    def import_file(self) -> None:
        chosen = filedialog.askopenfilename(title="Import a bank statement or expense list",
                                            filetypes=[("Statements", "*.csv *.xlsx *.xlsm *.txt"),
                                                       ("All files", "*.*")])
        if chosen:
            self.import_path(Path(chosen))

    def import_path(self, path: Path) -> ImportDialog | None:
        try:
            result = import_file(path, self.db.guess_category)
        except (ValueError, OSError) as error:
            messagebox.showwarning("Import", str(error), parent=self.root)
            return None
        if not result.transactions:
            messagebox.showwarning("Import", "No transactions were found in this file.\n\n"
                                   + "\n".join(f"Row {r}: {why}" for r, why in result.issues[:10]), parent=self.root)
            return None
        return ImportDialog(self, path, result)

    def excel_report(self) -> None:
        year, month = self.month
        chosen = filedialog.asksaveasfilename(title="Save the Excel report", defaultextension=".xlsx",
                                              initialfile=f"Expenses {month_name[month]} {year}.xlsx",
                                              filetypes=[("Excel workbook", "*.xlsx")])
        if not chosen:
            return
        try:
            path = excel_report(self.db, year, month, Path(chosen))
        except PermissionError:
            messagebox.showwarning("Excel report", "The file could not be saved. Is it open in Excel?",
                                   parent=self.root)
            return
        self.status.set(f"Excel report saved to {path}")
        if hasattr(os, "startfile") and messagebox.askyesno("Excel report", "Report saved. Open it now?",
                                                            parent=self.root):
            os.startfile(path)  # type: ignore[attr-defined]

    # ------------------------------------------------------------------ Google Sheets

    def sync(self, finished: Callable[[str, bool], None] | None = None) -> None:
        from .sheets import open_spreadsheet, sync

        key, sheet = self.db.setting("google_key"), self.db.setting("google_sheet")
        if self.syncing or not key or not sheet:
            return
        self.syncing = True
        self.status.set("Syncing with Google Sheets…")
        path = self.db.path

        def work() -> object:
            with Database(path) as db:  # SQLite connections stay in the thread that uses them
                return sync(db, open_spreadsheet(Path(key), sheet))

        def done(result: object, error: Exception | None) -> None:
            self.syncing = False
            if error:
                text = f"✗ Sync failed: {error}"
            else:
                stamp = datetime.now().strftime("%d %b %Y, %H:%M")
                self.db.set_setting("google_last_sync", stamp)
                text = f"✓ Synced at {stamp[-5:]}: {result.text}."  # type: ignore[attr-defined]
            self.status.set(text)
            self.refresh()
            if finished:
                finished(text, error is None)

        run_in_background(self.root, work, done)

    # ------------------------------------------------------------------ example data

    def enter_demo(self) -> None:
        self.demo_folder = Path(tempfile.mkdtemp(prefix="expense-tracker-demo-"))
        self.db = Database(self.demo_folder / "demo.db")
        fill_demo(self.db, date.today())
        self.banner.pack(fill="x", before=self.body, pady=(0, 8))
        today = date.today()
        self.show_month(*shift_month(today.year, today.month, -1))  # a full month looks best
        self.status.set("Example data loaded. Click a category to see its transactions; double-click a row to edit.")

    def leave_demo(self) -> None:
        if self.demo_folder is None:
            return
        self.db.close()
        shutil.rmtree(self.demo_folder, ignore_errors=True)
        self.demo_folder = None
        self.db = self.home_db
        self.banner.pack_forget()
        self.filter_category = ""
        today = date.today()
        self.show_month(today.year, today.month)
        self.status.set("")

    def close(self) -> None:
        self.leave_demo()
        self.home_db.close()
        self.root.destroy()


def show_errors(root: tk.Tk) -> None:
    """Show an unexpected error in the window: the Windows download has no console to print one to."""
    showing = False

    def show(_kind: type[BaseException], error: BaseException, _trace: object) -> None:
        nonlocal showing
        if sys.stderr:
            traceback.print_exception(error)
        if not showing:  # an error that repeats must not pile up windows
            showing = True
            messagebox.showerror("Something went wrong",
                                 f"That did not work because of an unexpected error:\n\n{type(error).__name__}: {error}")
            showing = False

    root.report_callback_exception = show


def main() -> None:
    try:  # sharp text on high-DPI Windows screens; must happen before the window exists
        from ctypes import windll

        windll.shcore.SetProcessDpiAwareness(1)
    except (ImportError, AttributeError, OSError):
        pass
    root = tk.Tk()
    if getattr(sys, "frozen", False):
        root.iconbitmap(default=sys.executable)
    show_errors(root)
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
