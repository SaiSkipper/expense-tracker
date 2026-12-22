from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook

from expense_tracker.db import Database, month_range
from expense_tracker.importer import decide_day_first, import_file, parse_date
from expense_tracker.models import Kind, Transaction

SAMPLE = Path(__file__).parent.parent / "sample_data" / "bank_statement.csv"


def expense(day, amount, category="Groceries", description="Shop", month=11):
    return Transaction(date(2026, month, day), Decimal(amount), Kind.EXPENSE, category, description)


def test_money_is_stored_exactly(db):
    t = db.add(expense(1, "0.1"))
    db.add(expense(2, "0.2"))
    assert db.get(t.id).amount == Decimal("0.100")
    assert db.summary(2026, 11).expenses == Decimal("0.3")


def test_summary_against_budgets(db):
    db.add(expense(1, "120"))
    db.add(expense(5, "50"))
    db.add(expense(6, "20", "Transport"))
    db.add(Transaction(date(2026, 11, 1), Decimal("900"), Kind.INCOME, "Salary", "Salary"))
    db.add(expense(1, "999", month=10))  # another month
    db.set_budget("Groceries", Decimal("150"))
    db.set_budget("Transport", Decimal("40"))
    summary = db.summary(2026, 11)
    assert (summary.income, summary.expenses, summary.balance) == (Decimal("900"), Decimal("190"), Decimal("710"))
    groceries = next(c for c in summary.categories if c.category == "Groceries")
    assert groceries.left == Decimal("-20") and groceries.used > 1 and groceries.count == 2
    assert [c.category for c in summary.over_budget] == ["Groceries"]
    db.set_budget("Groceries", None)
    assert "Groceries" not in db.budgets()


def test_trend_has_every_month_even_empty(db):
    db.add(expense(1, "10", month=9))
    trend = db.trend(2026, 11, 3)
    assert [(m.month, m.expenses) for m in trend] == [(9, Decimal("10")), (10, Decimal("0")), (11, Decimal("0"))]


def test_search_and_filter(db):
    db.add(expense(1, "5", "Transport", "Careem ride"))
    db.add(expense(2, "7", "Groceries", "Carrefour"))
    start, end = month_range(2026, 11)
    assert [t.description for t in db.transactions(start, end, search="careem")] == ["Careem ride"]
    assert [t.description for t in db.transactions(start, end, category="Groceries")] == ["Carrefour"]
    assert [t.description for t in db.transactions(start, end)] == ["Carrefour", "Careem ride"]  # newest first


def test_correcting_a_category_is_learned(db):
    t = db.add(expense(1, "30", "Other", "NOVA GYM 1102"))
    db.update(t.copy(category="Health"))
    assert db.guess_category("NOVA GYM 1203", Kind.EXPENSE) == "Health"


def test_add_many_skips_duplicates(db):
    added, duplicates = db.add_many([expense(1, "5"), expense(2, "6")])
    assert len(added) == 2 and not duplicates
    added, duplicates = db.add_many([expense(1, "5"), expense(3, "7")])
    assert len(added) == 1 and len(duplicates) == 1


def test_delete_and_currency(db):
    t = db.add(expense(1, "5"))
    db.delete(t.id)
    assert db.transactions() == []
    assert db.currency == "JOD"
    db.set_setting("currency", "USD")
    assert db.currency == "USD"


def test_database_file_persists(tmp_path):
    with Database(tmp_path / "x.db") as db:
        db.add(expense(1, "5"))
    with Database(tmp_path / "x.db") as db:
        assert len(db.transactions()) == 1


# --------------------------------------------------------------------------- importing

def test_import_sample_statement(db):
    result = import_file(SAMPLE, db.guess_category)
    assert len(result.transactions) == 26 and not result.issues
    assert result.total_received == Decimal("1130")
    assert result.total_spent == Decimal("731.12")
    first = min(result.transactions, key=lambda t: t.date)
    assert first.date == date(2026, 11, 1) and first.kind is Kind.INCOME and first.category == "Salary"
    added, _ = db.add_many(result.transactions)
    assert len(added) == 26
    again, duplicates = db.add_many(import_file(SAMPLE, db.guess_category).transactions)
    assert not again and len(duplicates) == 26


def test_import_signed_amount_and_us_dates(tmp_path, db):
    path = tmp_path / "list.csv"
    path.write_text("Date,Details,Amount\n12/25/2026,Carrefour,-20.5\n12/26/2026,Salary,900\n", encoding="utf-8")
    result = import_file(path, db.guess_category)
    by_day = {t.date.day: t for t in result.transactions}
    assert by_day[25].kind is Kind.EXPENSE and by_day[25].amount == Decimal("20.5")
    assert by_day[26].kind is Kind.INCOME


def test_import_arabic_headers_semicolon_cp1256(tmp_path, db):
    path = tmp_path / "bank.csv"
    path.write_bytes("التاريخ;البيان;مدين;دائن\n05/11/2026;كارفور;12,500;\n06/11/2026;راتب;;900\n"
                     .encode("cp1256"))
    result = import_file(path, db.guess_category)
    assert len(result.transactions) == 2, result.issues
    groceries = next(t for t in result.transactions if t.kind is Kind.EXPENSE)
    assert groceries.description == "كارفور" and groceries.category == "Groceries"
    assert groceries.date == date(2026, 11, 5)


