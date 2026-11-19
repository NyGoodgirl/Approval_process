"""Monthly unified scan — merge every APPROVED source into its final table, then snapshot.

On the 1st of the month this finds all APPROVED cards in the cycle and merges
each company into the final table for its source system (dbo.non_sap_target or
dbo.sap_target, kept apart by source_key), then snapshots each as NON_SAP_<yyyyMM> /
SAP_<yyyyMM>. Unlike scan_load.py, every source goes
through one engine, unified_load.merge_one, reading from the approval snapshot taken at send time.

For each cycle it picks the latest card per (source_key, company), marking the
rest SUPERSEDED, merges each, marks load_status by the result, runs closures,
and snapshots when nothing failed. Reruns are safe: already-LOADED cards are
skipped and a card with no snapshot or config just logs FAILED_NO_SNAPSHOT / NO_CONFIG
without stopping the rest of the run.

Run:
  py src/scan_unified.py --cycle 2027-01 [--dry-run] [--no-snapshot]
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))
from _db import connect  # noqa: E402
import unified_load as ul  # noqa: E402
import snapshot_unified as snap  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_STATUS = f"[{_SCHEMA}].[approval_status]"
_CYCLE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

# แปลงผล merge_one ให้เป็น load_status ที่ตารางยอมรับ ผลอื่น ๆ นับเป็น FAILED


def _now_ict() -> datetime:
    """Current Thailand time (ICT) as a naive datetime, comparable with responded_at in the DB."""
    return datetime.now(timezone(timedelta(hours=7))).replace(tzinfo=None)


# -- หา APPROVED ที่โหลดได้ (กติกาเดียวกับ scan_load.py) ----------------------

def _rank(r: Dict[str, Any]) -> tuple:
    """อันดับสำหรับเลือก winner ต่อ (source, company): (responded_at, card_version).

    responded_at เป็นเกณฑ์หลัก (ใบที่ approve ล่าสุด), card_version เป็น tie-breaker
    เมื่อเวลาเท่ากันเป๊ะ — ให้ผลคงที่ไม่ขึ้นกับลำดับแถวที่ SELECT คืนมา.
    """
    return (r["responded_at"], int(r.get("card_version") or 0))


def _list_loadable(conn, cycle_id: str, cutoff: datetime) -> List[Dict[str, Any]]:
    """Pick the latest loadable APPROVED card per (source, company).

    APPROVED, responded before the cutoff, and not yet LOADED. The rest of each
    pair is marked SUPERSEDED. Returns the dicts to merge.

    SAFETY NET: การ์ดซ้ำ (cycle+source+company) ถูกกันที่ต้นทางแล้ว 2 ชั้น
    (build_request_id ประกอบ request_id = source:company + unique index
    UX_status_one_card_per_company) จึงปกติ "ไม่" มีทางเกิด 2 ใบ/คู่ในรอบเดียว
    -> ลอจิก SUPERSEDED ด้านล่างจะไม่ trigger. เก็บไว้เป็นกันพลาด: ถ้าใครเผลอ
    drop index ระบบยังเลือกใบ responded ล่าสุดได้ ไม่โหลดชนกัน.
    """
    cur = conn.cursor()
    cur.execute(
        f"SELECT cycle_id, request_id, source_key, routing_value, source_system, "
        f"responded_at, load_status, card_version "
        f"FROM {_STATUS} WHERE cycle_id = ? AND status = 'APPROVED' "
        f"AND responded_at IS NOT NULL AND responded_at < ?",
        cycle_id, cutoff)
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]

    best: Dict[tuple, Dict[str, Any]] = {}
    superseded: List[Dict[str, Any]] = []
    for r in rows:
        # ข้ามอันที่จบแล้ว ทั้ง LOADED และ SUPERSEDED
        if r.get("load_status") in ("LOADED", "SUPERSEDED", "SKIPPED_OLDER_CYCLE"):
            continue
        if r.get("source_key") is None or r.get("routing_value") is None:
            continue  # ไม่มี source/company route ไม่ได้
        key = (r["source_key"], r["routing_value"])
        cur_best = best.get(key)
        # เลือก winner แบบ deterministic: responded_at ล่าสุดก่อน, ถ้าเท่ากันเป๊ะ
        # (clock/tie) ใช้ card_version สูงกว่าเป็นตัวตัด — ใบใหม่กว่าชนะเสมอ ไม่ขึ้นกับ
        # ลำดับแถวที่ SELECT คืนมา. merge จะดึง snapshot ตาม card_version ของ winner
        # ตัวนี้ จึง consistent (กัน #5: winner-by-time vs snapshot-by-version diverge).
        if cur_best is None or _rank(r) > _rank(cur_best):
            if cur_best is not None:
                superseded.append(cur_best)
            best[key] = r
        else:
            superseded.append(r)

    for s in superseded:
        _set_load_status(conn, s["cycle_id"], s["request_id"], "SUPERSEDED", commit=True)
    return list(best.values())


def _set_load_status(conn, cycle_id, request_id, load_status, commit=False) -> None:
    cur = conn.cursor()
    cur.execute(
        f"UPDATE {_STATUS} SET load_status = ?, "
        f"loaded_at = CASE WHEN ? = 'LOADED' THEN DATEADD(HOUR, 7, SYSUTCDATETIME()) ELSE loaded_at END, "
        f"updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) WHERE cycle_id = ? AND request_id = ?",
        load_status, load_status, cycle_id, request_id)
    if commit:
        conn.commit()


# -- scan_unified ------------------------------------------------------------

def scan_unified(cycle: str, *, cutoff: Optional[datetime] = None,
                 dry_run: bool = False, do_snapshot: bool = True) -> Dict[str, Any]:
    """Scan the cycle's APPROVED cards, merge each source, run closures, then snapshot."""
    if not _CYCLE_RE.fullmatch(cycle):
        raise SystemExit("cycle ต้องเป็น YYYY-MM (01-12)")
    run_id = str(uuid.uuid4())
    if cutoff is None:
        cutoff = _now_ict()  # เอาทุก APPROVED ที่กดมาแล้ว

    conn = connect()
    try:
        loadable = _list_loadable(conn, cycle, cutoff)
    finally:
        conn.close()

    merged: List[Dict[str, Any]] = []
    any_fail = False
    for it in loadable:
        sk, co, req = it["source_key"], it["routing_value"], it["request_id"]
        cv = int(it.get("card_version") or 1)  # ใช้ version ที่ถูก APPROVED
        # ระบบ (SAP/NON_SAP) ที่ประทับไว้ตอนส่งการ์ด = สิ่งที่ผู้อนุมัติเห็น -> ใช้เลือกตารางปลายทาง
        res = ul.merge_one(sk, co, cycle, request_id=req, card_version=cv, dry_run=dry_run,
                           source_system=it.get("source_system"))
        merged.append(res)
        if dry_run:
            continue
        # มาร์ค status ตามผล merge (merge_one เขียน log เองแล้ว)
        result = res.get("result")
        if result == "LOADED":
            load_status = "LOADED"
        elif result == "SKIPPED_EMPTY_SOURCE":
            load_status = "SKIPPED_EMPTY_SOURCE"
        elif result == "REJECTED_OLDER_CYCLE":
            # สถานะสุดท้าย ไม่ใช่ความล้มเหลว: โหลดรอบที่ใหม่กว่าไปแล้ว target มีข้อมูลใหม่กว่า
            # ถ้านับเป็น FAILED การ์ดนี้จะถูกหยิบมาลองใหม่ทุกครั้ง และ snapshot ของรอบนี้ไม่ถูกสร้าง
            load_status = "SKIPPED_OLDER_CYCLE"
        else:
            # ผลอื่น ๆ นับเป็น FAILED
            any_fail = True
            load_status = "FAILED"
        conn2 = connect()
        try:
            _set_load_status(conn2, cycle, req, load_status, commit=True)
        finally:
            conn2.close()

    # ปิดบริษัทที่ถึงรอบปิด ข้ามถ้า dry-run
    closures: List[Dict[str, Any]] = []
    if not dry_run:
        closures = ul.run_closures(cycle)
        if any(str(c.get("result", "")).startswith("FAILED") for c in closures):
            any_fail = True

    # snapshot ต่อ เฉพาะตอนไม่ dry-run และไม่มีอะไร fail
    snap_result: Optional[Dict[str, Any]] = None
    snapshots: Dict[str, Dict[str, Any]] = {}
    if not dry_run and do_snapshot:
        if any_fail:
            snap_result = {"result": "SNAPSHOT_SKIPPED_DUE_TO_FAILURE",
                           "note": "มี merge/closure ที่ fail — แก้ให้ครบก่อน snapshot"}
        else:
            snapshots = snap.snapshot_all(cycle)  # ไม่ force เพื่อให้ guard ทำงาน
            snap_result = snapshots.get("NON_SAP")  # คีย์เดิม "snapshot" = NON_SAP (เข้ากันได้)

    return {"status": "DONE", "cycle": cycle, "run_id": run_id, "dry_run": dry_run,
            "cutoff": cutoff.isoformat(), "scanned": len(loadable),
            "merged": [{"source_key": m.get("source_key"), "company": m.get("company"),
                        "result": m.get("result")} for m in merged],
            "closures": [{"source_key": c.get("source_key"), "company": c.get("company"),
                          "result": c.get("result")} for c in closures],
            "snapshot": snap_result, "snapshots": snapshots, "any_fail": any_fail}


