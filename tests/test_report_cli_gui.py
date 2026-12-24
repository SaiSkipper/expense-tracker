import csv
from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from expense_tracker import cli
from expense_tracker.demo import fill_demo
from expense_tracker.models import Kind, Transaction
from expense_tracker.report import excel_report, export

from .conftest import TODAY

SAMPLE = Path(__file__).parent.parent / "sample_data" / "bank_statement.csv"


def test_excel_report_has_charts_formulas_and_table(db, tmp_path):
    fill_demo(db, TODAY)
    path = excel_report(db, 2026, 11, tmp_path / "report.xlsx")
    book = load_workbook(path)
    assert book.sheetnames == ["Summary", "Months", "Transactions"]
    summary = book["Summary"]
    assert summary["A1"].value == "Spending in November 2026"
    assert summary._charts and book["Months"]._charts
    formulas = [c.value for row in summary.iter_rows() for c in row if str(c.value).startswith("=")]
    assert any(f.startswith("=SUM(") for f in formulas)
    assert "Transactions" in book["Transactions"].tables


def test_excel_report_of_an_empty_month(db, tmp_path):
    assert excel_report(db, 2026, 1, tmp_path / "empty.xlsx").exists()


def test_export_csv_and_json(db, tmp_path):
    db.add(Transaction(date(2026, 11, 2), Decimal("3"), Kind.EXPENSE, "Groceries", "خبز"))
    csv_text = export(db, tmp_path / "out.csv").read_text(encoding="utf-8-sig")
    assert "خبز" in csv_text and "-3" in csv_text
    assert '"amount": "-3' in export(db, tmp_path / "out.json").read_text(encoding="utf-8")


def run(capsys, tmp_path, *args):
    code = cli.main(["--db", str(tmp_path / "e.db"), *args])
    out = capsys.readouterr()
    return code, out.out + out.err


def test_cli_flow(capsys, tmp_path):
    assert run(capsys, tmp_path, "import", str(SAMPLE))[1].startswith("Imported 26")
    assert "already imported" in run(capsys, tmp_path, "import", str(SAMPLE))[1]
    run(capsys, tmp_path, "budget", "Groceries", "100")
    code, out = run(capsys, tmp_path, "month", "2026-11")
    assert code == 0 and "November 2026" in out and "Groceries" in out
    code, out = run(capsys, tmp_path, "add", "4.5", "Starbucks latte", "-d", "2026-11-30")
    assert code == 0 and "Restaurants & Cafés" in out
    code, out = run(capsys, tmp_path, "list", "nov 2026", "-s", "starbucks")
    assert "3 transaction(s)" in out and "Starbucks latte" in out  # two more came from the statement
    code, out = run(capsys, tmp_path, "report", str(tmp_path / "r.xlsx"), "-m", "2026-11")
    assert code == 0 and (tmp_path / "r.xlsx").exists()


def test_cli_explains_problems(capsys, tmp_path):
    code, out = run(capsys, tmp_path, "sync")
    assert code == 1 and "Not connected" in out
    code, out = run(capsys, tmp_path, "add", "abc", "x")
    assert code == 1


def test_parse_month():
    assert cli.parse_month("2026-11") == (2026, 11)
    assert cli.parse_month("11/2026") == (2026, 11)
    assert cli.parse_month("nov 2026") == (2026, 11)
    assert cli.parse_month(None, TODAY) == (2026, 12)


def test_cli_demo(capsys, tmp_path):
    code, out = run(capsys, tmp_path, "demo")
    assert code == 0 and "Excel report" in out


# --------------------------------------------------------------------------- desktop app

def make_app(tk_root, tmp_path):
    from expense_tracker import gui

    return gui, gui.App(tk_root, tmp_path / "app.db")


def test_gui_welcome_then_demo(tk_root, tmp_path, window):
    gui, app = make_app(tk_root, tmp_path)
    try:
        tk_root.update()
        assert app.welcome.winfo_manager() == "pack"
        app.enter_demo()
        assert app.dashboard.winfo_manager() == "pack"
        assert app.tree.get_children()
        app.set_filter("Groceries")
        assert all(app.tree.set(i, "Category") == "Groceries" for i in app.tree.get_children())
        app.step_month(-1)
        app.leave_demo()
        assert app.demo_folder is None and not app.tree.get_children()
    finally:
        app.leave_demo()
        app.home_db.close()


