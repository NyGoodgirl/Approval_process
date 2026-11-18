"""Check and register a WIDE source in approval.source_registry.

Shared by scripts/register_wide_source.py and the SharePoint sync (auto-registration).

check_registration() reads only. It refuses a source whose hr view does not match the wide
snapshot and target tables of its system, so a source that would fail when the card is sent
is stopped here with a readable reason.
register() inserts the registry row when it is absent; it never overwrites an existing row
and does not commit (the caller does).
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

import wide_layout as wl

_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_VIEW = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")
_ID = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SYSTEMS = ("NON_SAP", "SAP")


class RegistrationError(Exception):
    """The source cannot be registered; the message says why."""


def check_registration(cur, source_key: str, system: str, view: str, id_col: str) -> int:
    """Raise RegistrationError unless the hr view matches the wide tables of the system.

    Returns the number of data columns that will be copied.
    """
    if not _KEY.fullmatch(source_key or ""):
        raise RegistrationError(f"source key ไม่ถูกต้อง: {source_key!r}")
    if system not in _SYSTEMS:
        raise RegistrationError(f"system ต้องเป็น NON_SAP หรือ SAP: {system!r}")
    if not _VIEW.fullmatch(view or ""):
        raise RegistrationError(f"ชื่อ view ต้องเป็น schema.name: {view!r}")
    if not _ID.fullmatch(id_col or ""):
        raise RegistrationError(f"id_col ไม่ถูกต้อง: {id_col!r}")
    try:
        data_cols = wl.snapshot_data_columns(cur, system)
        typed = wl.snapshot_data_columns_typed(cur, system)
        wl.check_target_matches(cur, system, [c for c, _ in typed])
        view_q = ".".join(f"[{p}]" for p in view.split("."))
        wl.check_view_matches(cur, view_q, data_cols, id_col)
    except SystemExit as exc:  # wide_layout reports problems with SystemExit(message)
        raise RegistrationError(str(exc)) from None
    return len(data_cols)


def get_registered(cur, source_key: str) -> Optional[Tuple[str, str, str, bool]]:
    """(source_system, src_view, layout, active) of an existing registry row, or None."""
    cur.execute("SELECT source_system, src_view, [layout], active FROM approval.source_registry "
                "WHERE source_key = ?", source_key)
    r = cur.fetchone()
    return (r[0], r[1], r[2], bool(r[3])) if r else None


def register(cur, source_key: str, system: str, view: str, id_col: str, *,
             approval_type: str = "HR", refresh_days: int = 30) -> bool:
    """Insert the registry row if absent. Returns True when a row was inserted. Does not commit."""
    if get_registered(cur, source_key) is not None:
        return False
    cur.execute(
        "INSERT INTO approval.source_registry "
        "(source_key, source_system, source_table, routing_col, id_col, approval_type, "
        " active, src_view, expected_refresh_days, grace_days, [layout]) "
        "VALUES (?, ?, ?, 'company_code', ?, ?, 1, ?, ?, 0, 'WIDE')",
        source_key, system, view, id_col, approval_type, view, refresh_days)
    return True
