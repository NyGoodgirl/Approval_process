"""ดูประวัติเต็มของ request เดียว — "request นี้ทำอะไรไปบ้าง"

รวม 3 ตารางที่ผูกด้วย request_id:
  approval.approval_status  สถานะปัจจุบัน (1 แถว, ค่าล่าสุด)
  approval.approval_log     ทุกครั้งที่กด approve/reject (append, ครบทุก event)
  approval.scan_load_log    ทุกครั้งที่ merge/closure/snapshot แตะ target (append)
และประกอบเป็น timeline เรียงตามเวลาจริง

ใช้งาน:
  py run/_show_request.py <request_id> [cycle_id]
  (ไม่ใส่ cycle_id = ดูทุก cycle ของ request นั้น)

อ่านอย่างเดียว ไม่แก้/ไม่ลบ. เขียนผล -> _show_request_out.txt
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

if len(sys.argv) < 2:
    print("usage: py run/_show_request.py <request_id> [cycle_id]", file=sys.stderr)
    raise SystemExit(2)

REQUEST_ID = sys.argv[1]
CYCLE_ID = sys.argv[2] if len(sys.argv) > 2 else None
_OUT = _ROOT / "_show_request_out.txt"
_L: list[str] = []


def _p(s: object) -> None:
    _L.append(str(s))
    _OUT.write_text("\n".join(_L), encoding="utf-8")


def _rows(cur):
    cols = [d[0] for d in cur.description]
    return cols, cur.fetchall()


def _sec(cur, title: str, sql: str, params=()):
    _p("\n" + "=" * 90)
    _p(title)
    _p("=" * 90)
    cur.execute(sql, *params) if params else cur.execute(sql)
    cols, rows = _rows(cur)
    _p(" | ".join(cols))
    _p("-" * 90)
    for r in rows:
        _p(" | ".join("" if v is None else str(v) for v in r))
    _p(f"({len(rows)} rows)")
    return rows


def main() -> None:
    conn = connect()
    cur = conn.cursor()

    # cycle filter ใช้ร่วมได้ทุก query
    cyc_sql = " AND cycle_id = ?" if CYCLE_ID else ""
    cyc_par = (CYCLE_ID,) if CYCLE_ID else ()

    _p(f"ประวัติของ request_id = {REQUEST_ID!r}" + (f" cycle = {CYCLE_ID}" if CYCLE_ID else " (ทุก cycle)"))

    # 1) สถานะปัจจุบัน (ค่าล่าสุด — ทับของเก่าเสมอ)
    _sec(cur,
         "1) approval_status — สถานะปัจจุบัน (snapshot ล่าสุด ไม่ใช่ประวัติ)",
         "SELECT cycle_id, request_id, status, card_version, resend_count, "
         "responded_by, responder_role, load_status, "
         "CONVERT(varchar(19), notified_at, 120) AS notified_ict, "
         "CONVERT(varchar(19), responded_at, 120) AS responded_ict, "
         "CONVERT(varchar(19), expires_at, 120) AS expires_ict, "
         "CONVERT(varchar(19), escalated_at, 120) AS escalated_ict, "
         "CONVERT(varchar(19), loaded_at, 120) AS loaded_ict "
         "FROM approval.approval_status WHERE request_id = ?" + cyc_sql,
         (REQUEST_ID, *cyc_par))

    # 2) ประวัติการกด (append — ครบทุกครั้ง รวม resend/reject แล้วส่งใหม่)
    _sec(cur,
         "2) approval_log — ทุกครั้งที่มีการกด approve/reject (ประวัติเต็ม)",
         "SELECT card_version AS cv, decision, responded_by, responder_role, "
         "acted_on_behalf_of AS on_behalf_of, "
         "CONVERT(varchar(19), responded_at, 120) AS pressed_at_ict, "
         "CONVERT(varchar(19), received_at, 120) AS received_at_ict, "
         "processing_status AS proc_status, error_type "
         "FROM approval.approval_log WHERE request_id = ?" + cyc_sql +
         " ORDER BY received_at",
         (REQUEST_ID, *cyc_par))

    # 3) ประวัติ merge เข้า target (append — ผูกด้วย request_id)
    _sec(cur,
         "3) scan_load_log — ทุกครั้งที่ merge/closure แตะ target ของ request นี้",
         "SELECT cycle_id, source_key, company_code, result, "
         "inserted_count AS ins, updated_count AS upd, deleted_count AS del, "
         "nochange_count AS noc, post_snapshot AS post_snap, "
         "CONVERT(varchar(19), started_at, 120) AS started_ict, "
         "CONVERT(varchar(19), finished_at, 120) AS finished_ict, "
         "LEFT(ISNULL(error_message,''), 50) AS note "
         "FROM approval.scan_load_log WHERE request_id = ?" + cyc_sql +
         " ORDER BY finished_at",
         (REQUEST_ID, *cyc_par))

    # 4) timeline รวม — เรียงทุกเหตุการณ์ตามเวลาจริง (UNION 3 แหล่ง)
    # ทุกคอลัมน์ข้อความใน UNION ต้อง COLLATE ให้ตรงกัน เพราะ key columns เป็น CS_AS
    # แต่ literal/คอลัมน์อื่นได้ DB default (Thai_CI_AS) -> ชนกันใน UNION ALL
    _coll = "COLLATE DATABASE_DEFAULT"
    _sec(cur,
         "4) TIMELINE รวม — request นี้ทำอะไรไปบ้าง เรียงตามเวลา",
         "SELECT CONVERT(varchar(19), ts, 120) AS ts_ict, event, detail FROM ("
         # ส่งการ์ด
         "  SELECT notified_at AS ts, "
         f"    'SENT v' + CAST(card_version AS varchar(10)) {_coll} AS event, "
         f"    'notified (resend_count=' + CAST(ISNULL(resend_count,0) AS varchar(10)) + ')' {_coll} AS detail "
         "  FROM approval.approval_status WHERE request_id = ? " + cyc_sql +
         "    AND notified_at IS NOT NULL "
         "  UNION ALL "
         # การกดแต่ละครั้ง
         "  SELECT received_at AS ts, "
         f"    decision + ' v' + CAST(card_version AS varchar(10)) {_coll} AS event, "
         f"    'by ' + responded_by {_coll} + ISNULL(' ('+responder_role+')' {_coll},'') AS detail "
         "  FROM approval.approval_log WHERE request_id = ? " + cyc_sql +
         "  UNION ALL "
         # merge/closure
         "  SELECT finished_at AS ts, "
         f"    'MERGE ' + result {_coll} AS event, "
         f"    source_key {_coll} + '/' + ISNULL(company_code {_coll},'') + ' ins=' + CAST(inserted_count AS varchar(10)) "
         "      + ' upd=' + CAST(updated_count AS varchar(10)) "
         "      + ' del=' + CAST(deleted_count AS varchar(10)) AS detail "
         "  FROM approval.scan_load_log WHERE request_id = ? " + cyc_sql +
         "    AND result NOT LIKE 'SNAPSHOT%' "
         ") t ORDER BY ts",
         (REQUEST_ID, *cyc_par, REQUEST_ID, *cyc_par, REQUEST_ID, *cyc_par))

    conn.close()
    _p("\nDONE")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        _L.append("EXCEPTION:\n" + traceback.format_exc())
        _OUT.write_text("\n".join(_L), encoding="utf-8")
        raise
