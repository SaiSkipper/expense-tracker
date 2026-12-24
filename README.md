# Expense Tracker

[![tests](https://github.com/SaiSkipper/expense-tracker/actions/workflows/tests.yml/badge.svg)](https://github.com/SaiSkipper/expense-tracker/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-blue)

A desktop app and command-line tool to see where your money goes. Add what you spend, or import a bank statement,
set a monthly budget per category, get a formatted Excel report with charts, and sync both ways with a Google Sheet
so you can add expenses from your phone.

![Dashboard](docs/screenshots/dashboard.png)

## Features

- **Bank statement import (CSV and Excel).** Each bank formats its export differently, so the importer finds the
  columns itself:
  - account details above the header
  - one signed *Amount* column, or separate *Debit* and *Credit* columns, also when the header names the currency
    (`Amount (JOD)`, `Paid out (£)`)
  - amounts such as `JOD -12.50`, `(12.50)`, `12.50 DR` and `1.250,00`
  - Arabic headers, month names and digits
  - Windows-1256 encoded files
  - semicolon separators and decimal commas
  - real Excel dates

  It decides whether `05/11/2026` means the 5th of November or the 11th of May by looking at the whole file. It
  skips anything already imported (but keeps two equal purchases made on one day), and it shows a preview before
  saving.
- **Automatic categories.** `POS 4411 CAREEM RIDE AMMAN` becomes *Transport* and `راتب شهر 11` becomes *Salary*.
  When you correct a category, the app remembers it for that shop from then on.
- **Monthly budgets.** Each category gets a progress bar that turns orange at 80% and red when you go over. The
  dashboard tells you which budgets were broken.
- **Excel report** (openpyxl), with three sheets:
  - *Summary*: the month by category against the budgets, a pie chart, over-budget rows in red, and live formulas
  - *Months*: 12 months of income and spending, with a column chart
  - *Transactions*: an Excel table you can filter and sort
- **Two-way Google Sheets sync** (gspread). Rows you add or edit in the sheet come into the app, and the app's
  changes go to the sheet. A *Summary* tab shows the current month. For the details, see
  [How the sync works](#how-the-sync-works).
- **CSV / JSON export.** The CSV opens in Excel with Arabic text intact.
- **Exact money.** Amounts are stored as whole thousandths (fils) in SQLite, so 0.1 + 0.2 is exactly 0.3.

| Add an expense | Import preview | Budgets |
|---|---|---|
| ![Add](docs/screenshots/add.png) | ![Import](docs/screenshots/import.png) | ![Budgets](docs/screenshots/budgets.png) |

## Download for Windows

**[Download ExpenseTracker-windows.zip](https://github.com/SaiSkipper/expense-tracker/releases/latest/download/ExpenseTracker-windows.zip)**,
extract it and start `ExpenseTracker.exe`. Python is not needed.

The program is built from this code by [GitHub Actions](.github/workflows/release.yml), but it is not signed with a
paid certificate. Windows may warn about it, and Smart App Control refuses to start it. If so, use Python as below.

## Install

You need Python 3.10 or newer.

```bash
git clone https://github.com/SaiSkipper/expense-tracker.git
cd expense-tracker
pip install -e .
```

## Desktop app

```bash
expense-tracker-app          # or: python -m expense_tracker.gui   (on Windows you can double-click app.pyw)
```

On the first start, press **Try with example data** to see the app with four months of made-up spending. The
example data goes into a temporary database that is removed when you leave the example. To see a real statement,
press **Import a bank statement…** and choose [`sample_data/bank_statement.csv`](sample_data/bank_statement.csv).

- Click a category on the right to show only its transactions.
- Double-click a row to edit it.
- Press <kbd>Delete</kbd> to remove the selected row.

## Command line

```bash
expense-tracker import sample_data/bank_statement.csv --dry-run   # see what would be imported
expense-tracker import sample_data/bank_statement.csv
expense-tracker add 4.5 "Starbucks latte"                         # category guessed: Restaurants & Cafés
expense-tracker add 950 "Salary December" --income
expense-tracker budget Groceries 150
expense-tracker month 2026-11                                     # summary with budget bars
expense-tracker list 2026-11 --search careem
expense-tracker report november.xlsx --month 2026-11              # Excel report with charts
expense-tracker export all.csv
expense-tracker demo                                              # try everything on example data
```

```
November 2026
  Income      1,130.00 JOD
  Spent         731.12 JOD
  Saved        +398.88 JOD

  Rent                      300.00 JOD  of 300.00 JOD      ████████████████████
  Groceries                 130.85 JOD  of 150.00 JOD      █████████████████░░░
  Transport                  52.35 JOD
  Other                      40.00 JOD
  ...
```

Your data is stored in `~/.expense-tracker/expenses.db`. To use another file, pass `--db FILE`.

## Google Sheets

The app signs in to Google as a **service account**. This is a robot Google account that has a key file. You share
your sheet with the robot, and it can only see sheets that are shared with it.

1. Open the [Google Cloud console](https://console.cloud.google.com/).
2. Create a project, then turn on the
   [Google Sheets API](https://console.cloud.google.com/apis/library/sheets.googleapis.com).
3. Go to [Service accounts](https://console.cloud.google.com/iam-admin/serviceaccounts) and create a service
   account.
4. Open the service account, go to **Keys → Add key → JSON**, and download the key file.
5. Create a Google Sheet. Press **Share** and add the service account's e-mail address
   (`…@….iam.gserviceaccount.com`, shown in the app) as **Editor**.
6. In the app, press **Google Sheets…**, choose the key file, paste the sheet's link, and press **Save and sync now**.
   From the command line, run this instead:

   ```bash
   expense-tracker connect --key path/to/key.json --sheet "https://docs.google.com/spreadsheets/d/…"
   expense-tracker sync
   ```

The key file is copied next to the database, so moving or deleting the download does not break the sync. **Never
commit the key file:** `.gitignore` already leaves out `google-key.json` and `*key*.json`.

![Google Sheets](docs/screenshots/sheets.png)

### How the sync works

Each row carries the transaction's ID in column A. At every sync the app compares three versions of each row: the
app's, the sheet's, and how the row looked after the last sync. From that it knows who changed what:

| In the sheet | In the app | Result |
|---|---|---|
| new row (no ID), or a copied row | – | added to the app |
| edited | unchanged | the edit is copied to the app |
| edited | edited | the app's version wins |
| row deleted | unchanged | deleted in the app |
| row deleted | edited | kept, and written back to the sheet |
| – | deleted | the row is removed from the sheet |
| every row gone at once | – | taken for an accident: nothing is deleted, the rows are put back |
| unreadable, e.g. "abc" as the amount | – | kept, with a note in the *Note* column saying what to fix |

The sheet is written in a single request, and the app changes only after Google has accepted it. A connection that
drops half-way loses nothing: the next sync carries on.

The data is protected in two more ways:

- Text and IDs are written as text, so a formula never runs and Google Sheets cannot turn `0012` or `3-4` into a
  number or a date.
- *Type* and *Category* get drop-down lists.

## Project layout

```
expense_tracker/
  models.py      Transaction, categories, parsing and formatting amounts
  categorize.py  category rules (English and Arabic) and learned corrections
  db.py          SQLite storage, month summaries, budgets
  importer.py    reading bank statements from CSV and Excel
  report.py      Excel report with charts; CSV/JSON export
  sheets.py      Google Sheets sync (three-way merge)
  demo.py        example data
  cli.py         command line
  gui.py         desktop app (Tkinter)
tests/           pytest; the Google Sheets tests use a fake sheet, so they need no internet
```

## Tests

```bash
pip install -e ".[dev]"
pytest
```

GitHub Actions runs the tests on Windows and Ubuntu with Python 3.10, 3.12, 3.13 and 3.14. It also imports the sample
statement and builds a report.

## License

MIT, see [LICENSE](LICENSE).
