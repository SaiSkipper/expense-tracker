"""What ExpenseTracker.exe runs: the app, or, with --check FOLDER, a quick try-out of the packed program.

The release workflow runs the check before it publishes, because a packed program can miss a file
that is there when the same code runs from its folder.
"""

import sys
import traceback
from datetime import date
from pathlib import Path


def check(folder: Path) -> None:
    import tkinter as tk

    import gspread  # noqa: F401  (for Google Sheets; must be packed too)

    from expense_tracker import demo, gui, report
    from expense_tracker.db import Database

    database = Database(folder / "test.db")
    demo.fill_demo(database, date(2026, 3, 20))
    if not report.excel_report(database, 2026, 3, folder / "report.xlsx").stat().st_size:
        raise RuntimeError("no Excel report was made")
    root = tk.Tk()
    gui.App(root, folder / "test.db")
    root.update()
    root.destroy()


def main() -> int:
    if sys.argv[1:2] != ["--check"]:
        from expense_tracker.gui import main as start

        start()
        return 0
    folder = Path(sys.argv[2])
    folder.mkdir(parents=True, exist_ok=True)
    try:
        check(folder)
    except BaseException:  # a packed window has no console, so the reason goes to a file
        (folder / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        return 1
    (folder / "ok.txt").write_text("ok", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
