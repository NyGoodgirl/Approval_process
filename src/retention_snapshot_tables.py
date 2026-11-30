"""Retention for monthly snapshot tables only: drop dbo.NON_SAP_<yyyyMM> / dbo.SAP_<yyyyMM>
once they are older than 12 months.

Touches nothing else (no log tables, no approval snapshots, no targets).

Age rule (month of the table name vs. current month in ICT):
    age_months = (now_year*12 + now_month) - (tbl_year*12 + tbl_month)
    drop when age_months >= --months (default 12), i.e. once a full year has passed
e.g. on 2026-11: NON_SAP_202511 (age 12) is dropped, NON_SAP_202512 (age 11) is kept.

Only names matching exactly (NON_SAP|SAP)_<yyyy><01-12> are considered, so
NON_SAP_202510__tmp, non_sap_target, etc. are never matched.

Run:
  py src/retention_snapshot_tables.py --dry-run   # list only
  py src/retention_snapshot_tables.py             # drop
  py src/retention_snapshot_tables.py --months 18
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Tuple

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))

from _db import connect  # noqa: E402

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_NAME_RE = re.compile(r"^(NON_SAP|SAP)_(\d{4})(0[1-9]|1[0-2])$")

_MIN_MONTHS = 12  # never keep less than a year
_DEFAULT_MONTHS = 12


def _snap_schema() -> str:
    name = os.environ.get("SNAPSHOT_SCHEMA", "dbo")
    if not _IDENT_RE.fullmatch(name):
        raise SystemExit(f"SNAPSHOT_SCHEMA ไม่ใช่ชื่อ schema ที่ปลอดภัย: {name!r}")
    return name


def _now_ict() -> datetime:
    return datetime.now(timezone(timedelta(hours=7))).replace(tzinfo=None)


def expired_tables(names: List[str], *, months: int, now: datetime) -> List[Tuple[str, int]]:
    """Return (name, age_months) for names that match the pattern and are at least `months` old."""
    now_idx = now.year * 12 + now.month
    out = []
    for n in names:
        m = _NAME_RE.fullmatch(n)
        if not m:
            continue
        age = now_idx - (int(m.group(2)) * 12 + int(m.group(3)))
        if age >= months:
            out.append((n, age))
    return sorted(out)


def purge(*, months: int = _DEFAULT_MONTHS, dry_run: bool = False,
          now: Optional[datetime] = None) -> dict:
    if months < _MIN_MONTHS:
        raise SystemExit(f"--months={months} ต่ำกว่าขั้นต่ำ {_MIN_MONTHS} เดือน — ปฏิเสธ")
    schema = _snap_schema()
    now = now or _now_ict()
    dropped: List[str] = []
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT t.name FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id "
            "WHERE s.name = ? AND (t.name LIKE 'NON[_]SAP[_]%' OR t.name LIKE 'SAP[_]%')",
            schema)
        names = [r[0] for r in cur.fetchall()]
        todo = expired_tables(names, months=months, now=now)
        if not dry_run:
            for name, _age in todo:
                # name passed _NAME_RE and schema passed _IDENT_RE, safe to inline
                cur.execute(f"DROP TABLE [{schema}].[{name}]")
                conn.commit()
                dropped.append(name)
    return {"schema": schema, "months": months, "dry_run": dry_run,
            "matched": [n for n, _ in todo], "ages": dict(todo), "dropped": dropped}


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(
        description="ลบตาราง snapshot รายเดือน NON_SAP_<yyyyMM> / SAP_<yyyyMM> ที่เก่ากว่า 1 ปี")
    ap.add_argument("--months", type=int, default=_DEFAULT_MONTHS,
                    help=f"เก็บกี่เดือน (default {_DEFAULT_MONTHS}, ขั้นต่ำ {_MIN_MONTHS})")
    ap.add_argument("--dry-run", action="store_true", help="แสดงรายการที่จะลบ ไม่ลบจริง")
    args = ap.parse_args(argv)
    try:
        res = purge(months=args.months, dry_run=args.dry_run)
    except SystemExit:
        raise
    except Exception as exc:  # pragma: no cover
        print(f"[retention-snapshot] ERROR: {exc}", file=sys.stderr)
        return 1
    mode = "DRY-RUN (ไม่ลบจริง)" if res["dry_run"] else "DROP"
    print(f"[retention-snapshot] {mode} — เก็บ {res['months']} เดือน · schema {res['schema']}")
    for n in res["matched"]:
        flag = "ลบแล้ว" if n in res["dropped"] else "จะลบ"
        print(f"  - {n:20s} อายุ {res['ages'][n]} เดือน ({flag})")
    print(f"  = {'ลบแล้ว' if not res['dry_run'] else 'จะลบ'} {len(res['matched'])} ตาราง")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
