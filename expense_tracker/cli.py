"""Command line: expense-tracker {add,list,month,budget,import,report,export,connect,sync,delete,demo}."""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import tempfile
from calendar import month_name
from datetime import date
from decimal import Decimal
from pathlib import Path

from . import __version__
from .db import Database, MonthSummary, month_range
from .demo import fill_demo
from .importer import import_file, parse_date
from .models import Kind, Transaction, format_money, parse_amount
from .report import excel_report, export

DATA_DIR = Path.home() / ".expense-tracker"
DATABASE_FILE = DATA_DIR / "expenses.db"
KEY_FILE_NAME = "google-key.json"
EXIT_OK, EXIT_ERROR = 0, 1


def parse_month(text: str | None, today: date | None = None) -> tuple[int, int]:
    """"2026-11", "11/2026", "nov 2026" or nothing (this month)."""
    today = today or date.today()
    if not text:
        return today.year, today.month
    text = text.strip().lower()
    match = re.fullmatch(r"(\d{4})[-/.](\d{1,2})|(\d{1,2})[-/.](\d{4})", text)
    if match:
        year, month = (match.group(1), match.group(2)) if match.group(1) else (match.group(4), match.group(3))
        if 1 <= int(month) <= 12:
            return int(year), int(month)
    for number in range(1, 13):
        name = month_name[number].lower()
        found = re.fullmatch(rf"({name}|{name[:3]})\s*(\d{{4}})?", text)
        if found:
            return int(found.group(2) or today.year), number
    raise ValueError(f"{text!r} is not a month, e.g. 2026-11")


def bar(used: float | None, width: int = 20) -> str:
    if used is None:
        return ""
    filled = min(int(round(used * width)), width)
    return "█" * filled + "░" * (width - filled) + (" over!" if used > 1 else "")


def print_summary(summary: MonthSummary, currency: str) -> None:
    print(f"{month_name[summary.month]} {summary.year}")
    print(f"  Income  {format_money(summary.income, currency):>16}")
    print(f"  Spent   {format_money(summary.expenses, currency):>16}")
    print(f"  Saved   {format_money(summary.balance, currency, signed=True):>16}\n")
    for total in summary.categories:
        budget = f"of {format_money(total.budget, currency)}" if total.budget is not None else ""
        print(f"  {total.category:<22}{format_money(total.spent, currency):>14}  {budget:<18} {bar(total.used)}")


def cmd_add(args: argparse.Namespace, db: Database) -> int:
    kind = Kind.INCOME if args.income else Kind.EXPENSE
    amount = abs(parse_amount(args.amount))
    category = args.category or db.guess_category(args.description, kind)
    transaction = db.add(Transaction(parse_date(args.date) if args.date else date.today(), amount, kind, category,
                                     args.description, args.account or ""))
    print(f"Added {transaction.kind.label.lower()} {format_money(amount, db.currency)} · {category} · "
          f"{transaction.description}  (ID {transaction.id})")
    return EXIT_OK


def cmd_list(args: argparse.Namespace, db: Database) -> int:
    start, end = month_range(*parse_month(args.month))
    rows = db.transactions(start, end, args.category, args.search or "")
    for t in rows:
        print(f"  {t.date}  {format_money(t.signed, db.currency, signed=True):>15}  {t.category:<20} "
              f"{t.description[:38]:<38} {t.id}")
    print(f"  {len(rows)} transaction(s)")
    return EXIT_OK


def cmd_month(args: argparse.Namespace, db: Database) -> int:
    print_summary(db.summary(*parse_month(args.month)), db.currency)
    return EXIT_OK


def cmd_budget(args: argparse.Namespace, db: Database) -> int:
    if args.category:
        if args.amount is None:
            raise ValueError("Give the monthly amount, or 'none' to remove the budget")
        amount = None if args.amount.lower() in ("none", "0", "off") else abs(parse_amount(args.amount))
        db.set_budget(args.category, amount)
    budgets = db.budgets()
    if not budgets:
        print('No budgets yet. Example:  expense-tracker budget "Groceries" 150')
    for category, amount in sorted(budgets.items()):
        print(f"  {category:<22}{format_money(amount, db.currency):>14} a month")
    return EXIT_OK


def cmd_import(args: argparse.Namespace, db: Database) -> int:
    result = import_file(args.file, db.guess_category, args.account or "")
    for note in result.notes:
        print(f"  note: {note}")
    for row, reason in result.issues:
        print(f"  ! row {row}: {reason}")
    if args.dry_run:
        print(f"Would import {len(result.transactions)} transaction(s): spent "
              f"{format_money(result.total_spent, db.currency)}, received "
              f"{format_money(result.total_received, db.currency)}. Nothing was saved.")
        return EXIT_OK
    added, duplicates = db.add_many(result.transactions)
    print(f"Imported {len(added)} transaction(s) from {args.file.name}"
          + (f", skipped {len(duplicates)} already imported" if duplicates else "") + ".")
    return EXIT_OK if added or duplicates or not result.issues else EXIT_ERROR


def cmd_report(args: argparse.Namespace, db: Database) -> int:
    year, month = parse_month(args.month)
    path = excel_report(db, year, month, args.file)
    print(f"Excel report for {month_name[month]} {year} saved to {path}")
    return EXIT_OK


