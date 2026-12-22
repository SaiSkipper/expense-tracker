"""Two-way sync, against a fake Google Sheet that behaves like the real one."""

import json
from datetime import date
from decimal import Decimal

import pytest

from expense_tracker import sheets
from expense_tracker.models import Kind, Transaction

from .conftest import TODAY


def add(db, amount="5", description="Carrefour", category="Groceries", day=2):
    return db.add(Transaction(date(2026, 12, day), Decimal(amount), Kind.EXPENSE, category, description))


def tab(spreadsheet):
    return spreadsheet.tabs["Transactions"]


def test_first_sync_writes_every_transaction(db, spreadsheet):
    add(db)
    add(db, "900", "Salary", "Salary")
    result = sheets.sync(db, spreadsheet, TODAY)
    rows = tab(spreadsheet).cells
    assert rows[0] == sheets.HEADERS and len(rows) == 3
    assert result.rows_written == 2 and not result.added_from_sheet
    assert tab(spreadsheet).frozen == 1
    assert spreadsheet.batches, "the Type and Category dropdowns are set"
    assert spreadsheet.tabs["Summary"].cells[0][0] == "December 2026"


def test_row_typed_in_the_sheet_is_added(db, spreadsheet):
    sheets.sync(db, spreadsheet, TODAY)
    tab(spreadsheet).type_row("", "2026-12-04", "Expense", "3.5", "", "Starbucks", "Cash")
    result = sheets.sync(db, spreadsheet, TODAY)
    [added] = result.added_from_sheet
    assert (added.amount, added.category, added.source) == (Decimal("3.5"), "Restaurants & Cafés", "sheet")
    assert db.get(added.id).description == "Starbucks"
    assert tab(spreadsheet).cells[1][0] == added.id, "the new row gets its ID"


def test_edit_in_the_sheet_reaches_the_app(db, spreadsheet):
    t = add(db)
    sheets.sync(db, spreadsheet, TODAY)
    row = tab(spreadsheet).find(t.id)
    tab(spreadsheet).cells[row][3] = 7.25
    result = sheets.sync(db, spreadsheet, TODAY)
    assert db.get(t.id).amount == Decimal("7.25") and len(result.changed_from_sheet) == 1


def test_edit_in_the_app_wins_over_an_old_sheet_row(db, spreadsheet):
    t = add(db)
    sheets.sync(db, spreadsheet, TODAY)
    db.update(t.copy(amount=Decimal("9")))
    tab(spreadsheet).cells[tab(spreadsheet).find(t.id)][3] = 1.0  # both changed: the app wins
    sheets.sync(db, spreadsheet, TODAY)
    assert db.get(t.id).amount == Decimal("9")
    assert tab(spreadsheet).cells[tab(spreadsheet).find(t.id)][3] == 9.0


def test_row_deleted_in_the_sheet_is_deleted_in_the_app(db, spreadsheet):
    keep, gone = add(db, description="Keep"), add(db, description="Gone")
    sheets.sync(db, spreadsheet, TODAY)
    del tab(spreadsheet).cells[tab(spreadsheet).find(gone.id)]
    result = sheets.sync(db, spreadsheet, TODAY)
    assert [t.id for t in db.transactions()] == [keep.id]
    assert [t.id for t in result.deleted_from_sheet] == [gone.id]


def test_deleted_in_the_sheet_but_changed_in_the_app_is_kept(db, spreadsheet):
    t = add(db)
    sheets.sync(db, spreadsheet, TODAY)
    del tab(spreadsheet).cells[tab(spreadsheet).find(t.id)]
    db.update(t.copy(description="Carrefour, changed"))
    sheets.sync(db, spreadsheet, TODAY)
    assert db.get(t.id).description == "Carrefour, changed"
    assert tab(spreadsheet).find(t.id)


def test_deleted_in_the_app_leaves_the_sheet(db, spreadsheet):
    t = add(db)
    sheets.sync(db, spreadsheet, TODAY)
    db.delete(t.id)
    sheets.sync(db, spreadsheet, TODAY)
    assert len(tab(spreadsheet).cells) == 1


def test_broken_new_row_stays_with_a_note(db, spreadsheet):
    sheets.sync(db, spreadsheet, TODAY)
    tab(spreadsheet).type_row("", "2026-12-04", "Expense", "abc", "", "Lunch", "")
    result = sheets.sync(db, spreadsheet, TODAY)
    assert db.transactions() == [] and len(result.problems) == 1
    note = tab(spreadsheet).cells[1][7]
    assert note.startswith("⚠ Not in the app") and tab(spreadsheet).cells[1][5] == "Lunch"


def test_broken_app_row_is_put_back(db, spreadsheet):
    t = add(db)
    sheets.sync(db, spreadsheet, TODAY)
    tab(spreadsheet).cells[tab(spreadsheet).find(t.id)][3] = "oops"
    result = sheets.sync(db, spreadsheet, TODAY)
    assert db.get(t.id).amount == Decimal("5")
    assert "put back" in result.problems[0][1]
    assert tab(spreadsheet).cells[tab(spreadsheet).find(t.id)][3] == 5.0


