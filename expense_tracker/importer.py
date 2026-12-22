"""Read bank statements and expense lists from CSV or Excel.

Every bank writes its export differently, so the reader looks for the columns instead of expecting them:
- the header can be below a few lines of account details
- one signed "Amount" column, or separate "Debit" / "Credit" (money out / money in) columns
- dates as 2026-12-05, 05/12/2026, 12/05/2026, 05.12.2026, 5 Dec 2026 or real Excel dates; whether
  05/12 is the 5th of December or the 12th of May is decided from the whole file
- headers that name the currency ("Amount (JOD)", "Paid out (£)"), and a "Type" column that says DR/CR or
  only how it was paid ("POS")
- 1,234.50 or 1.234,50, decided from the whole file too
- Arabic headers (التاريخ، البيان، المبلغ، مدين، دائن), month names and digits
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from .models import EXPENSE_CATEGORIES, INCOME_CATEGORIES, THREE_DECIMALS, Kind, Transaction, parse_amount
from .numbers import uses_decimal_comma

COLUMNS = {
    "date": ["date", "transaction date", "posting date", "booking date", "value date", "day", "التاريخ", "تاريخ",
             "تاريخ العملية"],
    "description": ["description", "details", "narration", "merchant", "payee", "memo", "particulars", "note",
                    "notes", "transaction details", "item", "البيان", "الوصف", "التفاصيل", "ملاحظات"],
    "amount": ["amount", "value", "transaction amount", "sum", "total", "المبلغ", "القيمة"],
    "debit": ["debit", "withdrawal", "withdrawals", "money out", "paid out", "out", "spent", "مدين", "سحب",
              "مسحوبات"],
    "credit": ["credit", "deposit", "deposits", "money in", "paid in", "in", "received", "دائن", "إيداع", "ايداع",
               "إيداعات"],
    "category": ["category", "type of expense", "الفئة", "التصنيف", "الصنف"],
    "kind": ["type", "kind", "direction", "النوع"],
    "account": ["account", "payment method", "method", "paid with", "card", "الحساب", "طريقة الدفع"],
}
MONTHS = {name: number for number, names in enumerate(
    [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
     ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
     ("dec", "december")], start=1) for name in names}
MONTHS |= {name: number for number, names in enumerate(  # as written in Egypt and the Gulf, and in the Levant
    [("يناير", "كانون الثاني"), ("فبراير", "شباط"), ("مارس", "اذار"), ("ابريل", "نيسان"), ("مايو", "ايار"),
     ("يونيو", "حزيران"), ("يوليو", "تموز"), ("اغسطس", "اب"), ("سبتمبر", "ايلول"), ("اكتوبر", "تشرين الاول"),
     ("نوفمبر", "تشرين الثاني"), ("ديسمبر", "كانون الاول")], start=1) for name in names}
NUMERIC_DATE = re.compile(r"^(\d{4})[/.\-](\d{1,2})[/.\-](\d{1,2})(?!\d)|^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})(?!\d)")
COMPACT_DATE = re.compile(r"^((?:19|20)\d{2})(\d{2})(\d{2})$")
ARABIC_DATE = re.compile(r"^(\d{1,2})[\s\-]+([ء-ي]+(?:\s[ء-ي]+)?)[\s\-،]+(\d{4})")
WORD_DATE = re.compile(r"^(\d{1,2})[\s\-]+([A-Za-z]{3,9})[\s\-,]+(\d{2,4})|^([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})")
DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
KNOWN_CATEGORIES = {name.lower(): name for name in [*EXPENSE_CATEGORIES, *INCOME_CATEGORIES]}


@dataclass
class ImportResult:
    source: str
    transactions: list[Transaction] = field(default_factory=list)
    issues: list[tuple[int, str]] = field(default_factory=list)  # (row as seen in Excel, reason)
    notes: list[str] = field(default_factory=list)  # how the file was understood

    @property
    def total_spent(self) -> Decimal:
        return sum((t.amount for t in self.transactions if t.kind is Kind.EXPENSE), Decimal("0"))

    @property
    def total_received(self) -> Decimal:
        return sum((t.amount for t in self.transactions if t.kind is Kind.INCOME), Decimal("0"))


# Arabic letters people use interchangeably in headers: القيمة / القيمه, إيداع / ايداع.
ARABIC_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ـ": None})


def normalize(header: object) -> str:
    text = str(header or "").lower().translate(ARABIC_FOLD)
    return " ".join(re.sub(r"[()\[\]:#*._\-]+", " ", text).split())


FOLDED_COLUMNS = {field_name: {normalize(alias) for alias in aliases} for field_name, aliases in COLUMNS.items()}


CURRENCY_NAMES = {normalize(name) for name in [
    *THREE_DECIMALS, "JD", "USD", "EUR", "GBP", "SAR", "AED", "EGP", "QAR", "TRY", "INR", "CAD", "AUD", "CHF", "$", "€", "£",
    "دينار", "أردني", "ريال", "درهم", "جنيه", "دولار"]}
AMOUNT_WORDS = {normalize(name) for name in ["amount", "amt", "مبلغ", "المبلغ", "قيمة"]}


def _without(name: str, words: set[str]) -> str:
    return " ".join(word for word in name.split() if word not in words)


def find_columns(row: list[object]) -> dict[str, int]:
    """Where each column is. "Amount (JOD)", "Paid out (£)" and "Debit Amount" are found as well."""
    names = [normalize(cell) for cell in row]
    plain = [re.sub(r"^(amount|value|total) in$", r"\1", _without(name, CURRENCY_NAMES)) for name in names]
    short = [_without(name, AMOUNT_WORDS) for name in plain]
    found: dict[str, int] = {}
    for field_name, aliases in FOLDED_COLUMNS.items():
        for spelled in (names, plain, short if field_name in ("debit", "credit") else []):
            at = next((i for i, name in enumerate(spelled) if name in aliases and i not in found.values()), None)
            if at is not None:
                found[field_name] = at
                break
    return found


def read_rows(path: Path) -> list[tuple[int, list[object]]]:
    """(row number as Excel shows it, cells) for CSV and Excel files."""
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook

        try:
            workbook = load_workbook(path, read_only=True, data_only=True)
        except OSError:
            raise
        except Exception:  # openpyxl raises many kinds of errors for a damaged file
            raise ValueError(f"{path.name} could not be read. Open it in Excel and save it again as .xlsx") from None
        try:
            for sheet in workbook.worksheets:  # the first sheet that has a header
                sheet.reset_dimensions()  # some banks write a wrong size, which would hide rows
                rows = [(number, list(values)) for number, values in enumerate(sheet.iter_rows(values_only=True), 1)]
                if any(_is_header(cells) for _, cells in rows[:20]):
                    return rows
            return []
        finally:
            workbook.close()
    if suffix == ".xls":
        raise ValueError("Old .xls files are not supported: open it in Excel and save it as .xlsx")
    if suffix not in (".csv", ".txt", ".tsv"):
        raise ValueError(f"Unsupported file type {suffix or '(none)'}: use a .csv or .xlsx file")
    raw = path.read_bytes()
    utf16 = raw[:2] in (b"\xff\xfe", b"\xfe\xff")  # Excel's "Unicode Text"
    text = ""
    for encoding in ("utf-16",) if utf16 else ("utf-8-sig", "cp1256", "latin-1"):  # cp1256: older Arabic programs
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    best: list[tuple[int, list[object]]] = []
    for delimiter in ",;\t|":  # the right one is the one that shows a header; then the one with more columns
        try:
            rows = list(enumerate(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter), 1))
        except csv.Error:
            continue
        if not best or _columns_found(rows) > _columns_found(best):
            best = rows  # type: ignore[assignment]
    return best


def _columns_found(rows: list[tuple[int, list[object]]]) -> int:
    return max((len(find_columns(cells)) for _, cells in rows[:20] if _is_header(cells)), default=0)


def _is_header(cells: list[object]) -> bool:
    found = find_columns(cells)
    return "date" in found and ("amount" in found or "debit" in found or "credit" in found)


def import_file(path: Path, guess: Callable[[str, Kind], str], account: str = "") -> ImportResult:
    """Read a statement. `guess(description, kind)` picks a category when the file has none."""
    return import_rows(read_rows(path), path.name, guess, account)


def import_rows(rows: list[tuple[int, list[object]]], source: str, guess: Callable[[str, Kind], str],
                account: str = "") -> ImportResult:
    result = ImportResult(source)
    header_at = next((i for i, (_, cells) in enumerate(rows[:20]) if _is_header(cells)), None)
    if header_at is None:
        raise ValueError(f"{source}: no header row with a date and an amount (or debit/credit) column was found "
                         "in the first 20 rows")
    columns = find_columns(rows[header_at][1])
    body = [(n, cells) for n, cells in rows[header_at + 1:] if any(str(c or "").strip() for c in cells)]
    day_first = decide_day_first(_cell(cells, columns.get("date")) for _, cells in body)
    if day_first is None:
        result.notes.append("Dates like 05/06 could be read both ways: read as day/month (5 June)")
        day_first = True
    elif not day_first:
        result.notes.append("Dates are read as month/day, as written in this file")

    money_columns = [columns[name] for name in ("amount", "debit", "credit") if name in columns]
    comma = uses_decimal_comma(str(_cell(c, i) or "") for _, c in body for i in money_columns
                               if not isinstance(_cell(c, i), (int, float)))
    if comma:
        result.notes.append("Amounts are read with a decimal comma (12,50), as written in this file")
    if "kind" in columns and ("debit" in columns or "credit" in columns
                              or not any(_is_kind(_cell(c, columns["kind"])) for _, c in body)):
        del columns["kind"]  # "POS", "Transfer"…: how it was paid, not whether money came in or went out

    signed_column = "amount" in columns and "kind" not in columns and "debit" not in columns and "credit" not in columns
    amounts_all_positive = signed_column and all(_positive(_cell(c, columns["amount"]), comma) for _, c in body)
    if amounts_all_positive:
        result.notes.append("All amounts are positive: they are read as expenses")

    for number, cells in body:
        try:
            transaction = _row_to_transaction(cells, columns, day_first, comma, amounts_all_positive, guess, account)
        except ValueError as error:
            result.issues.append((number, str(error)))
            continue
        if transaction is not None:
            result.transactions.append(transaction)
    return result


def _row_to_transaction(cells: list[object], columns: dict[str, int], day_first: bool, comma: bool,
                        all_positive: bool, guess: Callable[[str, Kind], str], account: str) -> Transaction | None:
    when = parse_date(_cell(cells, columns["date"]), day_first)
    description = str(_cell(cells, columns.get("description")) or "").strip()
    if "debit" in columns or "credit" in columns:
        out = _amount_or_zero(_cell(cells, columns.get("debit")), comma)
        came_in = _amount_or_zero(_cell(cells, columns.get("credit")), comma)
        if out and came_in:
            raise ValueError("both debit and credit are filled in")
        if not out and not came_in:
            if "amount" not in columns:
                return None  # e.g. an "opening balance" line
            signed = parse_amount(_cell(cells, columns["amount"]), comma)
        else:
            signed = came_in if came_in else -out
    else:
        signed = parse_amount(_cell(cells, columns["amount"]), comma)
    if signed == 0:
        return None
    if "kind" in columns and str(_cell(cells, columns["kind"]) or "").strip():
        kind = Kind.parse(str(_cell(cells, columns["kind"])))
    elif all_positive:
        kind = Kind.EXPENSE
    else:
        kind = Kind.INCOME if signed > 0 else Kind.EXPENSE
    category = str(_cell(cells, columns.get("category")) or "").strip()
    category = KNOWN_CATEGORIES.get(category.lower(), category) or guess(description, kind)
    row_account = str(_cell(cells, columns.get("account")) or "").strip() or account
    return Transaction(when, abs(signed), kind, category, description or category, row_account, source="import")


def _cell(cells: list[object], index: int | None) -> object:
    if index is None or index >= len(cells):
        return None
    return cells[index]


def _amount_or_zero(value: object, comma: bool) -> Decimal:
    if value is None or str(value).strip() in ("", "-", "–", "—"):  # a dash for "nothing here"
        return Decimal("0")
    return abs(parse_amount(value, comma))


def _positive(value: object, comma: bool) -> bool:
    try:
        return parse_amount(value, comma) >= 0
    except ValueError:
        return True  # a broken cell is reported later, row by row


def _is_kind(value: object) -> bool:
    try:
        return bool(Kind.parse(str(value or "")))
    except ValueError:
        return False


# --------------------------------------------------------------------------- dates

def decide_day_first(values: Iterable[object]) -> bool | None:
    """True for 31/12/2026, False for 12/31/2026, None when every date fits both ways."""
    for value in values:
        if isinstance(value, (date, datetime)):
            continue
        match = NUMERIC_DATE.match(str(value or "").strip().translate(DIGITS))
        if not match or match.group(1):
            continue
        first, second = int(match.group(4)), int(match.group(5))
        if first > 12:
            return True
        if second > 12:
            return False
    return None


def parse_date(value: object, day_first: bool = True) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip().translate(DIGITS)
    if not text:
        raise ValueError("the date is empty")
    match = NUMERIC_DATE.match(text) or COMPACT_DATE.match(text)
    try:
        if match:
            if match.group(1):  # 2026-12-05 or 20261205
                return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            a, b, c = match.group(4), match.group(5), match.group(6)
            year = int(c) + (2000 if len(c) == 2 else 0)
            day, month = (int(a), int(b)) if day_first else (int(b), int(a))
            return date(year, month, day)
        match = ARABIC_DATE.match(text.translate(ARABIC_FOLD))
        if match and match.group(2) in MONTHS:
            return date(int(match.group(3)), MONTHS[match.group(2)], int(match.group(1)))
        match = WORD_DATE.match(text)
        if match:
            if match.group(1):
                day, month_name, year_text = match.group(1), match.group(2), match.group(3)
            else:
                month_name, day, year_text = match.group(4), match.group(5), match.group(6)
            month = MONTHS.get(month_name.lower())
            if month:
                year = int(year_text) + (2000 if len(year_text) == 2 else 0)
                return date(year, month, int(day))
    except ValueError:
        pass
    raise ValueError(f"{text!r} is not a date, e.g. 2026-12-05 or 05/12/2026")