def cmd_export(args: argparse.Namespace, db: Database) -> int:
    start, end = month_range(*parse_month(args.month)) if args.month else (None, None)
    print(f"Saved to {export(db, args.file, start, end)}")
    return EXIT_OK


def cmd_delete(args: argparse.Namespace, db: Database) -> int:
    transaction = db.get(args.id)
    db.delete(transaction.id)
    print(f"Deleted {transaction.date} {format_money(transaction.amount, db.currency)} {transaction.description}")
    return EXIT_OK


def cmd_connect(args: argparse.Namespace, db: Database) -> int:
    from .sheets import check_connection, service_account_email

    email = service_account_email(args.key)
    key_copy = db.path.parent / KEY_FILE_NAME if str(db.path) != ":memory:" else args.key
    if Path(args.key).resolve() != Path(key_copy).resolve():
        shutil.copyfile(args.key, key_copy)  # kept next to the data, so moving the download does not break sync
    title = check_connection(Path(key_copy), args.sheet)
    db.set_setting("google_key", str(key_copy))
    db.set_setting("google_sheet", args.sheet)
    print(f"Connected to \"{title}\" as {email}. Run `expense-tracker sync` to sync.")
    return EXIT_OK


def cmd_sync(_args: argparse.Namespace, db: Database) -> int:
    from .sheets import open_spreadsheet, sync

    key, sheet = db.setting("google_key"), db.setting("google_sheet")
    if not key or not sheet:
        raise ValueError("Not connected to Google Sheets yet: run  expense-tracker connect --key KEY.json "
                         "--sheet LINK")
    result = sync(db, open_spreadsheet(Path(key), sheet))
    print(f"Synced: {result.text}.")
    for row, reason in result.problems:
        print(f"  ! sheet row {row}: {reason}")
    return EXIT_OK


def cmd_demo(_args: argparse.Namespace, _db: Database) -> int:
    with tempfile.TemporaryDirectory() as folder, Database(Path(folder) / "demo.db") as db:
        today = date.today()
        count = fill_demo(db, today)
        print(f"Demo: {count} example transactions over 4 months, with budgets.\n")
        year, month = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
        print_summary(db.summary(year, month), db.currency)
        report = Path(folder) / "report.xlsx"
        excel_report(db, year, month, report)
        print(f"\nAn Excel report was made as well ({report.stat().st_size // 1024} KB, with charts).")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="expense-tracker", description="Record spending, import bank statements, "
                                                                         "keep budgets and sync with Google Sheets.")
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--db", type=Path, default=DATABASE_FILE, help=f"database file (default: {DATABASE_FILE})")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    add = commands.add_parser("add", help="add an expense (or --income)")
    add.add_argument("amount")
    add.add_argument("description")
    add.add_argument("-c", "--category", help="guessed from the description when left out")
    add.add_argument("-d", "--date", help="default: today")
    add.add_argument("-a", "--account", help="Cash, Card…")
    add.add_argument("-i", "--income", action="store_true")
    add.set_defaults(handler=cmd_add)

    listing = commands.add_parser("list", help="transactions of a month")
    listing.add_argument("month", nargs="?", help="e.g. 2026-11 (default: this month)")
    listing.add_argument("-c", "--category")
    listing.add_argument("-s", "--search")
    listing.set_defaults(handler=cmd_list)

    month = commands.add_parser("month", help="a month by category, against the budgets")
    month.add_argument("month", nargs="?")
    month.set_defaults(handler=cmd_month)

    budget = commands.add_parser("budget", help="show budgets, or set one: budget Groceries 150")
    budget.add_argument("category", nargs="?")
    budget.add_argument("amount", nargs="?")
    budget.set_defaults(handler=cmd_budget)

    importing = commands.add_parser("import", help="import a bank statement or expense list (.csv, .xlsx)")
    importing.add_argument("file", type=Path)
    importing.add_argument("-a", "--account", help="e.g. 'Card' for every imported row")
    importing.add_argument("-n", "--dry-run", action="store_true", help="show what would be imported, save nothing")
    importing.set_defaults(handler=cmd_import)

    report = commands.add_parser("report", help="Excel report of a month, with charts")
    report.add_argument("file", type=Path)
    report.add_argument("-m", "--month")
    report.set_defaults(handler=cmd_report)

    exporting = commands.add_parser("export", help="transactions as .csv or .json")
    exporting.add_argument("file", type=Path)
    exporting.add_argument("-m", "--month", help="only this month")
    exporting.set_defaults(handler=cmd_export)

    delete = commands.add_parser("delete", help="delete a transaction by its ID")
    delete.add_argument("id")
    delete.set_defaults(handler=cmd_delete)

    connect = commands.add_parser("connect", help="connect a Google Sheet (service account key + sheet link)")
    connect.add_argument("--key", type=Path, required=True, help="the service account's JSON key file")
    connect.add_argument("--sheet", required=True, help="link of the Google Sheet")
    connect.set_defaults(handler=cmd_connect)

    commands.add_parser("sync", help="two-way sync with the connected Google Sheet").set_defaults(handler=cmd_sync)
    commands.add_parser("demo", help="try it with example data, in a temporary database").set_defaults(
        handler=cmd_demo)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    from .sheets import SyncError

    try:
        with Database(args.db) as db:
            return args.handler(args, db)
    except (ValueError, SyncError, OSError) as error:
        print(f"expense-tracker: {error}", file=sys.stderr)
        return EXIT_ERROR


__all__ = ["main", "parse_month", "Decimal"]
