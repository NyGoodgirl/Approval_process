"""พิมพ์ scan_load_log (log การ merge) — เรียกโดย run/scanlog.ps1.

args: [limit] [cycle]  (cycle เว้นว่าง = ทุก cycle)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_LIMIT = int(sys.argv[1]) if len(sys.argv) > 1 else 20
_CYCLE = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else None


def main() -> int:
    conn = connect()
    cur = conn.cursor()
    where = "WHERE cycle_id = ?" if _CYCLE else ""
    params = [_LIMIT] + ([_CYCLE] if _CYCLE else [])
    cur.execute(
        f"SELECT TOP (?) cycle_id, company_code, result, source_count, "
        f"inserted_count, updated_count, deleted_count, nochange_count, "
        f"dry_run, CONVERT(varchar(19), finished_at, 120) "
        f"FROM [{_SCHEMA}].[scan_load_log] {where} ORDER BY log_id DESC",
        *params,
    )
    rows = cur.fetchall()
    scope = f" (cycle {_CYCLE})" if _CYCLE else ""
    print(f"=== scan_load_log{scope} — ล่าสุด {_LIMIT} แถว ===")
    if not rows:
        print("  (ไม่มี log)")
    else:
        print(f"  {'cycle':<9}{'company':<9}{'result':<22}{'src':<5}{'ins':<5}"
              f"{'upd':<5}{'del':<5}{'noc':<5}{'dry':<4}finished")
        for r in rows:
            print(f"  {str(r[0]):<9}{str(r[1] or '-'):<9}{str(r[2]):<22}{str(r[3] or 0):<5}"
                  f"{str(r[4]):<5}{str(r[5]):<5}{str(r[6]):<5}{str(r[7]):<5}"
                  f"{str(bool(r[8])):<4}{r[9]}")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