def test_gui_add_dialog_guesses_and_saves(tk_root, tmp_path, window):
    gui, app = make_app(tk_root, tmp_path)
    try:
        dialog = gui.TransactionDialog(app)
        dialog.amount.insert(0, "abc")
        dialog.save()
        assert "amount" in dialog.error.cget("text").lower()
        dialog.amount.delete(0, "end")
        dialog.amount.insert(0, "4.5")
        dialog.description.insert(0, "Careem ride")
        dialog.suggest_category()
        assert dialog.category.get() == "Transport"
        dialog.save()
        [saved] = app.db.transactions()
        assert saved.amount == Decimal("4.5") and saved.category == "Transport"
    finally:
        app.home_db.close()


def test_gui_import_preview_skips_duplicates(tk_root, tmp_path, window):
    gui, app = make_app(tk_root, tmp_path)
    try:
        dialog = app.import_path(SAMPLE)
        assert len(dialog.fresh) == 26
        dialog.save()
        assert app.month == (2026, 11)
        again = app.import_path(SAMPLE)
        assert again.fresh == []
        again.destroy()
    finally:
        app.home_db.close()


def test_gui_budgets_and_sheets_dialogs(tk_root, tmp_path, window):
    gui, app = make_app(tk_root, tmp_path)
    try:
        dialog = gui.BudgetsDialog(app)
        dialog.entries["Groceries"].insert(0, "150")
        dialog.currency.set("usd")
        dialog.save()
        assert app.db.budgets()["Groceries"] == Decimal("150") and app.currency == "USD"
        sheets_dialog = gui.SheetsDialog(app)
        sheets_dialog.sync()
        assert "key file" in sheets_dialog.result.cget("text")
        sheets_dialog.destroy()
    finally:
        app.home_db.close()


def test_shift_month():
    from expense_tracker.gui import shift_month

    assert shift_month(2026, 1, -1) == (2025, 12)
    assert shift_month(2026, 12, 1) == (2027, 1)


TRAP = '=HYPERLINK("https://evil.example","Click")'


def test_imported_text_never_becomes_a_formula_in_excel(db, tmp_path):
    # Descriptions come from bank files: one written like a formula must stay text in the report.
    db.add(Transaction(date(2026, 11, 2), Decimal("3"), Kind.EXPENSE, "=1+1", TRAP, "=2+2"))
    book = load_workbook(excel_report(db, 2026, 11, tmp_path / "report.xlsx"))

    texts = {c.value for sheet in book for row in sheet.iter_rows() for c in row if c.data_type == "s"}
    formulas = {c.value for sheet in book for row in sheet.iter_rows() for c in row if c.data_type == "f"}
    assert {TRAP, "=1+1", "=2+2"} <= texts
    assert not {TRAP, "=1+1", "=2+2"} & formulas


def test_csv_export_defuses_formulas(db, tmp_path):
    db.add(Transaction(date(2026, 11, 2), Decimal("3"), Kind.EXPENSE, "+1+1", TRAP, "@SUM(1)"))
    rows = list(csv.DictReader(export(db, tmp_path / "out.csv").open(encoding="utf-8-sig")))

    assert rows[0]["description"] == "'" + TRAP
    assert rows[0]["category"] == "'+1+1" and rows[0]["account"] == "'@SUM(1)"
    assert rows[0]["amount"] == "-3.00"  # a negative amount is a number, not a formula: no quote


def test_an_unexpected_error_is_shown_once(monkeypatch):
    import types

    from expense_tracker import gui as module

    shown = []
    window = types.SimpleNamespace()
    module.show_errors(window)
    error = ValueError("odd file")

    def showerror(title, text):
        shown.append(text)
        window.report_callback_exception(ValueError, error, None)  # it repeats while the message is open

    monkeypatch.setattr(module.messagebox, "showerror", showerror)
    window.report_callback_exception(ValueError, error, None)
    assert len(shown) == 1 and "ValueError: odd file" in shown[0]
