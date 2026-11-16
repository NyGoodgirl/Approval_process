"""เช็กว่า approval_status มีคอลัมน์อะไรบ้าง (ยืนยัน reject_reason หายแล้ว)."""
from __future__ import annotations
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect  # noqa: E402

with connect() as conn:
    cur = conn.cursor()
    cur.execute(
        """
        SELECT c.name FROM sys.columns c
        WHERE c.object_id = OBJECT_ID(N'[approval].[approval_status]')
        ORDER BY c.column_id
        """
    )
    cols = [r[0] for r in cur.fetchall()]
    print("approval_status columns:")
    for c in cols:
        print(f"  {c}")
    print("\nreject_reason present:", "reject_reason" in cols)
    print("comment present:", "comment" in cols)
