"""Read approval config (source_registry and routing_rule) from Azure SQL.

The send and resend flows use this to resolve a (source_key, routing_value) pair
to its approver and target table, and a source_key to its source details. Every
query is parameterized and keys are trimmed before lookup.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

_SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _validate_table_name(name: str) -> None:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){1,2}", name):
        raise ValueError("table_name must be a safe two- or three-part identifier.")


def _t(v: Optional[str]) -> Optional[str]:
    return v.strip() if isinstance(v, str) else v


_REG_COLS = ("source_key", "source_system", "source_table", "staging_table",
             "routing_col", "id_col", "approval_type", "active", "status_col")

# ตรวจชื่อ table/column จาก config ให้ปลอดภัยก่อนเอาไปประกอบ query
_IDENT_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){0,2}$")
_RULE_COLS = ("source_key", "routing_value", "approver_upn", "approver_object_id",
              "admin_upn", "admin_object_id", "target_table", "active",
              "source_system", "company_name", "company_short_name")


class ConfigStore:
    """Read source_registry and routing_rule from the approval schema."""

    def __init__(self, conn: Any, schema: str = "approval") -> None:
        _validate_table_name(f"{schema}.source_registry")
        self._conn = conn
        self._reg = f"[{schema}].[source_registry]"
        self._rule = f"[{schema}].[routing_rule]"

    def get_source(self, source_key: str) -> Optional[Dict[str, Any]]:
        """Return one active row from source_registry, or None."""
        cur = self._conn.cursor()
        cur.execute(
            f"SELECT {', '.join(_REG_COLS)} FROM {self._reg} "
            "WHERE source_key = ? AND active = 1",
            _t(source_key),
        )
        row = cur.fetchone()
        return dict(zip(_REG_COLS, row)) if row else None

    def resolve_routing(self, source_key: str, routing_value: str) -> Optional[Dict[str, Any]]:
        """Return the active approver and target for the pair, or None."""
        cur = self._conn.cursor()
        cur.execute(
            f"SELECT {', '.join(_RULE_COLS)} FROM {self._rule} "
            "WHERE source_key = ? AND routing_value = ? AND active = 1",
            _t(source_key), _t(routing_value),
        )
        row = cur.fetchone()
        return dict(zip(_RULE_COLS, row)) if row else None

    def resolve_card_context(self, source_key: str, routing_value: str) -> Optional[Dict[str, Any]]:
        """Combine source and routing into the one context needed to build a card.

        Returns None if either the source or the routing is missing, so the
        caller can report a clear error.
        """
        src = self.get_source(source_key)
        if src is None:
            return None
        rule = self.resolve_routing(source_key, routing_value)
        if rule is None:
            return None
        return {
            "source_key": src["source_key"],
            # SAP / NON_SAP ต่อบริษัท (routing_rule) ถ้าไม่ตั้งใช้ค่าของ source
            "source_system": rule.get("source_system") or src["source_system"],
            "source_table": src["source_table"],
            "routing_col": src["routing_col"],
            "approval_type": src["approval_type"],
            "status_col": src.get("status_col"),
            "routing_value": rule["routing_value"],
            "approver_upn": rule["approver_upn"],
            "approver_object_id": rule["approver_object_id"],
            "admin_upn": rule.get("admin_upn"),
            "admin_object_id": rule.get("admin_object_id"),
            "target_table": rule["target_table"],
            # ชื่อบริษัทจาก routing_rule (seed จาก data/Companycode-name.xlsx)
            "company_name": (rule.get("company_name") or "").strip(),
            "company_short_name": (rule.get("company_short_name") or "").strip(),
        }

    def count_by_status(self, source_key: str, routing_value: str) -> Dict[str, int]:
        """Count rows in source_table grouped by status for this routing_value.

        The table, routing, and status column names all come from
        source_registry rather than being hardcoded. Returns {} if no status
        column is configured. Those names are validated as safe identifiers
        before building the query, and routing_value is passed as a parameter.
        """
        src = self.get_source(source_key)
        if src is None:
            return {}
        source_table = (src.get("source_table") or "").strip()
        routing_col = (src.get("routing_col") or "").strip()
        status_col = (src.get("status_col") or "").strip()
        if not (source_table and routing_col and status_col):
            return {}
        for ident in (source_table, routing_col, status_col):
            if not _IDENT_PATTERN.fullmatch(ident):
                raise ValueError(f"unsafe identifier from config: {ident!r}")
        q = ".".join(f"[{p}]" for p in source_table.split("."))
        cur = self._conn.cursor()
        cur.execute(
            f"SELECT [{status_col}] AS st, COUNT(*) AS n FROM {q} "
            f"WHERE [{routing_col}] = ? GROUP BY [{status_col}]",
            _t(routing_value),
        )
        return {str(r[0]): int(r[1]) for r in cur.fetchall()}