def test_copied_row_becomes_a_new_transaction(db, spreadsheet):
    t = add(db)
    sheets.sync(db, spreadsheet, TODAY)
    tab(spreadsheet).cells.append(list(tab(spreadsheet).cells[tab(spreadsheet).find(t.id)]))
    sheets.sync(db, spreadsheet, TODAY)
    assert len(db.transactions()) == 2


def test_text_that_looks_like_a_formula_stays_text(db, spreadsheet):
    t = add(db, description="=HYPERLINK(\"http://x\")")
    sheets.sync(db, spreadsheet, TODAY)
    assert tab(spreadsheet).cells[1][5] == "=HYPERLINK(\"http://x\")"
    assert sheets.row_values(t)[5].startswith("'=")
    sheets.sync(db, spreadsheet, TODAY)
    assert len(db.transactions()) == 1


def test_number_like_id_stays_text(db, spreadsheet):
    t = db.add(Transaction(date(2026, 12, 1), Decimal("2"), Kind.EXPENSE, "Other", "x", id="1234500000"))
    sheets.sync(db, spreadsheet, TODAY)
    assert tab(spreadsheet).cells[1][0] == "1234500000"
    sheets.sync(db, spreadsheet, TODAY)
    assert [x.id for x in db.transactions()] == [t.id]


def test_snapshot_is_kept_per_spreadsheet(db, spreadsheet):
    add(db)
    sheets.sync(db, spreadsheet, TODAY)
    assert len(json.loads(db.setting("sheet_snapshot:sheet-1"))) == 1


def test_result_text():
    result = sheets.SyncResult(rows_written=3, problems=[(4, "x")])
    assert result.text == "0 added from the sheet, 3 rows in the sheet now, 1 row(s) to fix (see the Note column)"


def test_key_file_errors_are_friendly(tmp_path):
    with pytest.raises(sheets.SyncError):
        sheets.service_account_email(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    with pytest.raises(sheets.SyncError):
        sheets.service_account_email(bad)
    good = tmp_path / "key.json"
    good.write_text(json.dumps({"type": "service_account", "client_email": "robot@p.iam.gserviceaccount.com",
                                "private_key": "x"}), encoding="utf-8")
    assert sheets.service_account_email(good) == "robot@p.iam.gserviceaccount.com"


def test_connection_lost_during_sync_loses_nothing(db, spreadsheet):
    add(db, description="One")
    add(db, description="Two")
    sheets.sync(db, spreadsheet, TODAY)
    tab(spreadsheet).type_row("", "2026-12-04", "Expense", "3.5", "", "Starbucks", "Cash")
    del tab(spreadsheet).cells[tab(spreadsheet).find(db.transactions()[0].id)]
    for working in range(3):  # wherever it breaks
        tab(spreadsheet).offline_after = working
        try:
            sheets.sync(db, spreadsheet, TODAY)
        except ConnectionError:
            pass
    tab(spreadsheet).offline_after = -1
    sheets.sync(db, spreadsheet, TODAY)
    assert sorted(t.description for t in db.transactions()) == ["One", "Starbucks"]
    assert len(tab(spreadsheet).cells) == 3


def test_an_emptied_sheet_does_not_empty_the_app(db, spreadsheet):
    add(db, description="One")
    add(db, description="Two")
    sheets.sync(db, spreadsheet, TODAY)
    for left in ([], [list(sheets.HEADERS)]):
        tab(spreadsheet).cells = left
        result = sheets.sync(db, spreadsheet, TODAY)
        assert len(db.transactions()) == 2 and len(tab(spreadsheet).cells) == 3
        assert "put back" in result.problems[0][1] and not result.deleted_from_sheet


def test_more_rows_than_a_new_sheet_has(db, spreadsheet):
    db.add_many([Transaction(date(2026, 12, 1), Decimal(n + 1), Kind.EXPENSE, "Other", f"Item {n}") for n in range(1200)])
    assert sheets.sync(db, spreadsheet, TODAY).rows_written == 1200
    assert len(tab(spreadsheet).cells) == 1201


def test_text_that_looks_like_a_number_or_date_comes_back_the_same(db, spreadsheet):
    add(db, description="0012")
    add(db, description="3-4")
    for _ in range(2):
        assert not sheets.sync(db, spreadsheet, TODAY).changed_from_sheet
    assert {t.description for t in db.transactions()} == {"0012", "3-4"}


def test_an_error_from_google_is_explained(db, spreadsheet, monkeypatch):
    import gspread

    class Refused(gspread.exceptions.APIError):
        def __init__(self):
            Exception.__init__(self, "[429]: RESOURCE_EXHAUSTED")

        __str__ = Exception.__str__

    def refuse(*_args):
        raise Refused

    monkeypatch.setattr(spreadsheet, "worksheet", refuse)
    with pytest.raises(sheets.SyncError, match="slow down"):
        sheets.sync(db, spreadsheet, TODAY)
