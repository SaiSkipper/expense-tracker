"""Two-way sync with a Google Sheet, so expenses can also be added and checked from a phone.

The sheet has a "Transactions" tab (one row per transaction, with the app's ID in column A) and a
"Summary" tab that the app writes for the current month.

Sync compares three versions of every row: the app's, the sheet's, and the row as it was written at the
last sync (kept in the database). That tells who changed what:

- a row without an ID (or a copied row) was added in the sheet → added to the app
- a row changed only in the sheet                     → the change is copied to the app
- a row changed only in the app, or in both           → the app's version wins
- a row deleted in the sheet but not changed in the app → deleted in the app
- a transaction deleted in the app                    → its row disappears from the sheet
- a row the app cannot read (e.g. "abc" as amount)    → kept in the sheet with a note saying what to fix
- every row gone at once                              → taken for an accident: nothing is deleted, all are put back

The sheet is written first, in a single request, and the app is changed only after Google accepted it. If the
connection drops at any point, nothing is lost and the next sync carries on.

Access uses a Google service account: a robot account with a key file, which you share the sheet with.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from .db import Database
from .importer import parse_date
from .models import Kind, Transaction, new_id, parse_amount

TRANSACTIONS_TAB = "Transactions"
SUMMARY_TAB = "Summary"
HEADERS = ["ID", "Date", "Type", "Amount", "Category", "Description", "Account", "Note"]
NAVY = {"red": 0.12, "green": 0.31, "blue": 0.47}


class SyncError(Exception):
    """Sync could not start or finish; the message says what to do."""


class Worksheet(Protocol):  # the part of gspread's Worksheet that is used, so tests can use a fake sheet
    id: int
    row_count: int

    def get_values(self, **kwargs: Any) -> list[list[Any]]: ...
    def clear(self) -> Any: ...
    def update(self, values: list[list[Any]], range_name: str, **kwargs: Any) -> Any: ...
    def format(self, ranges: str, format: dict) -> Any: ...
    def freeze(self, rows: int) -> Any: ...
    def resize(self, rows: int | None = None, cols: int | None = None) -> Any: ...


@dataclass
class SyncResult:
    added_from_sheet: list[Transaction] = field(default_factory=list)
    changed_from_sheet: list[Transaction] = field(default_factory=list)
    deleted_from_sheet: list[Transaction] = field(default_factory=list)
    problems: list[tuple[int, str]] = field(default_factory=list)  # (sheet row, what to fix)
    rows_written: int = 0

    @property
    def text(self) -> str:
        parts = [f"{len(self.added_from_sheet)} added from the sheet"]
        if self.changed_from_sheet:
            parts.append(f"{len(self.changed_from_sheet)} changed in the sheet")
        if self.deleted_from_sheet:
            parts.append(f"{len(self.deleted_from_sheet)} deleted in the sheet")
        parts.append(f"{self.rows_written} rows in the sheet now")
        if self.problems:
            parts.append(f"{len(self.problems)} row(s) to fix (see the Note column)")
        return ", ".join(parts)


# --------------------------------------------------------------------------- connecting

def service_account_email(key_file: Path) -> str:
    """The robot account's address, which the sheet must be shared with."""
    try:
        data = json.loads(Path(key_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SyncError("The key file could not be read. Download the JSON key of the service account again.") \
            from None
    if data.get("type") != "service_account" or "client_email" not in data:
        raise SyncError("This is not a service account key. In Google Cloud open IAM & Admin → Service Accounts "
                        "→ your account → Keys → Add key → JSON.")
    return str(data["client_email"])


def open_spreadsheet(key_file: Path, sheet: str) -> Any:
    """Open the sheet by its link or ID with the service account key. Raises SyncError in plain words."""
    import gspread
    from google.auth.exceptions import GoogleAuthError

    email = service_account_email(key_file)
    sheet = sheet.strip()
    if not sheet:
        raise SyncError("Paste the link of your Google Sheet.")
    try:
        client = gspread.service_account(filename=str(key_file))
        return client.open_by_url(sheet) if sheet.startswith("http") else client.open_by_key(sheet)
    except gspread.SpreadsheetNotFound:
        raise SyncError(f"The sheet was not found, or it is not shared with {email}. In the sheet press Share, "
                        "add that address and choose Editor.") from None
    except gspread.exceptions.NoValidUrlKeyFound:
        raise SyncError("That is not the link of a Google Sheet. Open the sheet and copy the address bar.") from None
    except gspread.exceptions.APIError as error:
        raise SyncError(explain_api_error(error, email)) from None
    except GoogleAuthError as error:
        raise SyncError(f"Google did not accept the key ({error}). Create a new JSON key for the service "
                        "account.") from None
    except OSError as error:
        raise SyncError(f"Could not reach Google ({error}). Check your internet connection.") from None


def explain_api_error(error: Exception, email: str = "the service account") -> str:
    text = str(error)
    if "has not been used" in text or "is disabled" in text or "SERVICE_DISABLED" in text:
        return ("The Google Sheets API is not turned on for your Google Cloud project. Open "
                "https://console.cloud.google.com/apis/library/sheets.googleapis.com, choose your project and "
                "press Enable. Wait a minute, then try again.")
    if "PERMISSION_DENIED" in text or "403" in text:
        return f"No permission. Share the sheet with {email} as Editor."
    if "RESOURCE_EXHAUSTED" in text or "429" in text:
        return "Google asks to slow down (too many requests). Wait a minute and sync again."
    return f"Google Sheets answered with an error: {text[:300]}"


def _tab(spreadsheet: Any, title: str, rows: int = 1000, cols: int = 8) -> Worksheet:
    import gspread

    try:
        return spreadsheet.worksheet(title)
    except gspread.WorksheetNotFound:
        return spreadsheet.add_worksheet(title=title, rows=rows, cols=cols)


# --------------------------------------------------------------------------- rows

def row_values(t: Transaction) -> list[Any]:
    """A transaction as sheet cells. Text that starts like a formula is written as text, never run."""
    # the ID is written as text: an ID like "12e4500000" must not turn into a number
    return ["'" + t.id, t.date.isoformat(), t.kind.label, float(t.amount), _text(t.category), _text(t.description),
            _text(t.account), ""]


def _text(value: str) -> str:
    """Written as text, whatever it looks like: Google would turn "0012" into 12 and "3-4" into a date."""
    return "'" + value if value else ""


def row_key(t: Transaction) -> str:
    """What a row looks like, to see later whether it was changed."""
    return "|".join([t.date.isoformat(), t.kind.value, f"{t.amount.normalize():f}", t.category, t.description,
                     t.account])


def parse_row(cells: list[Any], db: Database) -> Transaction:
    cells = [*cells, *[""] * (len(HEADERS) - len(cells))]
    _id, when, kind_text, amount_text, category, description, account = (cells[i] for i in range(7))
    if str(amount_text).strip() == "":
        raise ValueError("Amount is empty")
    signed = parse_amount(amount_text)
    if signed == 0:
        raise ValueError("Amount is 0")
    kind = Kind.parse(str(kind_text)) if str(kind_text).strip() else Kind.EXPENSE
    description = str(description).strip()
    category = str(category).strip() or db.guess_category(description, kind)
    when_date = parse_date(when) if str(when).strip() else date.today()
    return Transaction(when_date, abs(Decimal(signed)), kind, category, description or category,
                       str(account).strip(), id=str(_id).strip() or new_id(), source="sheet")


# --------------------------------------------------------------------------- sync

def sync(db: Database, spreadsheet: Any, today: date | None = None) -> SyncResult:
    from gspread.exceptions import APIError

    try:
        return _sync(db, spreadsheet, today or date.today())
    except APIError as error:
        raise SyncError(explain_api_error(error)) from None


def _sync(db: Database, spreadsheet: Any, today: date) -> SyncResult:
    result = SyncResult()
    sheet = _tab(spreadsheet, TRANSACTIONS_TAB)
    values = sheet.get_values(value_render_option="UNFORMATTED_VALUE", date_time_render_option="FORMATTED_STRING")
    snapshot_key = f"sheet_snapshot:{getattr(spreadsheet, 'id', 'sheet')}"
    snapshot: dict[str, str] = json.loads(db.setting(snapshot_key, "{}"))
    local = {t.id: t for t in db.transactions()}

    in_sheet: dict[str, Transaction] = {}
    kept_problem_rows: list[list[Any]] = []
    broken_ids: set[str] = set()  # rows of the app that someone broke in the sheet: the app's version is put back
    for number, cells in enumerate(values[1:] if values and _is_header(values[0]) else values,
                                   start=2 if values and _is_header(values[0]) else 1):
        cells = list(cells)
        if not any(str(c).strip() for c in cells[:7]):
            continue  # an empty row
        try:
            transaction = parse_row(cells, db)
        except ValueError as error:
            reason = str(error)[:1].upper() + str(error)[1:]
            row_id = str(cells[0]).strip()
            if row_id in local:
                broken_ids.add(row_id)
                result.problems.append((number, f"{reason}; the app's version was put back"))
            else:
                result.problems.append((number, reason))
                as_typed = [_text(c) if isinstance(c, str) else c for c in cells[:7]]
                kept_problem_rows.append([*as_typed, *[""] * (7 - len(as_typed)), f"⚠ Not in the app: {reason}"])
            continue
        is_copy = transaction.id in in_sheet  # the same ID twice: a row copied to add a similar expense
        if is_copy or not str(cells[0]).strip() or (transaction.id not in local and transaction.id not in snapshot):
            if transaction.id in in_sheet or transaction.id in local:
                transaction = transaction.copy(id=new_id())  # a copied row: a new transaction
            local[transaction.id] = transaction
            result.added_from_sheet.append(transaction)
            snapshot[transaction.id] = row_key(transaction)
        in_sheet[transaction.id] = transaction

    known = [i for i in snapshot if i in local]
    emptied = bool(known) and not any(i in in_sheet or i in broken_ids for i in known) and (len(known) > 1 or not values)
    if emptied:
        result.problems.append((1, "The rows were gone from the sheet. Nothing was deleted from the app: they were put back"))
        snapshot = {}
    for transaction_id, mine in list(local.items()):
        if transaction_id in broken_ids:
            continue
        theirs, before = in_sheet.get(transaction_id), snapshot.get(transaction_id)
        if theirs is None:
            if before is not None and row_key(mine) == before:  # deleted in the sheet, untouched in the app
                del local[transaction_id]
                result.deleted_from_sheet.append(mine)
            continue
        if before is not None and row_key(theirs) != before and row_key(mine) == before:
            updated = mine.copy(date=theirs.date, kind=theirs.kind, amount=theirs.amount, category=theirs.category,
                                description=theirs.description, account=theirs.account)
            local[transaction_id] = updated
            result.changed_from_sheet.append(updated)

    rows = [HEADERS] + kept_problem_rows + [row_values(t) for t in sorted(local.values(),
                                                                          key=lambda t: (t.date, t.id),
                                                                          reverse=True)]
    _replace(sheet, rows, values)
    for added in result.added_from_sheet:
        db.add(added)
    for changed in result.changed_from_sheet:
        db.update(changed)
    for deleted in result.deleted_from_sheet:
        db.delete(deleted.id)
    db.set_setting(snapshot_key, json.dumps({t.id: row_key(t) for t in local.values()}))
    result.rows_written = len(local)
    _format(spreadsheet, sheet, db)
    write_summary(db, spreadsheet, today)
    return result


def _replace(sheet: Worksheet, rows: list[list[Any]], old: list[list[Any]]) -> None:
    """Put `rows` in place of what the sheet held, in one request: there is never a moment with an empty sheet."""
    if len(rows) > sheet.row_count:  # a new sheet has 1,000 rows, and Google refuses to write below the last one
        sheet.resize(rows=len(rows) + 500)
    width = max(len(HEADERS), max((len(row) for row in old), default=0))
    height = max(len(rows), len(old))
    padded = [[*row, *[""] * (width - len(row))] for row in rows] + [[""] * width] * (height - len(rows))
    sheet.update(values=padded, range_name="A1", value_input_option="USER_ENTERED")


def _is_header(cells: list[Any]) -> bool:
    return bool(cells) and str(cells[0]).strip().lower() == "id"


def _format(spreadsheet: Any, sheet: Worksheet, db: Database) -> None:
    sheet.format("A1:H1", {"textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}},
                           "backgroundColor": NAVY})
    sheet.format("B2:B", {"numberFormat": {"type": "DATE", "pattern": "yyyy-mm-dd"}})
    sheet.format("D2:D", {"numberFormat": {"type": "NUMBER", "pattern": "#,##0.00#"}})
    sheet.freeze(rows=1)
    categories = sorted(set(db.categories_in_use()) | set(_all_categories()))
    rules = [(2, ["Expense", "Income"]), (4, categories)]
    spreadsheet.batch_update({"requests": [{
        "setDataValidation": {
            "range": {"sheetId": sheet.id, "startRowIndex": 1, "startColumnIndex": column,
                      "endColumnIndex": column + 1},
            "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": v} for v in options]},
                     "showCustomUi": True, "strict": False}}} for column, options in rules]})