def test_arabic_headers_written_with_ha_or_without_hamza(tmp_path, db):
    # People type القيمه for القيمة and ايداعات for إيداعات; both are the same header.
    path = tmp_path / "bank.csv"
    path.write_text("التاريخ,البيان,القيمه,الفئه\n05/11/2026,بقالة,-12.5,Groceries\n", encoding="utf-8")
    result = import_file(path, db.guess_category)
    assert len(result.transactions) == 1, result.issues
    assert result.transactions[0].amount == Decimal("12.5")
    assert result.transactions[0].category == "Groceries"


def test_import_excel_with_real_dates_and_bad_row(tmp_path, db):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Transaction Date", "Description", "Amount"])
    sheet.append([date(2026, 11, 3), "Uber trip", -4.25])
    sheet.append([date(2026, 11, 4), "Something", "abc"])
    path = tmp_path / "statement.xlsx"
    workbook.save(path)
    result = import_file(path, db.guess_category)
    assert [(t.date, t.amount, t.category) for t in result.transactions] == [
        (date(2026, 11, 3), Decimal("4.25"), "Transport")]
    assert len(result.issues) == 1 and result.issues[0][0] == 3


def test_import_without_columns_is_explained(tmp_path, db):
    path = tmp_path / "notes.csv"
    path.write_text("hello,world\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError):
        import_file(path, db.guess_category)


def test_day_first_is_decided_from_the_whole_file():
    assert decide_day_first(["05/11/2026", "25/11/2026"]) is True
    assert decide_day_first(["11/05/2026", "11/25/2026"]) is False
    assert decide_day_first(["05/11/2026"]) is None


@pytest.mark.parametrize("value, expected", [
    ("2026-12-05", date(2026, 12, 5)),
    ("05.12.2026", date(2026, 12, 5)),
    ("5 Dec 2026", date(2026, 12, 5)),
    ("Dec 5, 2026", date(2026, 12, 5)),
    ("٠٥/١٢/٢٠٢٦", date(2026, 12, 5)),
])
def test_parse_date(value, expected):
    assert parse_date(value) == expected


def test_parse_date_rejects_nonsense():
    with pytest.raises(ValueError):
        parse_date("tomorrow")


def statement(tmp_path, text, name="s.csv"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def read(tmp_path, db, text):
    result = import_file(statement(tmp_path, text), db.guess_category)
    assert not result.issues, result.issues
    return [(t.date.day, str(t.signed.normalize()), t.description) for t in result.transactions]


@pytest.mark.parametrize("text", [
    "Date,Description,Amount (JOD)\n13/12/2026,Shop,-5.000\n14/12/2026,Pay,500\n",
    "Date,Description,Amount in JOD\n13/12/2026,Shop,JOD -5.000\n14/12/2026,Pay,JOD 500\n",
    "Transaction Date,Details,Debit Amount,Credit Amount,Balance\n13/12/2026,Shop,5.000,,95\n14/12/2026,Pay,-,500,595\n",
    "Date,Type,Description,Paid out (£),Paid in (£),Balance (£)\n13 Dec 2026,DD,Shop,5.00,,95\n14 Dec 2026,CR,Pay,,500.00,9\n",
    "Date,Type,Description,Amount\n13/12/2026,POS,Shop,-5\n14/12/2026,Transfer,Pay,500\n",
    "Date,Description,Amount,Type\n13/12/2026,Shop,5,DR\n14/12/2026,Pay,500,CR\n",
    "Date,Description,Amount\n20261213,Shop,5.00 DR\n20261214,Pay,500.00 CR\n",
    "التاريخ,البيان,المبلغ (دينار)\n13 كانون الأول 2026,Shop,-5\n14 ديسمبر 2026,Pay,500\n",
])
def test_the_many_ways_banks_write_a_statement(tmp_path, db, text):
    rows = read(tmp_path, db, text)
    assert rows == [(13, "-5", "Shop"), (14, "5E+2", "Pay")]


def test_decimal_comma_is_decided_from_the_whole_file(tmp_path, db):
    rows = read(tmp_path, db, "Date;Description;Amount\n13.12.2026;Shop, big;-12,50\n14.12.2026;Tax;-1.250\n")
    assert rows == [(13, "-12.5", "Shop, big"), (14, "-1.25E+3", "Tax")]


def test_two_equal_purchases_on_one_day_are_both_kept(tmp_path, db):
    path = statement(tmp_path, "Date,Description,Amount\n13/12/2026,Bus ticket,-0.5\n13/12/2026,Bus ticket,-0.5\n")
    for expected in ((2, 0), (0, 2)):  # imported twice: nothing new
        added, old = db.add_many(import_file(path, db.guess_category).transactions)
        assert (len(added), len(old)) == expected
    longer = statement(tmp_path, path.read_text(encoding="utf-8") + "13/12/2026,Bus ticket,-0.5\n")
    assert len(db.add_many(import_file(longer, db.guess_category).transactions)[0]) == 1


def test_unicode_text_and_damaged_excel(tmp_path, db):
    path = tmp_path / "x.txt"
    path.write_bytes("Date\tDescription\tAmount\n13/12/2026\tمتجر\t-5\n".encode("utf-16"))
    assert import_file(path, db.guess_category).transactions[0].description == "متجر"
    broken = tmp_path / "x.xlsx"
    broken.write_bytes(b"PK\x03\x04 not a workbook")
    with pytest.raises(ValueError, match="save it again"):
        import_file(broken, db.guess_category)


def test_search_takes_percent_literally(db):
    db.add(expense(1, "5", description="Loan 5% fee"))
    db.add(expense(2, "5", description="Loan 5 fee"))
    assert [t.description for t in db.transactions(search="5%")] == ["Loan 5% fee"]
