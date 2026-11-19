"""Read-only preflight before the full-flow test on the real current cycle."""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

CYCLE = sys.argv[1] if len(sys.argv) > 1 else "2026-11"
c = connect()
cur = c.cursor()


def q(title, sql, *p):
    cur.execute(sql, *p)
    rows = cur.fetchall()
    print(f"\n## {title} ({len(rows)})")
    for r in rows[:20]:
        print("  ", tuple(r))


q(f"approval_status in cycle {CYCLE}",
  "SELECT source_key, routing_value, status, load_status, card_version "
  "FROM approval.approval_status WHERE cycle_id = ?", CYCLE)
q("routing_rule with closed_from_cycle",
  "SELECT source_key, routing_value, closed_from_cycle, active FROM approval.routing_rule "
  "WHERE closed_from_cycle IS NOT NULL")
q("active routing_rule by source/system",
  "SELECT r.source_key, COALESCE(r.source_system, reg.source_system), COUNT(*) "
  "FROM approval.routing_rule r JOIN approval.source_registry reg ON reg.source_key = r.source_key "
  "WHERE r.active = 1 GROUP BY r.source_key, COALESCE(r.source_system, reg.source_system)")
q("existing monthly snapshot tables",
  "SELECT name FROM sys.tables WHERE name LIKE 'NON[_]SAP[_]2%' OR name LIKE 'SAP[_]2%'")
q("source_load_status for 6590", "SELECT * FROM ops.source_load_status WHERE company_code = '6590'")
c.close()
