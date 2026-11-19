"""Helpers for the WIDE layout: tables that mirror an hr table column by column.

Which tables to use is decided in one place (TABLES). The WIDE tables are dbo.non_sap_target,
dbo.sap_target, approval.approval_snapshot_non_sap and approval.approval_snapshot_sap; the old
7-column tables were renamed to *_old7 (see docs/wide_layout.md).

The column list is read from the snapshot table itself, so adding a column there is
the only change needed to carry a new column through. If the source view no longer
matches the snapshot table (a column added or removed in hr), we stop with a clear
message instead of writing wrong data.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")

# (snapshot table, target table) per source system. These are the final names
# (scripts/cutover_wide_tables.py renamed the *_v2 tables to them).
TABLES = {
    "NON_SAP": (f"[{_SCHEMA}].[approval_snapshot_non_sap]", "[dbo].[non_sap_target]"),
    "SAP": (f"[{_SCHEMA}].[approval_snapshot_sap]", "[dbo].[sap_target]"),
}

# Columns of the snapshot table that are not employee data.
SNAPSHOT_CONTROL = ("snapshot_id", "snapshot_header_id", "cycle_id", "source_key",
                    "company_code", "card_version", "business_key", "source_as_of")
# Columns of the hr view that are load metadata, not employee data.
HR_LOAD_META = ("_log_id", "_load_at")

_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def snapshot_table(system: str) -> str:
    try:
        return TABLES[(system or "").upper()][0]
    except KeyError:
        raise SystemExit(f"source_system ไม่รู้จัก: {system!r} (ต้องเป็น NON_SAP หรือ SAP)") from None


def target_table(system: str) -> str:
    try:
        return TABLES[(system or "").upper()][1]
    except KeyError:
        raise SystemExit(f"source_system ไม่รู้จัก: {system!r} (ต้องเป็น NON_SAP หรือ SAP)") from None


def get_source_cfg(cur, source_key: str) -> Optional[Dict[str, Any]]:
    """Active registry row: src_view, id_col, source_system, layout. None if absent."""
    cur.execute(
        f"SELECT src_view, id_col, source_system, [layout] FROM [{_SCHEMA}].[source_registry] "
        "WHERE source_key = ? AND active = 1", source_key)
    r = cur.fetchone()
    if r is None or not r[0]:
        return None
    return {"src_view": r[0].strip(), "id_col": (r[1] or "").strip(),
            "source_system": (r[2] or "").strip(), "layout": (r[3] or "CANONICAL").strip()}


def table_exists(cur, qualified: str) -> bool:
    cur.execute("SELECT OBJECT_ID(?, N'U')", qualified)
    return cur.fetchone()[0] is not None


def table_columns(cur, qualified: str) -> List[str]:
    """Column names of a table or view in column order."""
    cur.execute(
        "SELECT c.name FROM sys.columns c WHERE c.object_id = OBJECT_ID(?) ORDER BY c.column_id",
        qualified)
    return [r[0] for r in cur.fetchall()]


def snapshot_data_columns(cur, system: str) -> List[str]:
    """Employee-data columns of the wide snapshot table (everything but control columns)."""
    snap = snapshot_table(system)
    if not table_exists(cur, snap):
        raise SystemExit(
            f"ยังไม่มีตาราง snapshot {snap} (สร้างด้วย scripts/gen_wide_ddl.py แล้ว apply SQL)")
    cols = [c for c in table_columns(cur, snap) if c not in SNAPSHOT_CONTROL]
    for c in cols:
        if not _NAME_RE.fullmatch(c):
            raise ValueError(f"unsafe column name in {snap}: {c!r}")
    return cols


# Columns of the wide target table that are not employee data.
TARGET_CONTROL = ("row_sk", "source_key", "company_code", "business_key", "row_hash",
                  "valid_from", "valid_to", "is_active", "row_state", "source_system",
                  "cycle_id", "request_id", "load_batch_key", "loaded_at", "source_as_of",
                  "deleted_at")


def snapshot_data_columns_typed(cur, system: str) -> List[tuple]:
    """[(column, lower-case sql type)] of the wide snapshot data columns, in order."""
    cols = snapshot_data_columns(cur, system)
    cur.execute(
        "SELECT c.name, ty.name FROM sys.columns c "
        "JOIN sys.types ty ON ty.user_type_id = c.user_type_id "
        "WHERE c.object_id = OBJECT_ID(?)", snapshot_table(system))
    types = {r[0]: r[1].lower() for r in cur.fetchall()}
    return [(c, types[c]) for c in cols]


def check_target_matches(cur, system: str, data_cols: List[str]) -> None:
    """Stop if the wide target's data columns differ from the snapshot's."""
    tgt = target_table(system)
    if not table_exists(cur, tgt):
        raise SystemExit(
            f"ยังไม่มีตาราง target {tgt} (สร้างด้วย scripts/gen_wide_ddl.py แล้ว apply SQL)")
    tcols = [c for c in table_columns(cur, tgt) if c not in TARGET_CONTROL]
    missing = sorted(set(data_cols) - set(tcols))
    extra = sorted(set(tcols) - set(data_cols))
    if missing or extra:
        parts = []
        if missing:
            parts.append("target ขาดคอลัมน์: " + ", ".join(missing))
        if extra:
            parts.append("target มีคอลัมน์เกิน: " + ", ".join(extra))
        raise SystemExit(f"{tgt} ไม่ตรงกับตาราง snapshot ({'; '.join(parts)})")


def check_view_matches(cur, src_view: str, data_cols: List[str], id_col: str) -> None:
    """Stop if src_view and the snapshot table disagree on columns.

    Needs: every data column, company_code, _load_at, and id_col.
    Extra columns (other than _log_id / _load_at / company_code) are drift too: they
    would be dropped silently, so we stop and ask for the table to be updated.
    """
    view_cols = table_columns(cur, src_view)
    if not view_cols:
        raise SystemExit(f"หา src_view ไม่เจอใน DB: {src_view}")
    have = set(view_cols)
    need = set(data_cols) | {"company_code", "_load_at"}
    if not id_col or id_col not in have:
        raise SystemExit(f"id_col {id_col!r} ไม่มีใน {src_view} (ตั้งใน source_registry.id_col)")
    missing = sorted(need - have)
    extra = sorted(have - set(data_cols) - set(HR_LOAD_META) - {"company_code"})
    if missing or extra:
        parts = []
        if missing:
            parts.append("ขาดคอลัมน์: " + ", ".join(missing))
        if extra:
            parts.append("มีคอลัมน์เกินที่ snapshot ไม่มี: " + ", ".join(extra))
        raise SystemExit(
            f"{src_view} ไม่ตรงกับตาราง snapshot ({'; '.join(parts)}). "
            "ให้ปรับตารางก่อน (gen_wide_ddl.py) แล้วค่อยส่งการ์ดใหม่")
