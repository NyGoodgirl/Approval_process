"""Check the "View records" Excel for WIDE sources, in memory only (no upload, no file on disk).

  .venv/bin/python sandbox/_verify_excel_export.py

Reads the permanent NON_SAP_UPPC snapshot (cycle 2026-11) and the column lists of both wide
snapshot tables. Read-only.
"""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from _db import connect  # noqa: E402
import sharepoint_export as sx  # noqa: E402
import wide_layout as wl  # noqa: E402

_ok, _bad = [], []


def check(name, cond, detail=""):
    (_ok if cond else _bad).append(name)
    print(f"  {'PASS' if cond else 'FAIL'} {name} {detail}")


def main() -> int:
    from openpyxl import load_workbook

    conn = connect()
    cur = conn.cursor()
    os.environ.pop("EXPORT_HIDE_COLUMNS", None)
    hidden = {c.lower() for c in sx._DEFAULT_HIDDEN}

    # 1) hidden columns are left out for both shapes, everything else stays, order is kept
    for system in ("NON_SAP", "SAP"):
        cols = wl.snapshot_data_columns(cur, system)
        vis = sx.visible_columns(cols)
        present = [c for c in cols if c.lower() in hidden]
        check(f"{system}: no hidden column left", not [c for c in vis if c.lower() in hidden])
        check(f"{system}: only hidden ones removed", len(vis) == len(cols) - len(present),
              f"({len(cols)} -> {len(vis)}, hidden present: {len(present)})")
        check(f"{system}: order kept", vis == [c for c in cols if c in vis])
        check(f"{system}: key columns still exported",
              "scg_employee_id" in vis and "first_name_english" in vis)

    # 2) the override
    os.environ["EXPORT_HIDE_COLUMNS"] = "-"
    check("EXPORT_HIDE_COLUMNS=- hides nothing", sx.visible_columns(["salary", "tax_id", "x"]) == ["salary", "tax_id", "x"])
    os.environ["EXPORT_HIDE_COLUMNS"] = "Salary, first_name_english"
    check("EXPORT_HIDE_COLUMNS replaces the default (case-insensitive)",
          sx.visible_columns(["salary", "tax_id", "first_name_english", "x"]) == ["tax_id", "x"])
    os.environ.pop("EXPORT_HIDE_COLUMNS", None)

    # 3) the real file for the permanent test source (built in memory)
    cols, rows = sx._read_snapshot_rows(conn, "NON_SAP_UPPC", "6590", "2026-11")
    check("snapshot rows read", len(rows) == 111, f"({len(rows)})")
    check("sensitive columns not in the file", not ({c.lower() for c in cols} & hidden),
          f"({sorted({c.lower() for c in cols} & hidden)})")
    blob = sx.build_xlsx(cols, rows)
    wb = load_workbook(io.BytesIO(blob))
    ws = wb["records"]
    header = [c.value for c in ws[1]]
    check("sheet 'records' header matches columns", header == list(cols))
    check("one data row per employee", ws.max_row == 1 + len(rows), f"({ws.max_row - 1})")
    check("header frozen and bold", ws.freeze_panes == "A2" and ws["A1"].font.bold is True)
    check("values survive (first employee id)",
          ws.cell(row=2, column=header.index("scg_employee_id") + 1).value == rows[0][cols.index("scg_employee_id")])
    print(f"  file size: {len(blob) / 1024:.0f} KB, {len(header)} columns")

    # 4) text starting with '=' must stay text
    evil = sx.build_xlsx(["a", "b"], [["=1+1", "=HYPERLINK(\"http://x\",\"y\")"], ["plain", "-5"]])
    ws2 = load_workbook(io.BytesIO(evil))["records"]
    check("'=...' cells are text, not formulas",
          ws2["A2"].data_type == "s" and ws2["A2"].value == "=1+1" and ws2["B2"].data_type == "s")
    check("normal cells untouched", ws2["A3"].value == "plain")

    # 5) the old 6-column layout still builds (CANONICAL sources)
    old = sx.build_xlsx(["business_key", "record_name", "record_status", "effective_date",
                         "attributes_json", "source_as_of"], [["E1", "Alice", "Active", None, None, None]])
    check("canonical layout still builds", load_workbook(io.BytesIO(old))["records"]["B2"].value == "Alice")

    conn.close()
    print(f"\n{len(_ok)} passed, {len(_bad)} failed")
    return 0 if not _bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
