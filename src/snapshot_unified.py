"""Monthly snapshot of the final tables: non_sap_target -> NON_SAP_<yyyyMM>,
sap_target -> SAP_<yyyyMM>. Each system is snapshotted and guarded on its own.

Unified version of snapshot.py for the combined non_sap_target table, which
holds many sources. The snapshot key is (source_key, company_code, business_key)
and the guard works on (source_key, routing_value) pairs. Pairs that have been
properly closed are dropped, and a CLOSED result in a closing cycle counts as
complete, same as LOADED. Same four phases, applock, and exit codes as
snapshot.py (0 OK/SKIPPED, 2 BLOCKED, 1 FAILED).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))
from _db import connect  # noqa: E402
import target_systems as ts  # noqa: E402
import wide_layout as wl  # noqa: E402

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _safe_schema(name: str, env_var: str) -> str:
    # ชื่อ schema ถูกเอาไปต่อ SQL ตรงๆ เลยต้องเช็กว่าเป็น identifier ที่ปลอดภัย
    if not _IDENT_RE.fullmatch(name or ""):
        raise SystemExit(f"{env_var} ไม่ใช่ชื่อ schema ที่ปลอดภัย: {name!r}")
    return name


_SCHEMA = _safe_schema(os.environ.get("AZURE_SQL_SCHEMA", "approval"), "AZURE_SQL_SCHEMA")
_SNAP_SCHEMA = _safe_schema(os.environ.get("SNAPSHOT_SCHEMA", "dbo"), "SNAPSHOT_SCHEMA")
_RULE = f"[{_SCHEMA}].[routing_rule]"
_REG = f"[{_SCHEMA}].[source_registry]"
_SCAN_LOG = f"[{_SCHEMA}].[scan_load_log]"
_CARDS = f"[{_SCHEMA}].[approval_status]"
_STATUS = "[ops].[source_load_status]"
_TARGET = ts.target_table("NON_SAP")  # default; snapshot() picks the table per system
_SOURCE_SYSTEM = "NON_SAP"
_CYCLE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_EXIT_OK, _EXIT_BLOCKED, _EXIT_FAILED = 0, 2, 1


def _nowict() -> datetime:
    return datetime.now(timezone(timedelta(hours=7))).replace(tzinfo=None)


def _yyyymm(cycle: str) -> str:
    return cycle.replace("-", "")


def _snap_name(cycle: str, system: str = "NON_SAP") -> str:
    return ts.snapshot_name(cycle, system)


# -- GUARD (ต่อคู่ source_key, company) --------------------------------------

def _expected_pairs(cur, cycle: str, system: str = "NON_SAP") -> List[Tuple[str, str]]:
    """Expected (source_key, routing_value) pairs: active rules of this system, minus
    pairs that are already closed (closed_from_cycle < cycle and last_result CLOSED).

    A company's system is routing_rule.source_system, falling back to the source's own."""
    cur.execute(
        f"SELECT r.source_key, r.routing_value FROM {_RULE} r "
        f"JOIN {_REG} reg ON reg.source_key = r.source_key "
        f"LEFT JOIN {_STATUS} s ON s.source_key = r.source_key AND s.company_code = r.routing_value "
        "WHERE r.active = 1 AND reg.active = 1 AND COALESCE(r.source_system, reg.source_system) = ? "
        "AND NOT (r.closed_from_cycle IS NOT NULL AND r.closed_from_cycle < ? "
        "         AND s.last_result = 'CLOSED')",
        ts.normalize(system), cycle)
    return [(r[0], r[1]) for r in cur.fetchall()]


def _latest_result(cur, cycle: str, source_key: str, company: str) -> Optional[str]:
    cur.execute(
        f"SELECT TOP 1 result FROM {_SCAN_LOG} "
        "WHERE cycle_id = ? AND source_key = ? AND company_code = ? "
        "AND result NOT LIKE 'SNAPSHOT%' AND result <> 'SUPERSEDED' AND dry_run = 0 "
        "ORDER BY log_id DESC", cycle, source_key, company)
    r = cur.fetchone()
    return r[0] if r else None


def _baseline_result(cur, cycle: str, source_key: str, company: str) -> Optional[str]:
    cur.execute(
        f"SELECT TOP 1 result FROM {_SCAN_LOG} "
        "WHERE source_key = ? AND company_code = ? AND cycle_id < ? "
        "AND result IN ('LOADED','SKIPPED_EMPTY_SOURCE','CLOSED') AND dry_run = 0 "
        "ORDER BY cycle_id DESC, log_id DESC", source_key, company, cycle)
    r = cur.fetchone()
    return r[0] if r else None


def run_guard(cur, cycle: str, system: str = "NON_SAP") -> Dict[str, Any]:
    expected = _expected_pairs(cur, cycle, system)
    group_b: List[Tuple[str, str, str]] = []   # (source, company, result)
    group_c: List[Tuple[str, str]] = []        # เคยมีข้อมูลแต่รอบนี้ว่าง ต้องยืนยัน
    group_a: List[Tuple[str, str]] = []        # ไม่มีผล scan เลย
    for sk, co in expected:
        latest = _latest_result(cur, cycle, sk, co)
        if latest in ("LOADED", "CLOSED", "REJECTED_OLDER_CYCLE"):
            continue  # ครบ (REJECTED_OLDER_CYCLE = โหลดรอบที่ใหม่กว่าไปแล้ว ไม่มีอะไรต้องโหลดของรอบนี้อีก)
        if latest == "SKIPPED_EMPTY_SOURCE":
            if _baseline_result(cur, cycle, sk, co) == "LOADED":
                group_c.append((sk, co))   # เพิ่งเปลี่ยนจากมีข้อมูลเป็นว่าง
            continue                        # เคยว่างอยู่แล้ว ถือว่าปิด ผ่านได้
        if latest == "NO_CONFIG" or (latest and latest.startswith("FAILED")):
            group_b.append((sk, co, latest))
            continue
        group_a.append((sk, co))            # ไม่มีผล scan
    blocking = ([f"{s}/{c}" for s, c in group_a]
                + [f"{s}/{c}({r})" for s, c, r in group_b]
                + [f"{s}/{c}" for s, c in group_c])
    return {"ok": len(blocking) == 0, "blocking": blocking,
            "group_a": group_a, "group_b": group_b, "group_c": group_c,
            "group_a_card": _card_states(cur, cycle, group_a)}


def _card_states(cur, cycle: str, pairs: List[Tuple[str, str]]) -> Dict[str, str]:
    """Card status of each group-A pair ("source/company" -> PENDING/REJECTED/... or NO_CARD).

    Group A only says "no load result"; the card tells the operator what to chase:
    NO_CARD / PENDING = waiting for the owner, REJECTED / EXPIRED = needs resubmit_card.py.
    """
    out: Dict[str, str] = {}
    for sk, co in pairs:
        cur.execute(
            f"SELECT status FROM {_CARDS} WHERE cycle_id = ? AND source_key = ? AND routing_value = ?",
            cycle, sk, co)
        r = cur.fetchone()
        out[f"{sk}/{co}"] = r[0] if r else "NO_CARD"
    return out


def _format_alert(g: Dict[str, Any]) -> str:
    lines = []
    if g["group_a"]:
        cards = g.get("group_a_card") or {}
        lines.append("  [A] ไม่มีผล scan (สถานะการ์ดในวงเล็บ): "
                     + ", ".join(f"{s}/{c}({cards.get(f'{s}/{c}', '?')})" for s, c in g["group_a"]))
        if any(v in ("REJECTED", "EXPIRED") for v in cards.values()):
            lines.append("      REJECTED/EXPIRED = ส่งการ์ดใหม่ด้วย src/resubmit_card.py แล้วรัน scan_unified ของรอบนี้ซ้ำ "
                         "หรือยืนยันข้ามด้วย --force")
    if g["group_b"]:
        lines.append("  [B] ยังไม่โหลดสำเร็จ (รัน merge / NO_CONFIG,BAD_CONFIG=แก้ config): "
                     + ", ".join(f"{s}/{c}({r})" for s, c, r in g["group_b"]))
    if g["group_c"]:
        lines.append("  [C] เคย LOADED แต่รอบนี้ source ว่าง — ยืนยันปิดด้วย --force: "
                     + ", ".join(f"{s}/{c}" for s, c in g["group_c"]))
    return "\n".join(lines) if lines else "  (ครบทุกคู่)"


# -- core --------------------------------------------------------------------

def _system_has_wide_sources(cur, system: str) -> bool:
    """True if any active company of this system uses a WIDE source.

    Such a system keeps its rows in the wide target (wl.target_table), so the monthly
    snapshot copies that table. Until every source is WIDE, rows of CANONICAL sources
    still sit in the old target and are not part of this snapshot.
    """
    cur.execute(
        f"SELECT COUNT(*) FROM {_RULE} r JOIN {_REG} reg ON reg.source_key = r.source_key "
        "WHERE r.active = 1 AND reg.active = 1 AND reg.[layout] = N'WIDE' "
        "AND COALESCE(r.source_system, reg.source_system) = ?", ts.normalize(system))
    return cur.fetchone()[0] > 0


def _system_has_canonical_sources(cur, system: str) -> bool:
    """True if any active company of this system still uses a CANONICAL source."""
    cur.execute(
        f"SELECT COUNT(*) FROM {_RULE} r JOIN {_REG} reg ON reg.source_key = r.source_key "
        "WHERE r.active = 1 AND reg.active = 1 AND reg.[layout] = N'CANONICAL' "
        "AND COALESCE(r.source_system, reg.source_system) = ?", ts.normalize(system))
    return cur.fetchone()[0] > 0


def _target_columns_for_snapshot(cur, target: str) -> List[str]:
    """Target columns to copy: everything except the identity column row_sk."""
    cols = [c for c in wl.table_columns(cur, target) if c != "row_sk"]
    for c in cols:
        if not _IDENT_RE.fullmatch(c):
            raise ValueError(f"unsafe column name in {target}: {c!r}")
    return cols


def _table_exists(cur, schema: str, name: str) -> bool:
    cur.execute("SELECT OBJECT_ID(?)", f"[{schema}].[{name}]")
    return cur.fetchone()[0] is not None


def _write_log(cur, *, cycle: str, result: str, row_count: int = 0, active_count: int = 0,
               forced: bool = False, error: str = "", blocking: Optional[List[str]] = None,
               system: str = "NON_SAP") -> None:
    parts = []
    if forced:
        parts.append("FORCED")
    if blocking:
        parts.append("blocked=" + ",".join(blocking))
    if active_count and row_count != active_count:
        parts.append(f"count_mismatch target_active={active_count} snapshot={row_count}")
    if error:
        parts.append(error)
    cur.execute(
        f"INSERT INTO {_SCAN_LOG} "
        "(run_id, cycle_id, request_id, company_code, source_key, result, "
        " source_count, active_before, inserted_count, updated_count, deleted_count, "
        " nochange_count, dry_run, post_snapshot, error_message, started_at, finished_at) "
        "VALUES (?, ?, ?, NULL, NULL, ?, NULL, ?, ?, 0, 0, 0, 0, 0, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        f"snapshot:{cycle}", cycle, _snap_name(cycle, system), result,
        int(active_count), int(row_count), (" | ".join(parts) or None), _nowict())


def snapshot(cycle: str, *, overwrite: bool = False, force: bool = False,
             system: str = "NON_SAP", allow_mixed: bool = False) -> Dict[str, Any]:
    """Snapshot one system's final table for a cycle.

    allow_mixed is for tests only. A system with both WIDE and CANONICAL sources keeps rows
    in two different tables and one snapshot cannot cover both, so it is refused by default.
    """
    if not _CYCLE_RE.fullmatch(cycle):
        raise SystemExit("cycle ต้องเป็น YYYY-MM (01-12)")
    system = ts.normalize(system)
    target = ts.target_table(system)
    name = _snap_name(cycle, system)
    tmp = f"{name}__tmp"
    full = f"[{_SNAP_SCHEMA}].[{name}]"
    full_tmp = f"[{_SNAP_SCHEMA}].[{tmp}]"
    lock_name = f"{ts.SYSTEMS[system]['snapshot_prefix']}_SNAPSHOT_{_yyyymm(cycle)}"

    conn = connect()
    conn.autocommit = True
    cur = conn.cursor()
    got_lock = False
    # WIDE system: copy the wide target; its column list comes from the table itself.
    # A system with no active rule at all (every company switched off or closed) still has rows
    # in the wide target, so it is snapshotted as WIDE too; falling back to the legacy table here
    # would silently write an empty snapshot.
    wide = _system_has_wide_sources(cur, system) or (
        not _system_has_canonical_sources(cur, system)
        and wl.table_exists(cur, wl.target_table(system)))
    if wide:
        target = wl.target_table(system)
        if not allow_mixed and _system_has_canonical_sources(cur, system):
            _write_log(cur, cycle=cycle, system=system, result="SNAPSHOT_BLOCKED",
                       error="mixed WIDE + CANONICAL sources in one system")
            print(f"[SNAPSHOT] BLOCKED — ระบบ {system} มีทั้ง source แบบ WIDE และ CANONICAL "
                  "ที่ active พร้อมกัน snapshot เดียวครอบคลุมทั้งสองตารางไม่ได้ "
                  "(ปิด rule ของอย่างใดอย่างหนึ่ง หรือสลับตารางให้เสร็จก่อน)", file=sys.stderr)
            conn.close()
            return {"result": "SNAPSHOT_BLOCKED", "exit_code": _EXIT_BLOCKED, "system": system,
                    "reason": "mixed_layouts"}
    try:
        # ถือ applock กันรันซ้อน ถ้าขอไม่ได้ก็ข้าม
        try:
            lc = conn.cursor()
            lc.execute("SET NOCOUNT ON; DECLARE @rc int; EXEC @rc = sp_getapplock @Resource=?, "
                       "@LockMode='Exclusive', @LockOwner='Session', @LockTimeout=5000; SELECT @rc", lock_name)
            row = lc.fetchone()
            rc = int(row[0]) if row else -999
            lc.close()
            if rc < 0:
                print(f"[SNAPSHOT] applock ไม่ได้ (rc={rc})", file=sys.stderr)
                return {"result": "SNAPSHOT_FAILED", "exit_code": _EXIT_FAILED, "reason": "applock"}
            got_lock = True
        except Exception as e:
            print(f"[SNAPSHOT] applock ข้าม ({type(e).__name__})", file=sys.stderr)

        # skip check
        if _table_exists(cur, _SNAP_SCHEMA, name) and not overwrite:
            _write_log(cur, cycle=cycle, system=system, result="SNAPSHOT_SKIPPED")
            print(f"[SNAPSHOT] {name} มีอยู่แล้ว — skip")
            return {"result": "SNAPSHOT_SKIPPED", "exit_code": _EXIT_OK, "table": name, "system": system}

        # guard
        g = run_guard(cur, cycle, system)
        if not g["ok"] and not force:
            _write_log(cur, cycle=cycle, system=system, result="SNAPSHOT_BLOCKED", blocking=g["blocking"])
            print(f"[SNAPSHOT] BLOCKED — cycle {cycle} ยังไม่ครบ:")
            print(_format_alert(g))
            return {"result": "SNAPSHOT_BLOCKED", "exit_code": _EXIT_BLOCKED, "guard": g, "system": system}

        # เฟส 0: สร้างตาราง __tmp
        cur.execute(f"IF OBJECT_ID(?) IS NOT NULL DROP TABLE {full_tmp}", full_tmp)
        if not wide:
            cur.execute(
                f"CREATE TABLE {full_tmp} ("
                " source_key NVARCHAR(128) COLLATE Latin1_General_100_CS_AS NOT NULL,"
                " company_code NVARCHAR(64) COLLATE Latin1_General_100_CS_AS NOT NULL,"
                " business_key NVARCHAR(128) COLLATE Latin1_General_100_CS_AS NOT NULL,"
                " record_name NVARCHAR(256) NULL, record_status NVARCHAR(64) NULL,"
                " effective_date DATE NULL, attributes_json NVARCHAR(MAX) NULL,"
                " row_hash VARBINARY(32) NULL, valid_from DATETIME2(3) NULL, valid_to DATETIME2(3) NULL,"
                " is_active BIT NOT NULL, row_state NVARCHAR(16) NOT NULL,"
                " source_system NVARCHAR(16) NOT NULL, cycle_id CHAR(7) NULL,"
                " request_id NVARCHAR(128) NULL, load_batch_key NVARCHAR(256) NULL,"
                " loaded_at DATETIME2(3) NULL, source_as_of DATETIME2(3) NULL,"
                " deleted_at DATETIME2(3) NULL,"
                " snapshot_cycle NVARCHAR(16) NOT NULL, snapshot_taken_at DATETIME2(3) NOT NULL)")

        # เฟส 1: COUNT + INSERT ใต้ snapshot isolation
        taken_at = _nowict()
        try:
            cur.execute("SET TRANSACTION ISOLATION LEVEL SNAPSHOT")
        except Exception:
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        conn.autocommit = False
        try:
            cur.execute(f"SELECT COUNT(*) FROM {target} WHERE is_active = 1")
            active_count = cur.fetchone()[0]
            if wide:
                # SELECT INTO keeps types, collation and NOT NULL of every target column
                col_sql = ", ".join(f"[{c}]" for c in _target_columns_for_snapshot(cur, target))
                cur.execute(
                    f"SELECT {col_sql}, CAST(? AS NVARCHAR(16)) AS snapshot_cycle, "
                    f"CAST(? AS DATETIME2(3)) AS snapshot_taken_at "
                    f"INTO {full_tmp} FROM {target} WHERE is_active = 1", cycle, taken_at)
            else:
                cur.execute(
                    f"INSERT INTO {full_tmp} "
                    "(source_key, company_code, business_key, record_name, record_status, effective_date,"
                    " attributes_json, row_hash, valid_from, valid_to, is_active, row_state, source_system,"
                    " cycle_id, request_id, load_batch_key, loaded_at, source_as_of, deleted_at,"
                    " snapshot_cycle, snapshot_taken_at) "
                    "SELECT source_key, company_code, business_key, record_name, record_status, effective_date,"
                    " attributes_json, row_hash, valid_from, valid_to, is_active, row_state, source_system,"
                    " cycle_id, request_id, load_batch_key, loaded_at, source_as_of, deleted_at,"
                    " ?, ? "
                    f"FROM {target} WHERE is_active = 1", cycle, taken_at)
            row_count = cur.rowcount if cur.rowcount and cur.rowcount >= 0 else 0
            conn.commit()
        except Exception:
            conn.rollback()
            conn.autocommit = True
            cur.execute(f"IF OBJECT_ID(?) IS NOT NULL DROP TABLE {full_tmp}", full_tmp)
            raise
        conn.autocommit = True
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")

        # เฟส 2: ADD PK (source_key, company_code, business_key)
        try:
            cur.execute(f"ALTER TABLE {full_tmp} ADD CONSTRAINT [PK_{name}__tmp] "
                        "PRIMARY KEY (source_key, company_code, business_key)")
        except Exception as e:
            cur.execute(f"IF OBJECT_ID(?) IS NOT NULL DROP TABLE {full_tmp}", full_tmp)
            _write_log(cur, cycle=cycle, system=system, result="SNAPSHOT_FAILED",
                       error=f"PK failed: {type(e).__name__}")
            print(f"[SNAPSHOT] FAILED — ADD PK ล้ม: {type(e).__name__}", file=sys.stderr)
            return {"result": "SNAPSHOT_FAILED", "exit_code": _EXIT_FAILED}

        # เฟส 3: swap + log
        conn.autocommit = False
        try:
            cur.execute(f"IF OBJECT_ID(?) IS NOT NULL DROP TABLE {full}", full)
            cur.execute("EXEC sp_rename ?, ?", f"{_SNAP_SCHEMA}.{tmp}", name)
            cur.execute("EXEC sp_rename ?, ?, 'OBJECT'",
                        f"{_SNAP_SCHEMA}.PK_{name}__tmp", f"PK_{name}")
            _write_log(cur, cycle=cycle, system=system, result="SNAPSHOT", row_count=row_count,
                       active_count=active_count, forced=(not g["ok"]),
                       blocking=(g["blocking"] if not g["ok"] else None))
            conn.commit()
        except Exception:
            conn.rollback()
            conn.autocommit = True
            raise
        conn.autocommit = True

        warn = f" [WARN mismatch active={active_count} snap={row_count}]" if row_count != active_count else ""
        print(f"[SNAPSHOT] OK -> {_SNAP_SCHEMA}.{name} : {row_count} แถว"
              f"{' (FORCED)' if not g['ok'] else ''}{warn}")
        return {"result": "SNAPSHOT", "exit_code": _EXIT_OK, "table": name, "system": system,
                "row_count": row_count, "active_count": active_count, "forced": (not g["ok"])}
    finally:
        if got_lock:
            try:
                conn.autocommit = True
                rc2 = conn.cursor()
                rc2.execute("EXEC sp_releaseapplock @Resource=?, @LockOwner='Session'", lock_name)
                rc2.close()
            except Exception:
                pass
        conn.close()


def has_expected_pairs(cycle: str, system: str) -> bool:
    """True if any active rule resolves to this system for the cycle."""
    conn = connect()
    try:
        return len(_expected_pairs(conn.cursor(), cycle, system)) > 0
    finally:
        conn.close()


def _target_has_active_rows(system: str) -> bool:
    """True if the WIDE final table of this system exists and has any is_active=1 row."""
    conn = connect()
    try:
        cur = conn.cursor()
        target = wl.target_table(system)
        if not wl.table_exists(cur, target):
            return False
        cur.execute(f"SELECT TOP 1 1 FROM {target} WHERE is_active = 1")
        return cur.fetchone() is not None
    finally:
        conn.close()


def snapshot_all(cycle: str, *, overwrite: bool = False, force: bool = False) -> Dict[str, Dict[str, Any]]:
    """Snapshot each system separately; returns {system: result}.

    NON_SAP is always attempted (as before). SAP is attempted when at least one active
    company resolves to SAP, or when the SAP final table still holds active rows (for
    example every SAP company was closed or switched off: the table keeps their rows, so
    the month still gets a picture). A deployment that never had SAP data gets no empty
    SAP_<yyyyMM> table.
    """
    results: Dict[str, Dict[str, Any]] = {}
    for system in ts.SYSTEMS:
        if (system != "NON_SAP" and not has_expected_pairs(cycle, system)
                and not _target_has_active_rows(system)):
            results[system] = {"result": "SNAPSHOT_NOT_APPLICABLE", "system": system,
                               "exit_code": _EXIT_OK,
                               "note": "ไม่มีบริษัท active และตารางปลายทางไม่มีแถว active ในระบบนี้"}
            continue
        results[system] = snapshot(cycle, overwrite=overwrite, force=force, system=system)
    return results


def worst_exit_code(results: Dict[str, Dict[str, Any]]) -> int:
    """FAILED (1) outranks BLOCKED (2) outranks OK (0), so a failure is never hidden."""
    codes = [int(r.get("exit_code", _EXIT_FAILED)) for r in results.values()]
    if _EXIT_FAILED in codes:
        return _EXIT_FAILED
    if _EXIT_BLOCKED in codes:
        return _EXIT_BLOCKED
    return _EXIT_OK


def main() -> int:
    ap = argparse.ArgumentParser(description="Monthly snapshot (unified) NON_SAP_<yyyyMM> / SAP_<yyyyMM>")
    ap.add_argument("--cycle", required=True)
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--system", choices=sorted(ts.SYSTEMS), default=None,
                    help="ทำเฉพาะระบบนี้ (ว่าง = ทุกระบบที่มีบริษัท active)")
    a = ap.parse_args()
    import json
    if a.system:
        results = {a.system: snapshot(a.cycle, overwrite=a.overwrite, force=a.force, system=a.system)}
    else:
        results = snapshot_all(a.cycle, overwrite=a.overwrite, force=a.force)
    for system, r in results.items():
        print(json.dumps({"system": system, **{k: v for k, v in r.items() if k != "guard"}},
                         ensure_ascii=False, default=str))
    return worst_exit_code(results)


if __name__ == "__main__":
    raise SystemExit(main())
