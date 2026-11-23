"""Read-only check of the WIDE layout helpers against the real DB (no writes)."""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from _db import connect  # noqa: E402
import wide_layout as wl  # noqa: E402

c = connect()
cur = c.cursor()

cur.execute("SELECT source_key, [layout] FROM approval.source_registry")
print("registry layout:", [tuple(r) for r in cur.fetchall()])

cols = wl.snapshot_data_columns(cur, "NON_SAP")
print(f"snapshot data columns: {len(cols)}")

# 1) matching view -> should pass silently
wl.check_view_matches(cur, "[hr].[v_non_sap_uppc]", cols, "scg_employee_id")
print("v_non_sap_uppc vs non_sap snapshot: MATCH")
wl.check_view_matches(cur, "[hr].[v_non_sap_sovi]" if False else "[hr].[non_sap_sovi]",
                      cols, "scg_employee_id")
print("non_sap_sovi (table) vs non_sap snapshot: MATCH")

# 2) a view of the other shape -> must be rejected with a clear message
try:
    wl.check_view_matches(cur, "[hr].[v_sap_0740]", cols, "scg_employee_id")
    print("v_sap_0740 vs non_sap snapshot: UNEXPECTEDLY PASSED")
except SystemExit as e:
    print("v_sap_0740 vs non_sap snapshot: REJECTED ->", str(e)[:160], "...")

# 3) missing id_col -> rejected
try:
    wl.check_view_matches(cur, "[hr].[v_non_sap_uppc]", cols, "no_such_col")
    print("bad id_col: UNEXPECTEDLY PASSED")
except SystemExit as e:
    print("bad id_col: REJECTED ->", e)

# 4) SAP snapshot table does not exist yet -> clear message
try:
    wl.snapshot_data_columns(cur, "SAP")
    print("SAP snapshot: UNEXPECTEDLY EXISTS")
except SystemExit as e:
    print("SAP snapshot missing:", e)
c.close()
