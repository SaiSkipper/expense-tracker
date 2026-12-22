from __future__ import annotations

import gc
import re
from datetime import date

import gspread
import pytest

from expense_tracker.db import Database

TODAY = date(2026, 12, 6)


class FakeWorksheet:
    """Behaves like a gspread Worksheet for what the app uses, including how Google Sheets reads typed values."""

    def __init__(self, title: str, sheet_id: int) -> None:
        self.title, self.id = title, sheet_id
        self.cells: list[list[object]] = []
        self.formats: list[tuple[str, dict]] = []
        self.frozen = 0
        self.row_count = 1000
        self.offline_after = -1  # number of writes that still work before the connection drops

    def get_values(self, **_kwargs: object) -> list[list[object]]:
        width = max((len(r) for r in self.cells), default=0)
        return [[*row, *[""] * (width - len(row))] for row in self.cells]

    def _write(self) -> None:
        if self.offline_after == 0:
            raise ConnectionError("connection lost")
        self.offline_after -= 1

    def clear(self) -> None:
        self._write()
        self.cells = []

    def resize(self, rows: int | None = None, cols: int | None = None) -> None:
        self._write()
        self.row_count = rows or self.row_count

    def update(self, values: list[list[object]], range_name: str = "A1", **_kwargs: object) -> None:
        assert range_name == "A1"
        self._write()
        assert len(values) <= self.row_count, "Range exceeds grid limits"
        for number, row in enumerate(values):  # only the cells that were sent change
            if number == len(self.cells):
                self.cells.append([])
            self.cells[number][:len(row)] = [typed(v) for v in row]
        while self.cells and not any(c != "" for c in self.cells[-1]):
            self.cells.pop()

    def format(self, ranges: str, format: dict) -> None:  # noqa: A002 (gspread's name)
        self.formats.append((ranges, format))

    def freeze(self, rows: int) -> None:
        self.frozen = rows

    # helpers for the tests: what a person does in the sheet
    def type_row(self, *cells: object) -> None:
        self.cells.append([typed(c) for c in cells])

    def find(self, transaction_id: str) -> int:
        return next(i for i, row in enumerate(self.cells) if row and row[0] == transaction_id)


def typed(value: object) -> object:
    """What USER_ENTERED does: '=1+1 stays text without the quote, numbers become numbers."""
    if isinstance(value, str):
        if value.startswith("'"):
            return value[1:]
        if re.fullmatch(r"-?\d+(\.\d+)?", value):
            return float(value)
        if re.fullmatch(r"\d{1,2}-\d{1,2}", value):
            return f"{value}-2026"
    return value


class FakeSpreadsheet:
    def __init__(self, spreadsheet_id: str = "sheet-1") -> None:
        self.id, self.title = spreadsheet_id, "My expenses"
        self.tabs: dict[str, FakeWorksheet] = {}
        self.batches: list[dict] = []

    def worksheet(self, title: str) -> FakeWorksheet:
        if title not in self.tabs:
            raise gspread.WorksheetNotFound(title)
        return self.tabs[title]

    def add_worksheet(self, title: str, rows: int, cols: int) -> FakeWorksheet:
        self.tabs[title] = FakeWorksheet(title, len(self.tabs) + 1)
        return self.tabs[title]

    def batch_update(self, body: dict) -> None:
        self.batches.append(body)


@pytest.fixture
def db() -> Database:
    database = Database(":memory:")
    yield database
    database.close()


@pytest.fixture
def spreadsheet() -> FakeSpreadsheet:
    return FakeSpreadsheet()


@pytest.fixture(scope="session")
def tk_root():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display available")
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def window(tk_root):
    import tkinter as tk

    top = tk.Toplevel(tk_root)
    top.withdraw()
    yield top
    top.destroy()
    gc.collect()  # free the test's Tk variables now, on the main thread
