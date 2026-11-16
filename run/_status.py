"""พิมพ์สถานะคำขอ + แถว target ล่าสุด (read-only) — เรียกโดย run/status.ps1."""
from __future__ import annotations

import os
import sys
from pathlib import Path

# บังคับ stdout/stderr เป็น UTF-8 กัน mojibake (Ñ Ó ý) บน Windows console
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")  # Python 3.7+
    except (AttributeError, ValueError):
        pass

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

from _db import connect  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_LIMIT = int(sys.argv[1]) if len(sys.argv) > 1 else 15


def main() -> int:
    conn = connect()
    cur = conn.cursor()

    # แจ้งเตือนก่อนอื่น: EXPIRED ที่ค้าง = การ์ดที่ไม่ถูกตัดสินใจจนตกรอบโหลด (ไม่ resend แล้ว)
    # ต่างจาก EXPIRED ชั่วคราวระหว่างวันซึ่งถูก resend กลับเป็น PENDING ทันที จึงแทบไม่ค้าง
    cur.execute(
        f"SELECT s.cycle_id, s.request_id, s.card_version, "
        f"COALESCE(s.resend_count,0), s.source_key, s.routing_value, "
        f"CONVERT(varchar(19), s.expires_at, 120), "
        f"COALESCE(r.company_name,'-') "
        f"FROM [{_SCHEMA}].[approval_status] s "
        f"LEFT JOIN [{_SCHEMA}].[routing_rule] r "
        f"ON r.source_key = s.source_key AND r.routing_value = s.routing_value "
        f"WHERE s.status = 'EXPIRED' "
        f"ORDER BY s.cycle_id, s.source_key, s.routing_value",
    )
    lapsed = cur.fetchall()
    if lapsed:
        print("=" * 72)
        print(f"⚠  EXPIRED ค้าง {len(lapsed)} รายการ — ไม่ถูกตัดสินใจจนตกรอบ (ต้องตามแก้)")
        print("=" * 72)
        print(f"  {'cycle':<10} {'request':<22} {'v':<3} {'resend':<7} "
              f"{'source/routing':<24} {'company name':<40} expires")
        for r in lapsed:
            src = f"{r[4] or '-'}/{r[5] or '-'}"
            print(f"  {str(r[0]):<10} {str(r[1]):<22} {str(r[2]):<3} "
                  f"{str(r[3]):<7} {src:<24} {str(r[7])[:38]:<40} {str(r[6] or '-')}")
        print()

    print(f"=== approval_status (ล่าสุด {_LIMIT} แถว) ===")
    cur.execute(
        f"SELECT TOP (?) s.cycle_id, s.request_id, s.status, s.card_version, "
        f"COALESCE(s.load_status,'-'), CONVERT(varchar(19), s.expires_at, 120), "
        f"s.routing_value, COALESCE(r.company_name,'-') "
        f"FROM [{_SCHEMA}].[approval_status] s "
        f"LEFT JOIN [{_SCHEMA}].[routing_rule] r "
        f"ON r.source_key = s.source_key AND r.routing_value = s.routing_value "
        f"ORDER BY s.updated_at DESC",
        _LIMIT,
    )
    rows = cur.fetchall()
    if not rows:
        print("  (ไม่มีข้อมูล)")
    else:
        print(f"  {'cycle':<10} {'request':<22} {'status':<18} {'v':<3} "
              f"{'load':<16} {'company':<8} {'company name':<40} expires")
        for r in rows:
            print(f"  {str(r[0]):<10} {str(r[1]):<22} {str(r[2]):<18} "
                  f"{str(r[3]):<3} {str(r[4]):<16} {str(r[6] or '-'):<8} "
                  f"{str(r[7])[:38]:<40} {str(r[5] or '-')}")

    print(f"\n=== dbo.hr_position_target (ล่าสุด {_LIMIT} แถว) ===")
    try:
        cur.execute(
            "SELECT TOP (?) company_code, position_id, employee_name, "
            "is_active, row_state, cycle_id "
            "FROM [dbo].[hr_position_target] ORDER BY row_sk DESC",
            _LIMIT,
        )
        trows = cur.fetchall()
        if not trows:
            print("  (ไม่มีข้อมูล)")
        else:
            print(f"  {'company':<9} {'position':<10} {'name':<22} "
                  f"{'active':<7} {'state':<10} cycle")
            for r in trows:
                print(f"  {str(r[0]):<9} {str(r[1]):<10} {str(r[2]):<22} "
                      f"{str(bool(r[3])):<7} {str(r[4]):<10} {str(r[5])}")
    except Exception as e:  # target table อาจยังไม่ถูกสร้าง
        print(f"  (อ่าน target ไม่ได้: {type(e).__name__})")

    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
