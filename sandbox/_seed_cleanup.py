"""ลบข้อมูล seed ของ _seed_and_preview.py (scope SEED_SRC_A). รันเมื่อตรวจดูเสร็จแล้ว.

รัน: .venv/bin/python sandbox/_seed_cleanup.py
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

SRC_A = "SEED_SRC_A"


def main() -> None:
    conn = connect()
    cur = conn.cursor()
    cur.execute("DELETE FROM approval.scan_load_log WHERE source_key = ?", SRC_A)
    cur.execute("DELETE FROM approval.approval_status WHERE source_key = ?", SRC_A)
    cur.execute("DELETE FROM approval.routing_rule WHERE source_key = ?", SRC_A)
    cur.execute("DELETE FROM approval.source_registry WHERE source_key = ?", SRC_A)
    conn.commit()

    cur.execute(
        "SELECT (SELECT COUNT(*) FROM approval.scan_load_log WHERE source_key=?) + "
        "(SELECT COUNT(*) FROM approval.approval_status WHERE source_key=?) + "
        "(SELECT COUNT(*) FROM approval.routing_rule WHERE source_key=?) + "
        "(SELECT COUNT(*) FROM approval.source_registry WHERE source_key=?)",
        SRC_A, SRC_A, SRC_A, SRC_A)
    left = cur.fetchone()[0]
    conn.close()
    print("cleanup SEED_SRC_A:", "CLEAN" if left == 0 else f"LEFTOVER={left}")


if __name__ == "__main__":
    main()
