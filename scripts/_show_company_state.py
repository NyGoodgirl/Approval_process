"""Read-only: registry + rule of one source, and the list row(s) of one company.

  py scripts/_show_company_state.py SAP_0750 0750
"""
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(_ROOT / ".env")
from _db import connect  # noqa: E402
import sync_routing_from_sharepoint as s  # noqa: E402

SK, CO = sys.argv[1], sys.argv[2]
c = connect()
cur = c.cursor()
cur.execute("SELECT source_key, source_system, src_view, id_col, [layout], active "
            "FROM approval.source_registry WHERE source_key = ?", SK)
print("source_registry:", [tuple(r) for r in cur.fetchall()])
cur.execute("SELECT source_key, routing_value, approver_upn, target_table, source_system, active "
            "FROM approval.routing_rule WHERE source_key = ? AND routing_value = ?", SK, CO)
print("routing_rule   :", [tuple(r) for r in cur.fetchall()])
cur.execute("SELECT change_type, new_active, changed_by, sp_item_id FROM approval.routing_rule_history "
            "WHERE source_key = ? AND routing_value = ? ORDER BY 1", SK, CO)
print("history        :", [tuple(r) for r in cur.fetchall()])
c.close()

g = s.Graph()
items = s.read_config_items(g, os.environ.get("SP_APPROVER_LIST", "Approver Config").strip())
for i in items:
    if i["company"] == CO:
        print("list row       :", {k: i[k] for k in ("item_id", "source", "company", "system", "active",
                                                    "sync_status", "sync_message")})
