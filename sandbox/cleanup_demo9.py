"""ลบข้อมูล demo ของ demo_snapshot_keep.py (scope DEMO9) — รันเมื่อตรวจเสร็จแล้ว.

รัน: DYLD_LIBRARY_PATH=/opt/homebrew/opt/openssl@3/lib .venv/bin/python sandbox/cleanup_demo9.py
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

SRC, CO, CYCLE, REQ = "HR_POSITION", "DEMO9", "2099-12", "DEMO9-REQ"


def main():
    conn = connect(); cur = conn.cursor()
    cur.execute("DELETE FROM dbo.non_sap_target WHERE source_key=? AND company_code=?", SRC, CO)
    cur.execute("DELETE r FROM approval.approval_snapshot r "
                "JOIN approval.approval_snapshot_header h ON h.snapshot_header_id=r.snapshot_header_id "
                "WHERE h.company_code=?", CO)
    cur.execute("DELETE FROM approval.approval_snapshot_header WHERE company_code=?", CO)
    cur.execute("DELETE FROM approval.approval_status WHERE cycle_id=? AND request_id=?", CYCLE, REQ)
    cur.execute("DELETE FROM approval.scan_load_log WHERE company_code=?", CO)
    cur.execute("DELETE FROM ops.source_load_status WHERE source_key=? AND company_code=?", SRC, CO)
    cur.execute("DELETE FROM dbo.ods_hr_position WHERE company_code=?", CO)
    cur.execute("DELETE FROM approval.routing_rule WHERE source_key=? AND routing_value=?", SRC, CO)
    conn.commit()
    # ยืนยันสะอาด
    cur.execute("SELECT (SELECT COUNT(*) FROM approval.approval_snapshot_header WHERE company_code=?) + "
                "(SELECT COUNT(*) FROM dbo.non_sap_target WHERE company_code=?) + "
                "(SELECT COUNT(*) FROM dbo.ods_hr_position WHERE company_code=?)", CO, CO, CO)
    left = cur.fetchone()[0]
    conn.close()
    print("cleanup DEMO9:", "CLEAN" if left == 0 else f"LEFTOVER={left}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
