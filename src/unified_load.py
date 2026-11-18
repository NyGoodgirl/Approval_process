"""Unified merge into the per-system final tables (dbo.non_sap_target / dbo.sap_target).

Each company loads into the table for its source system (see target_systems.py):
routing_rule.source_system, falling back to source_registry.source_system.

Merge one (source, company) per cycle, or run batch closures. Reads from the
approval snapshot taken at send time, not live ODS, so approvers and the merge
see the same data. Guards against out-of-order cycles, bad data, and oversized
deletes before touching the target.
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
import wide_merge as wm  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_REG = f"[{_SCHEMA}].[source_registry]"
_RULE = f"[{_SCHEMA}].[routing_rule]"
_LOG = f"[{_SCHEMA}].[scan_load_log]"
_STATUS = "[ops].[source_load_status]"
_TARGET = ts.target_table("NON_SAP")  # default; merge_one picks the table per company system
# merge อ่านจาก snapshot ตอนส่งการ์ด ไม่ใช่ ODS สด
_SNAP = f"[{_SCHEMA}].[approval_snapshot]"
_SNAP_HEADER = f"[{_SCHEMA}].[approval_snapshot_header]"
# ต้องเป็น schema เดียวกับที่ snapshot_unified.py เขียน
_SNAP_SCHEMA = os.environ.get("SNAPSHOT_SCHEMA", "dbo")
_COLL = "COLLATE Latin1_General_100_CS_AS"
_CS = "Latin1_General_100_CS_AS"

_CYCLE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_VIEW_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")
# source_key / company_code validation สำหรับฝังเป็น literal ใน snapshot relation.
# NOTE: single quote (') อนุญาตได้ — ชื่อบริษัทจริงมี quote ได้ (เช่น O'Brien) และ
# _lit() ทำ quote-doubling ซึ่งเป็น escape มาตรฐานของ SQL Server (ปลอดภัยสำหรับ
# string literal). เราแค่กันอักขระที่ escape ไม่ครอบ/ไม่ควรมีใน key: ควบคุม/ขึ้นบรรทัดใหม่,
# null byte, semicolon, วงเล็บเหลี่ยม, และ -- (comment). ยาวไม่เกิน key column (128).
_SNAP_KEY_BAD = re.compile(r"[\x00-\x1f;\[\]]|--")


def _snap_key_ok(v: str) -> bool:
    """True ถ้า key ปลอดภัยพอจะฝังเป็น literal (ร่วมกับ _lit quote-doubling)."""
    if not v or len(v) > 128:
        return False
    return _SNAP_KEY_BAD.search(v) is None
_CANONICAL = ("company_code", "business_key", "record_name", "record_status",
              "effective_date", "attributes_json", "source_as_of")
# ชนิดปลายทาง: (base_type, max_len) — max_len=None คือไม่เช็กความยาว
_CONTRACT_TYPES = {
    "company_code": ("nvarchar", 64), "business_key": ("nvarchar", 128),
    "record_name": ("nvarchar", 256), "record_status": ("nvarchar", 64),
    "effective_date": ("date", None), "attributes_json": ("nvarchar", None),
    "source_as_of": ("datetime2", None),
}

_DELETE_PCT = float(os.environ.get("SCAN_DELETE_PCT", "0.20"))
_DELETE_MIN = int(os.environ.get("SCAN_DELETE_MIN", "10"))


def _now() -> datetime:
    return datetime.now(timezone(timedelta(hours=7))).replace(tzinfo=None)


def _hash_expr(alias: str) -> str:
    """Build the row_hash SQL expression over the canonical columns."""
    return (
        "HASHBYTES('SHA2_256', CONCAT("
        f"COALESCE({alias}.record_name, N'<NULL>'), NCHAR(31), "
        f"COALESCE({alias}.record_status, N'<NULL>'), NCHAR(31), "
        f"COALESCE(CONVERT(char(10), {alias}.effective_date, 23), N'<NULL>'), NCHAR(31), "
        f"COALESCE({alias}.attributes_json, N'<NULL>')))"
    )


# ---- config ----------------------------------------------------------------

def _get_source_cfg(cur, source_key: str) -> Optional[Dict[str, Any]]:
    cur.execute(
        f"SELECT src_view, source_system, delete_threshold_pct, [layout] FROM {_REG} "
        "WHERE source_key = ? AND active = 1", source_key)
    r = cur.fetchone()
    if r is None:
        return None
    return {"src_view": r[0], "source_system": r[1], "delete_threshold_pct": r[2],
            "layout": (r[3] or "CANONICAL").strip()}


def _get_rule(cur, source_key: str, company: str) -> Optional[Dict[str, Any]]:
    cur.execute(
        f"SELECT closed_from_cycle FROM {_RULE} "
        "WHERE source_key = ? AND routing_value = ? AND active = 1", source_key, company)
    r = cur.fetchone()
    return {"closed_from_cycle": r[0]} if r else None


def _resolve_system(cur, source_key: str, company: str) -> str:
    """Effective source system: routing_rule.source_system, else the source's own."""
    cur.execute(
        f"SELECT COALESCE(r.source_system, reg.source_system) FROM {_RULE} r "
        f"JOIN {_REG} reg ON reg.source_key = r.source_key "
        "WHERE r.source_key = ? AND r.routing_value = ? AND r.active = 1",
        source_key, company)
    row = cur.fetchone()
    return ts.normalize(row[0] if row else None)


