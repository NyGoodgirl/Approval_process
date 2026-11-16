"""Manage approver — the single place to set who approves, via routing_rule.

Change an approver by editing approval.routing_rule and the next send_card run
picks up the new value automatically; no job or scheduler changes needed. Each
rule is keyed by (source_key, routing_value), one approver per company.

actions:
  show            : list rules (optionally filtered by --source-key)
  change-approver : swap approver_upn (and object_id) on an existing rule
  add             : add a new rule (needs --target-table)
  set-active      : turn a rule on (active=1)
  set-inactive    : turn a rule off (active=0); the sender skips it

All queries are parameterized and keys are trimmed before store/lookup. Change
history isn't kept yet in the POC; only the latest updated_at is tracked.

Run:
  py src/manage_approver.py show
  py src/manage_approver.py show --source-key HR_POSITION
  py src/manage_approver.py change-approver --source-key HR_POSITION --routing-value 1000 \
     --approver-upn new.person@contoso.com [--object-id <guid>] [--changed-by me@x]
  py src/manage_approver.py add --source-key HR_POSITION --routing-value 2000 \
     --approver-upn boss@contoso.com --target-table dbo.hr_position_target [--object-id <guid>]
  py src/manage_approver.py set-inactive --source-key HR_POSITION --routing-value 2000
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))

from _db import connect  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_RULE = f"[{_SCHEMA}].[routing_rule]"
_REG = f"[{_SCHEMA}].[source_registry]"

_RULE_COLS = ("source_key", "routing_value", "approver_upn", "approver_object_id",
              "target_table", "active", "updated_at")
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_TABLE_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){1,2}")


def _t(v: Optional[str]) -> Optional[str]:
    return v.strip() if isinstance(v, str) else v


def _get_rule(conn, source_key: str, routing_value: str) -> Optional[Dict[str, Any]]:
    cur = conn.cursor()
    cur.execute(
        f"SELECT {', '.join(_RULE_COLS)} FROM {_RULE} "
        "WHERE source_key = ? AND routing_value = ?",
        _t(source_key), _t(routing_value),
    )
    row = cur.fetchone()
    return dict(zip(_RULE_COLS, row)) if row else None


def _list_rules(conn, source_key: Optional[str]) -> List[Dict[str, Any]]:
    cur = conn.cursor()
    if source_key:
        cur.execute(
            f"SELECT {', '.join(_RULE_COLS)} FROM {_RULE} WHERE source_key = ? "
            "ORDER BY source_key, routing_value",
            _t(source_key),
        )
    else:
        cur.execute(
            f"SELECT {', '.join(_RULE_COLS)} FROM {_RULE} "
            "ORDER BY source_key, routing_value"
        )
    return [dict(zip(_RULE_COLS, r)) for r in cur.fetchall()]


def _validate_keys(source_key: str, routing_value: str) -> None:
    if not _SAFE_ID.fullmatch(source_key):
        raise SystemExit(f"source_key ไม่ปลอดภัย: {source_key!r}")
    # routing_value ยืดหยุ่นกว่า key id แต่กันช่องว่างท้าย
    if not routing_value or routing_value != routing_value.strip():
        raise SystemExit(f"routing_value ไม่ถูกต้อง (ว่าง/มี space ท้าย): {routing_value!r}")


def show(conn, source_key: Optional[str]) -> Dict[str, Any]:
    rules = _list_rules(conn, source_key)
    for r in rules:
        r["updated_at"] = str(r["updated_at"])
    return {"action": "show", "count": len(rules), "rules": rules}


def change_approver(conn, *, source_key: str, routing_value: str, approver_upn: str,
                    object_id: Optional[str], changed_by: Optional[str]) -> Dict[str, Any]:
    _validate_keys(source_key, routing_value)
    if not approver_upn or not approver_upn.strip():
        raise SystemExit("ต้องระบุ --approver-upn")
    current = _get_rule(conn, source_key, routing_value)
    if current is None:
        raise SystemExit(
            f"ไม่พบ rule สำหรับ source_key={source_key}, routing_value={routing_value} "
            "(ใช้ action 'add' เพื่อสร้างใหม่)"
        )
    old = current["approver_upn"]
    # ถ้าส่ง object_id ใหม่มาก็ใช้ตัวใหม่ ไม่งั้นคงเดิม
    new_obj = object_id if object_id is not None else current.get("approver_object_id")
    cur = conn.cursor()
    cur.execute(
        f"UPDATE {_RULE} SET approver_upn = ?, approver_object_id = ?, "
        "updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) WHERE source_key = ? AND routing_value = ?",
        _t(approver_upn), (_t(new_obj) if new_obj else None),
        _t(source_key), _t(routing_value),
    )
    conn.commit()
    return {"action": "change-approver", "source_key": source_key,
            "routing_value": routing_value, "old_approver": old,
            "new_approver": approver_upn.strip(), "object_id": new_obj,
            "changed_by": changed_by,
            "note": "sender รอบถัดไปจะส่งหา approver คนใหม่อัตโนมัติ"}


def add(conn, *, source_key: str, routing_value: str, approver_upn: str,
        target_table: str, object_id: Optional[str]) -> Dict[str, Any]:
    _validate_keys(source_key, routing_value)
    if not approver_upn or not approver_upn.strip():
        raise SystemExit("ต้องระบุ --approver-upn")
    if not _TABLE_PATTERN.fullmatch(target_table or ""):
        raise SystemExit(f"--target-table ไม่ปลอดภัย: {target_table!r}")
    # ต้องมี source_key ใน source_registry ก่อนเพราะติด FK
    cur = conn.cursor()
    cur.execute(f"SELECT COUNT(*) FROM {_REG} WHERE source_key = ?", _t(source_key))
    if cur.fetchone()[0] == 0:
        raise SystemExit(
            f"ยังไม่มี source_key={source_key} ใน source_registry (ต้อง seed source ก่อน FK)"
        )
    if _get_rule(conn, source_key, routing_value) is not None:
        raise SystemExit("rule นี้มีอยู่แล้ว (ใช้ change-approver เพื่อแก้)")
    cur.execute(
        f"INSERT INTO {_RULE} "
        "(source_key, routing_value, approver_upn, approver_object_id, target_table, active) "
        "VALUES (?, ?, ?, ?, ?, 1)",
        _t(source_key), _t(routing_value), _t(approver_upn),
        (_t(object_id) if object_id else None), target_table,
    )
    conn.commit()
    return {"action": "add", "source_key": source_key, "routing_value": routing_value,
            "approver_upn": approver_upn.strip(), "target_table": target_table,
            "object_id": object_id, "active": True}


def set_active(conn, *, source_key: str, routing_value: str, active: bool) -> Dict[str, Any]:
    _validate_keys(source_key, routing_value)
    if _get_rule(conn, source_key, routing_value) is None:
        raise SystemExit("ไม่พบ rule นี้")
    cur = conn.cursor()
    cur.execute(
        f"UPDATE {_RULE} SET active = ?, updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) "
        "WHERE source_key = ? AND routing_value = ?",
        (1 if active else 0), _t(source_key), _t(routing_value),
    )
    conn.commit()
    return {"action": "set-active" if active else "set-inactive",
            "source_key": source_key, "routing_value": routing_value, "active": active}


def main() -> int:
    ap = argparse.ArgumentParser(description="จัดการผู้อนุมัติที่ routing_rule")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_show = sub.add_parser("show", help="ลิสต์ rule")
    p_show.add_argument("--source-key", default=None)

    p_chg = sub.add_parser("change-approver", help="เปลี่ยนผู้อนุมัติของ rule เดิม")
    p_chg.add_argument("--source-key", required=True)
    p_chg.add_argument("--routing-value", required=True)
    p_chg.add_argument("--approver-upn", required=True)
    p_chg.add_argument("--object-id", default=None)
    p_chg.add_argument("--changed-by", default=None)

    p_add = sub.add_parser("add", help="เพิ่ม rule ใหม่")
    p_add.add_argument("--source-key", required=True)
    p_add.add_argument("--routing-value", required=True)
    p_add.add_argument("--approver-upn", required=True)
    p_add.add_argument("--target-table", required=True)
    p_add.add_argument("--object-id", default=None)

    p_on = sub.add_parser("set-active", help="เปิด rule")
    p_on.add_argument("--source-key", required=True)
    p_on.add_argument("--routing-value", required=True)

    p_off = sub.add_parser("set-inactive", help="ปิด rule")
    p_off.add_argument("--source-key", required=True)
    p_off.add_argument("--routing-value", required=True)

    a = ap.parse_args()
    conn = connect()
    try:
        if a.cmd == "show":
            result = show(conn, a.source_key)
        elif a.cmd == "change-approver":
            result = change_approver(conn, source_key=a.source_key,
                                     routing_value=a.routing_value,
                                     approver_upn=a.approver_upn, object_id=a.object_id,
                                     changed_by=a.changed_by)
        elif a.cmd == "add":
            result = add(conn, source_key=a.source_key, routing_value=a.routing_value,
                         approver_upn=a.approver_upn, target_table=a.target_table,
                         object_id=a.object_id)
        elif a.cmd == "set-active":
            result = set_active(conn, source_key=a.source_key,
                                routing_value=a.routing_value, active=True)
        elif a.cmd == "set-inactive":
            result = set_active(conn, source_key=a.source_key,
                                routing_value=a.routing_value, active=False)
        else:  # pragma: no cover
            raise SystemExit(f"unknown command: {a.cmd}")
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
