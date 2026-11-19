"""Print the state of every table the end-to-end flow touches (read-only helper)."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _db import connect

cycle = sys.argv[1] if len(sys.argv) > 1 else None
conn = connect(); cur = conn.cursor()

def show(title, sql, *params):
    cur.execute(sql, *params)
    rows = cur.fetchall()
    print(f"## {title} ({len(rows)})")
    for r in rows:
        print("  ", tuple(str(x) if x is not None else None for x in r))

show("source_registry (active WIDE)", "SELECT source_key, source_system, src_view, id_col, layout, active FROM approval.source_registry WHERE active=1 ORDER BY source_key")
show("routing_rule (non-HR_POSITION)", "SELECT source_key, routing_value, approver_upn, admin_upn, source_system, active, closed_from_cycle FROM approval.routing_rule WHERE source_key <> 'HR_POSITION' ORDER BY source_key")
show("approval_status", "SELECT cycle_id, request_id, status, card_version, record_count, load_status, responder_role, expires_at FROM approval.approval_status ORDER BY cycle_id, request_id, card_version")
show("snapshot headers", "SELECT cycle_id, source_key, company_code, card_version, row_count FROM approval.approval_snapshot_header ORDER BY cycle_id, source_key")
show("non_sap_target by source/state", "SELECT source_key, row_state, is_active, COUNT(*) FROM dbo.non_sap_target GROUP BY source_key,row_state,is_active ORDER BY 1,2,3")
show("sap_target by source/state", "SELECT source_key, row_state, is_active, COUNT(*) FROM dbo.sap_target GROUP BY source_key,row_state,is_active ORDER BY 1,2,3")
show("monthly snapshot tables", "SELECT name FROM sys.tables WHERE name LIKE 'NON_SAP[_]2%' OR name LIKE 'SAP[_]2%' ORDER BY name")
show("source_load_status", "SELECT source_key, company_code, last_cycle_id, last_result, active_rows FROM ops.source_load_status WHERE source_key <> 'HR_POSITION' ORDER BY 1,2")
if cycle:
    show(f"scan_load_log cycle {cycle}", "SELECT log_id, source_key, company_code, result, source_count, inserted_count, updated_count, deleted_count, nochange_count, error_message FROM approval.scan_load_log WHERE cycle_id=? ORDER BY log_id", cycle)
    show(f"approval_log cycle {cycle}", "SELECT event_id, request_id, decision, responded_by, responder_role, processing_status, retry_count FROM approval.approval_log WHERE cycle_id=? ORDER BY received_at", cycle)
conn.close()