# ---- contract check --------------------------------------------------------

def _check_contract(cur, src_view: str) -> Tuple[bool, str, List[str]]:
    """Check the view has all canonical columns with compatible types.

    Returns (ok, reason, warnings).
    """
    if not _VIEW_RE.fullmatch(src_view or ""):
        return False, "src_view ไม่ปลอดภัย/ไม่ตั้งค่า", []
    try:
        cur.execute(
            "SELECT name, system_type_name FROM "
            "sys.dm_exec_describe_first_result_set(?, NULL, 0)",
            f"SELECT * FROM {src_view}")
        cols = {row[0]: row[1] for row in cur.fetchall()}
    except Exception as e:
        return False, f"describe ล้ม: {type(e).__name__}", []
    if not cols:
        return False, "describe ไม่คืนคอลัมน์ (view เพี้ยน)", []

    warnings: List[str] = []
    for c in _CANONICAL:
        if c not in cols:
            return False, f"ขาดคอลัมน์ canonical: {c}", []
        base, maxlen = _CONTRACT_TYPES[c]
        decl = (cols[c] or "").lower()
        if not decl.startswith(base):
            return False, f"{c} ชนิดไม่ตรง: {decl} (ต้องเป็น {base})", []
        if maxlen is not None and base == "nvarchar":
            m = re.search(r"nvarchar\((\d+|max)\)", decl)
            if m and m.group(1) != "max":
                if int(m.group(1)) > maxlen:
                    return False, f"{c} ยาวเกิน: {decl} > nvarchar({maxlen})", []
            elif m and m.group(1) == "max" and maxlen is not None:
                # nvarchar(max) ลงคอลัมน์จำกัดความยาว เสี่ยงโดน truncate
                return False, f"{c} เป็น nvarchar(max) แต่ปลายทาง nvarchar({maxlen})", []
    extra = [c for c in cols if c not in _CANONICAL]
    if extra:
        warnings.append("คอลัมน์เกิน (ควรยกเข้า attributes_json): " + ",".join(extra))
    return True, "OK", warnings


# ---- cycle helpers ---------------------------------------------------------

def _get_last_cycle(cur, source_key: str, company: str) -> Optional[str]:
    cur.execute(
        f"SELECT last_cycle_id FROM {_STATUS} WHERE source_key = ? AND company_code = ?",
        source_key, company)
    r = cur.fetchone()
    return r[0].strip() if r and r[0] else None


def _snapshot_exists(cur, cycle: str, system: str = "NON_SAP") -> bool:
    name = ts.snapshot_name(cycle, system)
    cur.execute("SELECT OBJECT_ID(?)", f"[{_SNAP_SCHEMA}].[{name}]")
    return cur.fetchone()[0] is not None


def _applock(cur, source_key: str, company: str) -> int:
    name = f"NSMERGE_{source_key}_{company}"
    cur.execute(
        "DECLARE @rc int; EXEC @rc = sp_getapplock @Resource=?, @LockMode='Exclusive', "
        "@LockOwner='Transaction', @LockTimeout=10000; SELECT @rc", name)
    rc = int(cur.fetchone()[0])
    while cur.nextset():
        pass
    return rc


def _write_log(cur, *, source_key, company, cycle, request_id, result,
               inserted=0, updated=0, deleted=0, nochange=0, src_count=0,
               active_before=0, source_as_of=None, post_snapshot=False,
               error=None, batch_key=None) -> None:
    # batch_key รับไว้เพื่อความเข้ากันได้กับ caller เดิม แต่ไม่เขียนลง log แล้ว
    # (scan_load_log.load_batch_key ถูกถอดออก — ไม่มีใครอ่าน; batch key ที่ใช้จริง
    #  อยู่ที่ approval_status + non_sap_target สำหรับ cancel)
    cur.execute(
        f"INSERT INTO {_LOG} "
        "(run_id, cycle_id, request_id, company_code, source_key, result, "
        " source_count, active_before, inserted_count, updated_count, deleted_count, "
        " nochange_count, dry_run, post_snapshot, error_message, source_as_of, "
        " started_at, finished_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()))",
        f"unified:{cycle}", cycle, request_id, company, source_key, result,
        int(src_count), int(active_before), int(inserted), int(updated), int(deleted),
        int(nochange), (1 if post_snapshot else 0), error, source_as_of, _now())


