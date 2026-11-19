"""Read-only: show the state of a test source across the tables the flow uses.

  py scripts/_show_flow_state.py [source_key] [cycle]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect  # noqa: E402

SK = sys.argv[1] if len(sys.argv) > 1 else "NON_SAP_UPPC"
CY = sys.argv[2] if len(sys.argv) > 2 else "2026-11"
c = connect()
cur = c.cursor()


def q(title, sql, *p):
    cur.execute(sql, *p)
    rows = cur.fetchall()
    print(f"\n## {title} ({len(rows)})")
    for r in rows[:12]:
        print("  ", tuple(r))


q("source_registry", "SELECT source_key, source_system, src_view, id_col, [layout], active "
                     "FROM approval.source_registry WHERE source_key = ?", SK)
q("routing_rule", "SELECT routing_value, approver_upn, admin_upn, target_table, source_system, active "
                  "FROM approval.routing_rule WHERE source_key = ?", SK)
q("approval_status", "SELECT cycle_id, request_id, status, card_version, record_count, responded_by, "
                     "responder_role, load_status, event_id FROM approval.approval_status "
                     "WHERE source_key = ? AND cycle_id = ?", SK, CY)
q("snapshot headers", "SELECT cycle_id, company_code, card_version, row_count FROM "
                      "approval.approval_snapshot_header WHERE source_key = ?", SK)
for tbl in ("dbo.non_sap_target", "dbo.sap_target"):
    q(f"{tbl} by state", f"SELECT row_state, is_active, COUNT(*) FROM {tbl} "
                         "WHERE source_key = ? GROUP BY row_state, is_active", SK)
q("scan_load_log", "SELECT cycle_id, company_code, result, source_count, inserted_count, updated_count, "
                   "deleted_count, error_message FROM approval.scan_load_log WHERE source_key = ? "
                   "ORDER BY log_id", SK)
q("source_load_status", "SELECT * FROM ops.source_load_status WHERE source_key = ?", SK)
c.close()
