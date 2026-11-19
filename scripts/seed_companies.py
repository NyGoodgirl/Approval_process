"""Seed routing_rule จาก data/Companycode-name.xlsx (company code + ชื่อบริษัท).

ต้อง apply sql/migrate_company_name.sql ก่อน. รันซ้ำได้ (MERGE).
แถวที่ไม่มี Company Code จะถูกข้าม.

LEGACY: ใช้ scripts/sp_seed_companies.py (ใส่ลง SharePoint List) แทน สคริปต์นี้ปฏิเสธการเขียน
เว้นแต่ใส่ --i-know-this-is-legacy
ใช้:  python scripts/seed_companies.py [--source HR_POSITION] [--dry-run] [--i-know-this-is-legacy]
env : SEED_OWNER_UPN, SEED_ADMIN_UPN (ไม่ตั้ง = ใช้ค่า default ด้านล่าง)
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import openpyxl

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))

from _db import connect  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_XLSX = _ROOT / "data" / "Companycode-name.xlsx"
_OWNER = os.environ.get("SEED_OWNER_UPN", "natthuns@metrosystems.co.th")
_ADMIN = os.environ.get("SEED_ADMIN_UPN", "natthawu@scg.com")
# ปลายทางตามระบบ: SAP แยกตารางจาก NON_SAP (ดู src/target_systems.py)
_TARGET_BY_SYSTEM = {"SAP": "dbo.sap_target", "NON_SAP": "dbo.non_sap_target"}


def read_companies() -> list[tuple[str, str, str, str]]:
    ws = openpyxl.load_workbook(_XLSX, read_only=True)["Company"]
    out = []
    for code, full, short, sap, *_ in list(ws.iter_rows(values_only=True))[1:]:
        code = (str(code).strip() if code is not None else "")
        if not code:
            print(f"  ข้าม (ไม่มี company code): {full}")
            continue
        system = "SAP" if str(sap or "").strip().upper() == "Y" else "NON_SAP"
        out.append((code, (full or "").strip(), (short or "").strip(), system))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="HR_POSITION")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--i-know-this-is-legacy", action="store_true",
                    help="required to write: this seeds routing_rule directly (legacy, HR_POSITION by default)")
    args = ap.parse_args()
    if not args.dry_run and not args.i_know_this_is_legacy:
        print("REFUSED: seed_companies.py writes routing_rule directly (default source HR_POSITION, "
              "which is retired). Companies now go into the SharePoint list: "
              "scripts/sp_seed_companies.py, then src/sync_routing_from_sharepoint.py.\n"
              "Run with --i-know-this-is-legacy only on a throw-away database.", file=sys.stderr)
        return 2

    companies = read_companies()
    print(f"อ่านได้ {len(companies)} บริษัท -> source_key={args.source}")
    if args.dry_run:
        for c in companies:
            print("  ", c)
        return 0

    conn = connect()
    cur = conn.cursor()
    sql = f"""
        MERGE [{_SCHEMA}].[routing_rule] AS t
        USING (SELECT ? AS source_key, ? AS routing_value) AS s
            ON t.source_key = s.source_key AND t.routing_value = s.routing_value
        WHEN MATCHED THEN UPDATE SET
            company_name = ?, company_short_name = ?, source_system = ?,
            target_table = ?,
            approver_upn = ?, admin_upn = ?,
            updated_at = DATEADD(HOUR,7,SYSUTCDATETIME())
        WHEN NOT MATCHED THEN INSERT
            (source_key, routing_value, approver_upn, admin_upn, target_table,
             company_name, company_short_name, source_system)
            VALUES (s.source_key, s.routing_value, ?, ?, ?, ?, ?, ?);
    """
    try:
        for code, full, short, system in companies:
            target = _TARGET_BY_SYSTEM[system]
            cur.execute(sql, args.source, code, full, short, system, target, _OWNER, _ADMIN,
                        _OWNER, _ADMIN, target, full, short, system)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    print(f"seed สำเร็จ {len(companies)} แถว (owner={_OWNER}, admin={_ADMIN})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