def _all_categories() -> list[str]:
    from .models import EXPENSE_CATEGORIES, INCOME_CATEGORIES

    return [*EXPENSE_CATEGORIES, *INCOME_CATEGORIES]


def write_summary(db: Database, spreadsheet: Any, today: date) -> None:
    """The "Summary" tab: this month by category against the budget, then the last 12 months."""
    from calendar import month_name

    summary = db.summary(today.year, today.month)
    rows: list[list[Any]] = [[f"{month_name[today.month]} {today.year}", "", "", ""],
                             ["Income", float(summary.income), "", ""],
                             ["Spent", float(summary.expenses), "", ""],
                             ["Saved", float(summary.balance), "", ""], ["", "", "", ""],
                             ["Category", "Spent", "Budget", "Left"]]
    for total in summary.categories:
        rows.append([_text(total.category), float(total.spent), float(total.budget) if total.budget is not None else "",
                     float(total.left) if total.left is not None else ""])
    rows += [["", "", "", ""], ["Month", "Income", "Spent", "Saved"]]
    for month in db.trend(today.year, today.month, 12):
        rows.append([f"{month_name[month.month][:3]} {month.year}", float(month.income), float(month.expenses),
                     float(month.balance)])
    sheet = _tab(spreadsheet, SUMMARY_TAB, rows=200, cols=4)
    sheet.clear()
    sheet.update(values=rows, range_name="A1", value_input_option="USER_ENTERED")
    sheet.format("A1", {"textFormat": {"bold": True, "fontSize": 14}})
    sheet.format("B2:D200", {"numberFormat": {"type": "NUMBER", "pattern": "#,##0.00"}})


def check_connection(key_file: Path, sheet: str) -> str:
    """Open the sheet once; returns its title."""
    return str(open_spreadsheet(key_file, sheet).title)
