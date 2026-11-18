"""Register a WIDE source (an hr table/view mirrored column by column) in source_registry.

Checks first that the hr object matches the wide snapshot + target tables of its system, so a
source that would fail at send time is refused here. Does not touch routing_rule (that comes
from the SharePoint list through sync_routing_from_sharepoint.py) and does not overwrite an
existing row.

The SharePoint sync registers sources by itself when a list row leaves Source blank (it uses the
same checks, src/source_registration.py). Use this script for a source that does not follow the
hr.v_sap_<company> / hr.v_non_sap_<name> naming.

  py scripts/register_wide_source.py --source-key NON_SAP_UPPC --system NON_SAP \
      --view hr.v_non_sap_uppc --id-col scg_employee_id --dry-run
  py scripts/register_wide_source.py --source-key NON_SAP_UPPC --system NON_SAP \
      --view hr.v_non_sap_uppc --id-col scg_employee_id
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from _db import connect  # noqa: E402
import source_registration as sr  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--source-key", required=True)
    ap.add_argument("--system", required=True, choices=("NON_SAP", "SAP"))
    ap.add_argument("--view", required=True, help="hr object to read, e.g. hr.v_non_sap_uppc")
    ap.add_argument("--id-col", required=True, help="business key column in that object")
    ap.add_argument("--approval-type", default="HR")
    ap.add_argument("--refresh-days", type=int, default=30)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    conn = connect()
    try:
        cur = conn.cursor()
        try:
            n = sr.check_registration(cur, a.source_key, a.system, a.view, a.id_col)
        except sr.RegistrationError as exc:
            raise SystemExit(str(exc))
        print(f"OK: {a.view} matches the {a.system} snapshot/target ({n} data columns)")

        row = sr.get_registered(cur, a.source_key)
        if row is not None:
            print(f"already registered: {row} (left unchanged)")
            return 0
        print(f"will insert source_registry: {a.source_key} / {a.system} / {a.view} / "
              f"id_col={a.id_col} / layout=WIDE")
        if a.dry_run:
            print("[DRY-RUN] nothing written")
            return 0
        sr.register(cur, a.source_key, a.system, a.view, a.id_col,
                    approval_type=a.approval_type, refresh_days=a.refresh_days)
        conn.commit()
        print("registered.")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