def _upsert_status(cur, *, source_key, company, cycle, result,
                   source_as_of, active_rows, loaded_at) -> None:
    """Upsert source_load_status; never moves last_cycle_id backwards."""
    cur.execute(
        f"MERGE {_STATUS} AS t "
        f"USING (SELECT ? AS source_key, ? AS company_code) AS s "
        "ON t.source_key = s.source_key AND t.company_code = s.company_code "
        "WHEN MATCHED THEN UPDATE SET "
        "  last_cycle_id = CASE WHEN ? >= ISNULL(t.last_cycle_id,'0000-00') THEN ? ELSE t.last_cycle_id END, "
        "  last_result = ?, last_loaded_at = ?, last_attempt_at = ?, "
        "  source_as_of = ?, active_rows = ? "
        "WHEN NOT MATCHED THEN INSERT "
        "  (source_key, company_code, last_cycle_id, last_result, last_loaded_at, "
        "   last_attempt_at, source_as_of, active_rows) "
        "  VALUES (?, ?, ?, ?, ?, ?, ?, ?);",
        source_key, company,
        cycle, cycle, result, loaded_at, loaded_at, source_as_of, active_rows,
        source_key, company, cycle, result, loaded_at, loaded_at, source_as_of, active_rows)


def _mark_attempt_failed(cur, *, source_key, company, result) -> None:
    """บันทึกว่า "พยายาม merge แล้วล้ม" ลง source_load_status เพื่อให้ freshness ขึ้น FAILING.

    ต่างจาก _upsert_status: เขียนแค่ last_result + last_attempt_at เท่านั้น
    **ไม่แตะ** last_loaded_at / source_as_of / active_rows / last_cycle_id —
    เก็บ "ครั้งที่สำเร็จล่าสุด" ไว้ครบ (แยก "พยายามล่าสุดล้ม" ออกจาก "โหลดสำเร็จล่าสุด").
    ใช้ upsert เพื่อครอบคู่ที่ยังไม่เคยมีแถว (ไม่งั้น UPDATE เปล่าจะไม่เขียนอะไร).
    """
    cur.execute(
        f"MERGE {_STATUS} AS t "
        f"USING (SELECT ? AS source_key, ? AS company_code) AS s "
        "ON t.source_key = s.source_key AND t.company_code = s.company_code "
        "WHEN MATCHED THEN UPDATE SET "
        "  last_result = ?, last_attempt_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) "
        "WHEN NOT MATCHED THEN INSERT "
        "  (source_key, company_code, last_result, last_attempt_at) "
        "  VALUES (?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()));",
        source_key, company, result, source_key, company, result)


# ---- core merge ------------------------------------------------------------

def _snapshot_relation(cycle: str, source_key: str, company: str, card_version: int,
                       table: Optional[str] = None,
                       data_cols: Optional[List[str]] = None) -> str:
    """Return a derived table over approval_snapshot, used in place of src_view.

    table / data_cols are for the WIDE layout: the wide snapshot table and its data columns
    (names come from sys.columns, bracket-quoted). Without them it is the 7-column table.

    Values are embedded as literals (ไม่ใช่ bind param เพราะผลลัพธ์ถูกต่อเป็น
    FROM-clause SQL). ปลอดภัยเชิงลึก 2 ชั้น: (1) _snap_key_ok กันอักขระควบคุม/null/
    ;/[]/-- ใน source_key/company ก่อนฝัง (quote ' ยังผ่านได้ เพราะชื่อบริษัทมี quote
    ได้), (2) _lit ทำ quote-doubling escape ' ตามมาตรฐาน SQL Server. cycle ผ่าน
    _CYCLE_RE, card_version เป็น int.
    """
    if not _snap_key_ok(source_key or ""):
        raise ValueError("source_key ไม่ปลอดภัยสำหรับ snapshot relation")
    if not _snap_key_ok(company or ""):
        raise ValueError("company ไม่ปลอดภัยสำหรับ snapshot relation")

    def _lit(v: str) -> str:
        return "N'" + str(v).replace("'", "''") + "'"
    if data_cols is not None:
        select_list = ("business_key, source_as_of, company_code, "
                       + ", ".join(f"[{c}]" for c in data_cols))
    else:
        select_list = ("business_key, record_name, record_status, effective_date, "
                       "attributes_json, source_as_of, company_code")
    return (
        f"(SELECT {select_list} "
        f"FROM {table or _SNAP} "
        f"WHERE cycle_id = {_lit(cycle)} "
        f"AND source_key = {_lit(source_key)} {_COLL} "
        f"AND company_code = {_lit(company)} {_COLL} "
        f"AND card_version = {int(card_version)})"
    )


