"""Reports: a formatted Excel workbook with real Excel charts, and CSV/JSON exports.

The workbook has three sheets:
- Summary:      the month by category against the budget, with a pie chart; over-budget rows in red
- Months:       income, spending and savings for the last 12 months, with a column chart
- Transactions: every transaction of the month, as an Excel table you can filter and sort
"""

from __future__ import annotations

import csv
import json
from calendar import month_name
from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.chart import BarChart, PieChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

from .db import Database, month_range
from .models import THREE_DECIMALS, Kind, Transaction

NAVY = "1F4E79"
HEADER_FILL = PatternFill("solid", fgColor=NAVY)
HEADER_FONT = Font(bold=True, color="FFFFFF")
RED_FILL = PatternFill("solid", fgColor="FDE2E2")
GREEN_FILL = PatternFill("solid", fgColor="DCFCE7")
THIN = Side(style="thin", color="D1D5DB")


def money_format(currency: str) -> str:
    decimals = "0.000" if currency in THREE_DECIMALS else "0.00"
    currency = currency.replace('"', "")
    return f'#,##{decimals} "{currency}";[Red]-#,##{decimals} "{currency}"' if currency else f"#,##{decimals}"


def month_title(year: int, month: int) -> str:
    return f"{month_name[month]} {year}"


def excel_report(db: Database, year: int, month: int, path: Path) -> Path:
    currency = db.currency
    money = money_format(currency)
    workbook = Workbook()
    _summary_sheet(workbook.active, db, year, month, money)
    _months_sheet(workbook.create_sheet("Months"), db, year, month, money)
    _transactions_sheet(workbook.create_sheet("Transactions"), db.month(year, month), money)
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    return path


def _text(cell):
    """Keep a cell's text as text: openpyxl would turn text starting with "=" into a live formula."""
    if isinstance(cell.value, str):
        cell.data_type = "s"
    return cell


def _summary_sheet(sheet, db: Database, year: int, month: int, money: str) -> None:
    sheet.title = "Summary"
    summary = db.summary(year, month)
    sheet["A1"] = f"Spending in {month_title(year, month)}"
    sheet["A1"].font = Font(bold=True, size=16, color=NAVY)
    rows = [("Income", summary.income), ("Spent", summary.expenses), ("Saved", summary.balance)]
    for offset, (label, value) in enumerate(rows):
        sheet.cell(3 + offset, 1, label).font = Font(bold=True)
        cell = sheet.cell(3 + offset, 2, float(value))
        cell.number_format = money
        if label == "Saved":
            cell.fill = GREEN_FILL if value >= 0 else RED_FILL

    top = 8
    headers = ["Category", "Spent", "Budget", "Left", "% of budget", "Transactions"]
    _header(sheet, top, headers)
    for index, total in enumerate(summary.categories, start=top + 1):
        _text(sheet.cell(index, 1, total.category))
        sheet.cell(index, 2, float(total.spent)).number_format = money
        if total.budget is not None:
            sheet.cell(index, 3, float(total.budget)).number_format = money
            sheet.cell(index, 4, f"=C{index}-B{index}").number_format = money  # a live Excel formula
            sheet.cell(index, 5, f"=IF(C{index}=0,\"\",B{index}/C{index})").number_format = "0%"
            if total.budget and total.spent > total.budget:
                for column in range(1, 7):
                    sheet.cell(index, column).fill = RED_FILL
        sheet.cell(index, 6, total.count)
        for column in range(1, 7):
            sheet.cell(index, column).border = Border(bottom=THIN)
    last = top + len(summary.categories)
    total_row = last + 1
    sheet.cell(total_row, 1, "Total").font = Font(bold=True)
    sheet.cell(total_row, 2, f"=SUM(B{top + 1}:B{last})" if summary.categories else 0).number_format = money
    sheet.cell(total_row, 2).font = Font(bold=True)
    _widths(sheet, [24, 16, 16, 16, 13, 13])
    sheet.freeze_panes = sheet.cell(top + 1, 1)

    if summary.categories and summary.expenses:
        chart = PieChart()
        chart.title = "Where the money went"
        spent_rows = [i for i, c in enumerate(summary.categories, start=top + 1) if c.spent > 0]
        chart.add_data(Reference(sheet, min_col=2, min_row=top, max_row=spent_rows[-1]), titles_from_data=True)
        chart.set_categories(Reference(sheet, min_col=1, min_row=top + 1, max_row=spent_rows[-1]))
        chart.dataLabels = DataLabelList()
        chart.dataLabels.showPercent = True
        chart.height, chart.width = 9, 13
        sheet.add_chart(chart, "H3")