def main() -> int:
    import json
    ap = argparse.ArgumentParser(
        description="Scan วันที่ 1 (unified): APPROVED → merge เข้า non_sap_target / sap_target ตามระบบของบริษัท → snapshot")
    ap.add_argument("--cycle", required=True, help="cycle_id เช่น 2027-01")
    ap.add_argument("--cutoff", default=None,
                    help="ISO-8601 พร้อม offset เช่น 2027-01-01T00:00:00+07:00 หรือ ...Z "
                         "(ว่าง = ตอนนี้ เวลาไทย)")
    ap.add_argument("--dry-run", action="store_true", help="ไม่เขียน target / ไม่ mark / ไม่ snapshot")
    ap.add_argument("--no-snapshot", action="store_true", help="ข้ามขั้น snapshot")
    a = ap.parse_args()
    cutoff = None
    if a.cutoff:
        # cutoff เทียบกับ responded_at ใน DB ซึ่งเป็นเวลาไทย -> แปลงเป็น ICT ให้ตรงกัน
        cutoff = datetime.fromisoformat(a.cutoff.replace("Z", "+00:00")).astimezone(
            timezone(timedelta(hours=7))).replace(tzinfo=None)
    r = scan_unified(a.cycle, cutoff=cutoff, dry_run=a.dry_run,
                     do_snapshot=not a.no_snapshot)
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    # exit code ให้ scheduler จับได้: 1 = merge/closure/snapshot ล้ม, 2 = snapshot ถูก BLOCKED
    # (ข้อมูลยังไม่ครบ ต้องตามงานหรือสั่ง --force), 0 = เรียบร้อย
    if r.get("any_fail"):
        return 1
    if r.get("snapshots"):
        return snap.worst_exit_code(r["snapshots"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