def merge_one(source_key: str, company: str, cycle: str,
              request_id: Optional[str] = None, *, card_version: int = 1,
              is_closing_run: bool = False, dry_run: bool = False,
              source_system: Optional[str] = None) -> Dict[str, Any]:
    """Merge one (source, company) for a cycle and return a result dict.

    card_version picks which approved snapshot to merge (the one the approver saw).
    source_system picks the final table (SAP / NON_SAP); None resolves it from config.
    """
    if not _CYCLE_RE.fullmatch(cycle):
        raise SystemExit("cycle ต้องเป็น YYYY-MM (01-12)")
    request_id = request_id or f"{source_key}:{company}"
    batch_key = f"{cycle}:{source_key}:{company}"
    card_version = int(card_version)
    conn = connect()
    conn.autocommit = False
    cur = conn.cursor()

    def _fail_log(result: str, error: str = "") -> Dict[str, Any]:
        """Log the outcome without merging (autocommit after the caller rolls back).

        ผล FAILED_* (ข้อมูลผิด/โหลดไม่ได้จริง) จะเขียน source_load_status ด้วย เพื่อให้
        freshness ขึ้น FAILING — operator เห็นได้โดยไม่ต้องไปไล่ scan_load_log.
        แต่ REJECTED_OLDER_CYCLE / NO_CONFIG **ไม่** เขียน (ไม่ใช่ความล้มเหลว
        ของข้อมูล target — ไม่ควรทำให้ freshness ดู FAILING ปลอม).
        """
        conn.autocommit = True
        c2 = conn.cursor()
        _write_log(c2, source_key=source_key, company=company, cycle=cycle,
                   request_id=request_id, result=result, batch_key=batch_key, error=error)
        if result.startswith("FAILED"):
            _mark_attempt_failed(c2, source_key=source_key, company=company, result=result)
        c2.commit() if hasattr(c2, "commit") else None
        return {"source_key": source_key, "company": company, "cycle": cycle,
                "result": result, "error": error, "load_batch_key": batch_key}

    try:
        cfg = _get_source_cfg(cur, source_key)
        if cfg is None:
            conn.rollback()
            return _fail_log("NO_CONFIG")
        rule = _get_rule(cur, source_key, company)
        if rule is None:
            conn.rollback()
            return _fail_log("NO_CONFIG", "ไม่มี routing_rule")

        # ปลายทางตามระบบของบริษัท: SAP -> sap_target, NON_SAP -> non_sap_target
        system = ts.normalize(source_system) if source_system else _resolve_system(cur, source_key, company)
        wide = cfg["layout"] == "WIDE"
        typed_cols: List[Tuple[str, str]] = []
        if wide:
            # WIDE: ตาราง snapshot/target ที่คอลัมน์ตรงกับ hr — อ่านรายชื่อคอลัมน์จากตารางเอง
            # และเช็คว่า snapshot กับ target ยังตรงกัน ไม่ตรงก็หยุดก่อนแตะข้อมูล
            try:
                target = wl.target_table(system)
                snap_rows = wl.snapshot_table(system)
                typed_cols = wl.snapshot_data_columns_typed(cur, system)
                wl.check_target_matches(cur, system, [c for c, _ in typed_cols])
            except SystemExit as e:
                conn.rollback()
                return _fail_log("NO_CONFIG", str(e))
        else:
            target = ts.target_table(system)
            snap_rows = _SNAP

        # อ่านจาก snapshot ไม่ใช่ ODS สด เลยไม่ต้อง contract check เหมือน src_view
        src_view = _snapshot_relation(
            cycle, source_key, company, card_version,
            table=snap_rows if wide else None,
            data_cols=[c for c, _ in typed_cols] if wide else None)

        # cycle guard: ถือ applock ก่อน แล้วค่อยอ่าน last_cycle มาตัดสิน
        rc = _applock(cur, source_key, company)
        if rc < 0:
            conn.rollback()
            return _fail_log("FAILED_LOCK", f"applock rc={rc}")
        last_cycle = _get_last_cycle(cur, source_key, company)
        if (not is_closing_run) and last_cycle is not None and cycle < last_cycle:
            conn.rollback()
            return _fail_log("REJECTED_OLDER_CYCLE", f"cycle {cycle} < last {last_cycle}")
        post_snapshot = _snapshot_exists(cur, cycle, system)

        # DQ: เช็ก NULL / key ซ้ำ ใน snapshot (closing ไม่อ่าน source จึงข้าม)
        src_count = 0
        source_as_of = None
        if not is_closing_run:
            # ดู header ก่อน เพื่อแยก "ไม่มีภาพ" ออกจาก "ภาพว่างจริง"
            cur.execute(
                f"SELECT snapshot_header_id, row_count FROM {_SNAP_HEADER} "
                f"WHERE cycle_id = ? AND source_key = ? {_COLL} "
                f"AND company_code = ? {_COLL} AND card_version = ?",
                cycle, source_key, company, card_version)
            hrow = cur.fetchone()
            if hrow is None:
                conn.rollback()
                return _fail_log("FAILED_NO_SNAPSHOT",
                                 f"ไม่มี snapshot ของ cv={card_version} (ส่งการ์ดใหม่)")
            header_id = int(hrow[0])
            header_count = int(hrow[1])

            # จำนวน rows จริงต้องตรงกับ header.row_count กันภาพค้างกลางทาง
            cur.execute(
                f"SELECT COUNT(*) FROM {snap_rows} WHERE snapshot_header_id = ?", header_id)
            actual_rows = int(cur.fetchone()[0])
            if actual_rows != header_count:
                conn.rollback()
                return _fail_log("FAILED_SNAPSHOT_INCOMPLETE",
                                 f"rows={actual_rows} != header.row_count={header_count}")

            cur.execute(
                f"SELECT COUNT(*) AS n, "
                f"SUM(CASE WHEN company_code IS NULL OR business_key IS NULL THEN 1 ELSE 0 END) AS nulls, "
                f"MAX(source_as_of) AS asof "
                f"FROM {src_view} s", )
            row = cur.fetchone()
            src_count = row[0] or 0
            null_keys = row[1] or 0
            source_as_of = row[2]
            if null_keys > 0:
                conn.rollback()
                return _fail_log("FAILED_DQ", f"{null_keys} rows NULL key")
            # เช็ก business_key ซ้ำ กันภาพเพี้ยน
            cur.execute(
                f"SELECT COUNT(*) FROM (SELECT business_key FROM {src_view} s "
                f"GROUP BY business_key HAVING COUNT(*) > 1) d")
            if (cur.fetchone()[0] or 0) > 0:
                conn.rollback()
                return _fail_log("FAILED_DQ", "duplicate business_key in snapshot")

            if src_count == 0:
                # snapshot ว่าง ข้ามไปเลย ไม่แตะ target
                active_before = _active_count(cur, source_key, company, target)
                _upsert_status(cur, source_key=source_key, company=company, cycle=cycle,
                               result="SKIPPED_EMPTY_SOURCE", source_as_of=source_as_of,
                               active_rows=active_before, loaded_at=_now())
                _write_log(cur, source_key=source_key, company=company, cycle=cycle,
                           request_id=request_id, result="SKIPPED_EMPTY_SOURCE",
                           src_count=0, active_before=active_before,
                           source_as_of=source_as_of, post_snapshot=post_snapshot,
                           batch_key=batch_key)
                conn.commit()
                return {"source_key": source_key, "company": company, "cycle": cycle,
                        "result": "SKIPPED_EMPTY_SOURCE", "post_snapshot": post_snapshot,
                        "source_system": system, "load_batch_key": batch_key}

        active_before = _active_count(cur, source_key, company, target)

        # กันลบเยอะผิดปกติ (closing ข้าม guard นี้)
        if not is_closing_run:
            del_count = _delete_count(cur, source_key, company, src_view, target)
            pct = float(cfg["delete_threshold_pct"]) / 100.0 if cfg["delete_threshold_pct"] else _DELETE_PCT
            if active_before > 0 and del_count > _DELETE_MIN and del_count > pct * active_before:
                conn.rollback()
                return _fail_log("FAILED_DELETE_THRESHOLD",
                                 f"delete {del_count}/{active_before} เกินเกณฑ์")

        if dry_run:
            conn.rollback()
            return {"source_key": source_key, "company": company, "cycle": cycle,
                    "result": "DRY_RUN", "src": src_count, "active_before": active_before,
                    "load_batch_key": batch_key}

        # ---- MERGE (ทุก op scope ด้วย source_key + company) ----
        valid_from = _now()
        if is_closing_run:
            ins = upd = nochange = 0
            if wide:
                deleted = wm.close_all(cur, source_key, company, cycle, request_id, batch_key,
                                       valid_from, target, system, typed_cols)
            else:
                deleted = _close_all(cur, source_key, company, cycle, request_id, batch_key,
                                     valid_from, target, system)
            result = "CLOSED"
            source_as_of = None
        else:
            if wide:
                upd = wm.close_changed(cur, source_key, company, src_view, valid_from, target,
                                       typed_cols)
                ins = wm.insert_new(cur, source_key, company, cycle, request_id, batch_key,
                                    src_view, valid_from, target, system, typed_cols)
                deleted = wm.delete_detect(cur, source_key, company, cycle, request_id, batch_key,
                                           src_view, valid_from, target, system, typed_cols)
            else:
                upd = _close_changed(cur, source_key, company, src_view, valid_from, target)
                ins = _insert_new(cur, source_key, company, cycle, request_id, batch_key, src_view,
                                  valid_from, target, system)
                deleted = _delete_detect(cur, source_key, company, cycle, request_id, batch_key,
                                         src_view, valid_from, target, system)
            nochange = max(src_count - ins, 0)
            result = "LOADED"

        active_after = _active_count(cur, source_key, company, target)
        loaded_at = _now()
        _upsert_status(cur, source_key=source_key, company=company, cycle=cycle, result=result,
                       source_as_of=source_as_of, active_rows=active_after, loaded_at=loaded_at)
        _write_log(cur, source_key=source_key, company=company, cycle=cycle,
                   request_id=request_id, result=result, inserted=ins, updated=upd,
                   deleted=deleted, nochange=nochange, src_count=src_count,
                   active_before=active_before, source_as_of=source_as_of,
                   post_snapshot=post_snapshot, batch_key=batch_key)
        conn.commit()
        return {"source_key": source_key, "company": company, "cycle": cycle,
                "result": result, "inserted": ins, "updated": upd, "deleted": deleted,
                "nochange": nochange, "active_after": active_after,
                "post_snapshot": post_snapshot, "card_version": card_version,
                "source_system": system, "load_batch_key": batch_key}
    except Exception as exc:
        conn.rollback()
        # อัปเดต last_attempt แยกต่างหากหลัง rollback
        try:
            conn.autocommit = True
            c3 = conn.cursor()
            c3.execute(
                f"UPDATE {_STATUS} SET last_attempt_at = DATEADD(HOUR, 7, SYSUTCDATETIME()), last_result = ? "
                "WHERE source_key = ? AND company_code = ?",
                "FAILED_EXCEPTION", source_key, company)
            _write_log(c3, source_key=source_key, company=company, cycle=cycle,
                       request_id=request_id, result="FAILED_EXCEPTION",
                       error=f"{type(exc).__name__}: {exc}", batch_key=batch_key)
        except Exception:
            pass
        return {"source_key": source_key, "company": company, "cycle": cycle,
                "result": "FAILED_EXCEPTION", "error": f"{type(exc).__name__}: {exc}",
                "load_batch_key": batch_key}
    finally:
        conn.close()