def _months_sheet(sheet, db: Database, year: int, month: int, money: str) -> None:
    _header(sheet, 1, ["Month", "Income", "Spent", "Saved"])
    trend = db.trend(year, month, 12)
    for index, summary in enumerate(trend, start=2):
        sheet.cell(index, 1, f"{month_name[summary.month][:3]} {summary.year}")
        sheet.cell(index, 2, float(summary.income)).number_format = money
        sheet.cell(index, 3, float(summary.expenses)).number_format = money
        sheet.cell(index, 4, f"=B{index}-C{index}").number_format = money
    _widths(sheet, [14, 16, 16, 16])
    chart = BarChart()
    chart.title = "Income and spending per month"
    chart.add_data(Reference(sheet, min_col=2, max_col=3, min_row=1, max_row=len(trend) + 1), titles_from_data=True)
    chart.set_categories(Reference(sheet, min_col=1, min_row=2, max_row=len(trend) + 1))
    chart.y_axis.numFmt = "#,##0"
    chart.height, chart.width = 9, 20
    sheet.add_chart(chart, "F2")


def _transactions_sheet(sheet, transactions: list[Transaction], money: str) -> None:
    headers = ["Date", "Type", "Category", "Description", "Account", "Amount"]
    _header(sheet, 1, headers)
    for index, t in enumerate(sorted(transactions, key=lambda t: t.date), start=2):
        sheet.cell(index, 1, t.date).number_format = "yyyy-mm-dd"
        sheet.cell(index, 2, t.kind.label)
        _text(sheet.cell(index, 3, t.category))
        _text(sheet.cell(index, 4, t.description))
        _text(sheet.cell(index, 5, t.account))
        sheet.cell(index, 6, float(t.signed)).number_format = money
    _widths(sheet, [12, 10, 22, 40, 14, 16])
    sheet.freeze_panes = "A2"
    if transactions:  # an Excel table: filter and sort buttons, banded rows
        table = Table(displayName="Transactions", ref=f"A1:F{len(transactions) + 1}")
        table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
        sheet.add_table(table)


def _header(sheet, row: int, headers: list[str]) -> None:
    for column, title in enumerate(headers, start=1):
        cell = sheet.cell(row, column, title)
        cell.font, cell.fill = HEADER_FONT, HEADER_FILL
        cell.alignment = Alignment(horizontal="center")


def _widths(sheet, widths: list[int]) -> None:
    for column, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width


# --------------------------------------------------------------------------- plain exports

FIELDS = ["id", "date", "type", "category", "description", "account", "amount"]


def csv_text(value: str) -> str:
    """Text Excel shows as typed when it opens the CSV: one that starts like a formula gets a leading '."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def export(db: Database, path: Path, start: date | None = None, end: date | None = None) -> Path:
    """Transactions as CSV (opens in Excel) or JSON. Expenses are negative amounts."""
    rows = [{"id": t.id, "date": t.date.isoformat(), "type": t.kind.label, "category": t.category,
             "description": t.description, "account": t.account, "amount": str(t.signed)}
            for t in reversed(db.transactions(start, end))]
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".json":
        path.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    elif path.suffix.lower() == ".csv":
        with open(path, "w", newline="", encoding="utf-8-sig") as handle:  # utf-8-sig: Excel shows Arabic right
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            text_fields = ("category", "description", "account")
            writer.writerows({k: csv_text(v) if k in text_fields else v for k, v in row.items()} for row in rows)
    elif path.suffix.lower() == ".xlsx":
        if start is None:
            raise ValueError("Choose a month for an Excel report")
        return excel_report(db, start.year, start.month, path)
    else:
        raise ValueError("Export to a .xlsx, .csv or .json file")
    return path


def month_export(db: Database, year: int, month: int, path: Path) -> Path:
    return export(db, path, *month_range(year, month))


__all__ = ["excel_report", "export", "month_export", "Kind"]
