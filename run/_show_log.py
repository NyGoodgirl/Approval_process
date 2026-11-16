"""พาดู log ของ unified — scan_load_log (merge/closure/snapshot) + SLA history.

default โชว์ DEMO_* ; ส่ง arg เป็น source_key อื่นได้ เช่น: py run/_show_log.py HR_POSITION
ไม่แก้/ไม่ลบข้อมูล. เขียนผล -> _show_log_out.txt
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

FILTER = sys.argv[1] if len(sys.argv) > 1 else "DEMO_"
_OUT = _ROOT / "_show_log_out.txt"
_L = []


def _p(s):
    _L.append(str(s)); _OUT.write_text("\n".join(_L), encoding="utf-8")


def _sec(cur, title, sql, params=()):
    _p("\n" + "=" * 78)
    _p(title)
    _p("=" * 78)
    cur.execute(sql, *params) if params else cur.execute(sql)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    _p(" | ".join(cols))
    _p("-" * 78)
    for r in rows:
        _p(" | ".join("" if v is None else str(v) for v in r))
    _p(f"({len(rows)} rows)")


def main():
    like = FILTER + "%"
    conn = connect(); cur = conn.cursor()

    _sec(cur, f"scan_load_log — merge/closure ({FILTER}*)  [result ไม่ใช่ SNAPSHOT]",
         "SELECT log_id, cycle_id, source_key, company_code, result, "
         "inserted_count AS ins, updated_count AS upd, deleted_count AS del, "
         "nochange_count AS noc, post_snapshot AS post_snap, "
         "CONVERT(varchar(19), finished_at, 120) AS finished "
         "FROM approval.scan_load_log "
         "WHERE source_key LIKE ? AND result NOT LIKE 'SNAPSHOT%' "
         "ORDER BY log_id", (like,))

    _sec(cur, "scan_load_log — snapshot (ทั้งระบบ)  [result LIKE SNAPSHOT*]",
         "SELECT TOP 10 log_id, cycle_id, result, "
         "active_before AS target_active, inserted_count AS snap_rows, "
         "error_message, CONVERT(varchar(19), finished_at, 120) AS finished "
         "FROM approval.scan_load_log WHERE result LIKE 'SNAPSHOT%' "
         "ORDER BY log_id DESC")

    _sec(cur, f"ops.v_source_sla_history — ช้ากว่า SLA กี่วัน ({FILTER}*)",
         "SELECT source_key, company_code, cycle_id, result, "
         "CONVERT(varchar(19), finished_at, 120) AS finished, "
         "expected_refresh_days AS sla_days, days_over_sla "
         "FROM ops.v_source_sla_history WHERE source_key LIKE ? "
         "ORDER BY source_key, company_code, cycle_id", (like,))

    _sec(cur, f"ops.v_source_freshness — flag ปัจจุบัน ({FILTER}*)",
         "SELECT source_key, company_code, last_cycle_id, last_result, "
         "active_rows, days_since_fresh, freshness_flag "
         "FROM ops.v_source_freshness WHERE source_key LIKE ? "
         "ORDER BY freshness_flag, source_key, company_code", (like,))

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