# ---- merge step helpers (scope source_key + company + COLLATE CS_AS) --------

def _active_count(cur, source_key, company, target=_TARGET) -> int:
    cur.execute(
        f"SELECT COUNT(*) FROM {target} WHERE source_key = ? AND company_code = ? "
        "AND is_active = 1 AND row_state = 'ACTIVE'", source_key, company)
    return cur.fetchone()[0]


def _delete_count(cur, source_key, company, src_view, target=_TARGET) -> int:
    cur.execute(
        f"SELECT COUNT(*) FROM {target} t WHERE t.source_key = ? AND t.company_code = ? "
        f"AND t.is_active = 1 AND t.row_state = 'ACTIVE' "
        f"AND NOT EXISTS (SELECT 1 FROM {src_view} s "
        f"  WHERE s.company_code {_COLL} = t.company_code "
        f"    AND s.business_key {_COLL} = t.business_key)",
        source_key, company)
    return cur.fetchone()[0]


def _close_changed(cur, source_key, company, src_view, valid_from, target=_TARGET) -> int:
    """Close active rows whose hash changed or that were marked DELETED."""
    s_h = _hash_expr("s")
    cur.execute(
        f"UPDATE t SET is_active = 0, valid_to = ? "
        f"FROM {target} t "
        f"INNER JOIN {src_view} s "
        f"  ON s.company_code {_COLL} = t.company_code "
        f" AND s.business_key {_COLL} = t.business_key "
        f"WHERE t.source_key = ? AND t.company_code = ? AND t.is_active = 1 "
        f"  AND (t.row_state = 'DELETED' OR t.row_hash <> {s_h})",
        valid_from, source_key, company)
    return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0


def _insert_new(cur, source_key, company, cycle, request_id, batch_key, src_view, valid_from,
                target=_TARGET, system="NON_SAP") -> int:
    """Insert an ACTIVE row for any key with no active row left."""
    system = ts.normalize(system)  # whitelisted, so safe to embed as a literal
    s_h = _hash_expr("s")
    cur.execute(
        f"INSERT INTO {target} "
        "(source_key, company_code, business_key, record_name, record_status, effective_date, "
        " attributes_json, row_hash, valid_from, valid_to, is_active, row_state, source_system, "
        " cycle_id, request_id, load_batch_key, loaded_at, source_as_of) "
        f"SELECT ?, s.company_code {_COLL}, s.business_key {_COLL}, s.record_name, s.record_status, "
        f" s.effective_date, s.attributes_json, {s_h}, ?, NULL, 1, 'ACTIVE', '{system}', "
        f" ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()), s.source_as_of "
        f"FROM {src_view} s "
        f"WHERE s.company_code {_COLL} = ? "
        f"  AND NOT EXISTS (SELECT 1 FROM {target} t "
        f"      WHERE t.source_key = ? AND t.company_code = s.company_code {_COLL} "
        f"        AND t.business_key = s.business_key {_COLL} AND t.is_active = 1)",
        source_key, valid_from, cycle, request_id, batch_key, company, source_key)
    return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0


def _delete_detect(cur, source_key, company, cycle, request_id, batch_key, src_view, valid_from,
                   target=_TARGET, system="NON_SAP") -> int:
    """Close rows missing from the view and insert a DELETED marker for each."""
    system = ts.normalize(system)
    cur.execute(
        f"DECLARE @td TABLE (business_key NVARCHAR(128), record_name NVARCHAR(256), "
        f"  record_status NVARCHAR(64), effective_date DATE, attributes_json NVARCHAR(MAX), "
        f"  row_hash VARBINARY(32), source_as_of DATETIME2(3)); "
        f"UPDATE t SET is_active = 0, valid_to = ? "
        f"OUTPUT deleted.business_key, deleted.record_name, deleted.record_status, "
        f"  deleted.effective_date, deleted.attributes_json, deleted.row_hash, deleted.source_as_of INTO @td "
        f"FROM {target} t "
        f"WHERE t.source_key = ? AND t.company_code = ? AND t.is_active = 1 AND t.row_state = 'ACTIVE' "
        f"  AND NOT EXISTS (SELECT 1 FROM {src_view} s "
        f"      WHERE s.company_code {_COLL} = t.company_code "
        f"        AND s.business_key {_COLL} = t.business_key); "
        f"INSERT INTO {target} "
        "(source_key, company_code, business_key, record_name, record_status, effective_date, "
        " attributes_json, row_hash, valid_from, valid_to, is_active, row_state, source_system, "
        " cycle_id, request_id, load_batch_key, loaded_at, source_as_of, deleted_at) "
        "SELECT ?, ?, d.business_key, d.record_name, d.record_status, d.effective_date, "
        f" d.attributes_json, d.row_hash, ?, NULL, 1, 'DELETED', '{system}', "
        " ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()), d.source_as_of, DATEADD(HOUR, 7, SYSUTCDATETIME()) "
        "FROM @td d;",
        valid_from, source_key, company,
        source_key, company, valid_from, cycle, request_id, batch_key)
    return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0


def _close_all(cur, source_key, company, cycle, request_id, batch_key, valid_from,
               target=_TARGET, system="NON_SAP") -> int:
    """Close a whole company: mark every active row DELETED."""
    system = ts.normalize(system)
    cur.execute(
        f"DECLARE @td TABLE (business_key NVARCHAR(128), record_name NVARCHAR(256), "
        f"  record_status NVARCHAR(64), effective_date DATE, attributes_json NVARCHAR(MAX), "
        f"  row_hash VARBINARY(32), source_as_of DATETIME2(3)); "
        f"UPDATE t SET is_active = 0, valid_to = ? "
        f"OUTPUT deleted.business_key, deleted.record_name, deleted.record_status, "
        f"  deleted.effective_date, deleted.attributes_json, deleted.row_hash, deleted.source_as_of INTO @td "
        f"FROM {target} t "
        f"WHERE t.source_key = ? AND t.company_code = ? AND t.is_active = 1 AND t.row_state = 'ACTIVE'; "
        f"INSERT INTO {target} "
        "(source_key, company_code, business_key, record_name, record_status, effective_date, "
        " attributes_json, row_hash, valid_from, valid_to, is_active, row_state, source_system, "
        " cycle_id, request_id, load_batch_key, loaded_at, source_as_of, deleted_at) "
        "SELECT ?, ?, d.business_key, d.record_name, d.record_status, d.effective_date, "
        f" d.attributes_json, d.row_hash, ?, NULL, 1, 'DELETED', '{system}', "
        " ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()), d.source_as_of, DATEADD(HOUR, 7, SYSUTCDATETIME()) "
        "FROM @td d;",
        valid_from, source_key, company,
        source_key, company, valid_from, cycle, request_id, batch_key)
    return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0


# ---- closures batch --------------------------------------------------------

_SYSTEM_FILTER = "COALESCE(r.source_system, reg.source_system) IN ('NON_SAP','SAP')"


def _pairs(cur, where_extra: str, params: tuple, system: Optional[str]) -> List[Tuple[str, str]]:
    """Active (source, company) pairs, optionally limited to one source system."""
    sys_sql, sys_params = _SYSTEM_FILTER, ()
    if system:
        sys_sql, sys_params = "COALESCE(r.source_system, reg.source_system) = ?", (ts.normalize(system),)
    cur.execute(
        f"SELECT r.source_key, r.routing_value FROM {_RULE} r "
        f"JOIN {_REG} reg ON reg.source_key = r.source_key "
        f"LEFT JOIN {_STATUS} s ON s.source_key = r.source_key AND s.company_code = r.routing_value "
        f"WHERE r.active = 1 AND reg.active = 1 AND {sys_sql} {where_extra} "
        "ORDER BY r.source_key, r.routing_value", *sys_params, *params)
    return [(r[0], r[1]) for r in cur.fetchall()]


def run_closures(cycle: str, *, system: Optional[str] = None) -> List[Dict[str, Any]]:
    """Close every (source, company) due for closure that isn't already CLOSED."""
    if not _CYCLE_RE.fullmatch(cycle):
        raise SystemExit("cycle ต้องเป็น YYYY-MM (01-12)")
    conn = connect(); conn.autocommit = True
    cur = conn.cursor()
    pairs = _pairs(cur,
                   "AND r.closed_from_cycle IS NOT NULL AND r.closed_from_cycle <= ? "
                   "AND (s.last_result IS NULL OR s.last_result <> 'CLOSED')",
                   (cycle,), system)
    conn.close()
    return [merge_one(sk, co, cycle, is_closing_run=True) for sk, co in pairs]


def merge_all(cycle: str, *, dry_run: bool = False,
              system: Optional[str] = None) -> List[Dict[str, Any]]:
    """Merge every active (source, company) for a cycle (monthly job).

    Each company loads into the final table for its own source system. Pass
    system to limit the run to SAP or NON_SAP. Skips pairs already CLOSED. Safe
    to re-run: the per-merge cycle guard rejects older cycles on its own.
    """
    if not _CYCLE_RE.fullmatch(cycle):
        raise SystemExit("cycle ต้องเป็น YYYY-MM (01-12)")
    conn = connect(); conn.autocommit = True
    cur = conn.cursor()
    pairs = _pairs(cur, "AND (s.last_result IS NULL OR s.last_result <> 'CLOSED')", (), system)
    conn.close()
    return [merge_one(sk, co, cycle, dry_run=dry_run) for sk, co in pairs]


def main() -> int:
    ap = argparse.ArgumentParser(description="Unified merge เข้า non_sap_target / sap_target ตามระบบของบริษัท")
    ap.add_argument("--source-key")
    ap.add_argument("--company")
    ap.add_argument("--cycle", required=True)
    ap.add_argument("--request-id", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--closures", action="store_true", help="รัน batch ปิดบริษัทของ cycle นี้")
    ap.add_argument("--system", choices=sorted(ts.SYSTEMS), default=None,
                    help="จำกัดเฉพาะระบบนี้ (ใช้กับ --all / --closures; ว่าง = ทั้งสองระบบ)")
    ap.add_argument("--all", action="store_true",
                    help="merge ทุก (source, company) ที่ active ของ cycle นี้ (งานรายเดือน)")
    a = ap.parse_args()
    import json
    if a.closures:
        r = run_closures(a.cycle, system=a.system)
    elif a.all:
        r = merge_all(a.cycle, dry_run=a.dry_run, system=a.system)
    else:
        if not (a.source_key and a.company):
            raise SystemExit("ต้องมี --source-key และ --company (หรือใช้ --closures / --all)")
        r = merge_one(a.source_key, a.company, a.cycle, a.request_id, dry_run=a.dry_run)
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    # งาน batch คืน list — exit 1 ถ้ามีตัวใดล้ม เพื่อให้ scheduler จับได้
    if isinstance(r, list):
        bad = [x for x in r if str(x.get("result", "")).startswith("FAILED")
               or x.get("result") in ("NO_CONFIG", "FAILED_EXCEPTION", "FAILED_LOCK")]
        return 1 if bad else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
