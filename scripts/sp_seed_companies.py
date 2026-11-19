"""Add every company of data/Companycode-name.xlsx to the SharePoint 'Approver Config' list.

One row per company, Source left empty (the sync finds it from Company + System), Active = No.
A company that already has a row (any Source) is left alone. Rows are never edited or deleted.

Owner: the xlsx column 'Data Owner' when filled, otherwise --owner (a placeholder so the
required column is not empty; the row is inactive, so no card goes out until someone sets the
real owner and Active = Yes). Admin: the xlsx column 'SS Admin' when filled, otherwise empty.

  py scripts/sp_seed_companies.py --owner someone@example.com --dry-run
  py scripts/sp_seed_companies.py --owner someone@example.com
Run sync_routing_from_sharepoint.py afterwards to copy the rows into routing_rule.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(_ROOT / ".env")
from setup_sharepoint_lists import _XLSX, Provisioner  # noqa: E402
from sync_routing_from_sharepoint import (  # noqa: E402
    COL_ACTIVE, COL_ADMIN, COL_COMPANY, COL_MASTER_NAME, COL_MASTER_SHORT,
    COL_MASTER_SYSTEM, COL_OWNER, _GRAPH)


def read_master() -> list:
    """Rows of the Company sheet that have a company code, with owner/admin when filled."""
    import openpyxl

    ws = openpyxl.load_workbook(_XLSX, read_only=True, data_only=True)["Company"]
    out = []
    for code, full, short, sap, owner, admin, *_ in list(ws.iter_rows(values_only=True))[1:]:
        code = str(code).strip() if code is not None else ""
        if not code:
            continue
        out.append({
            "company": code, "name": (full or "").strip(), "short": (short or "").strip(),
            "system": "SAP" if str(sap or "").strip().upper() == "Y" else "NON_SAP",
            "owner": str(owner or "").strip(), "admin": str(admin or "").strip(),
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--owner", required=True, help="placeholder owner email for companies with no Data Owner in the xlsx")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    p = Provisioner()
    list_name = os.environ.get("SP_APPROVER_LIST", "Approver Config").strip()
    lst = p.find_list(list_name)
    if lst is None:
        raise SystemExit(f"list {list_name!r} not found")
    have = {str(it.get("fields", {}).get(COL_COMPANY, "")).strip() for it in p.list_items(list_name)}

    master = read_master()
    todo = [m for m in master if m["company"] not in have]
    print(f"xlsx companies: {len(master)}, already in list: {len(master) - len(todo)}, to add: {len(todo)}")
    added = 0
    for m in todo:
        owner = m["owner"] or a.owner.strip()
        fields = {
            "Title": f"{m['company']} - {m['name']}",
            COL_COMPANY: m["company"],
            COL_OWNER: owner, COL_ADMIN: m["admin"],
            COL_ACTIVE: False,
            COL_MASTER_NAME: m["name"], COL_MASTER_SHORT: m["short"], COL_MASTER_SYSTEM: m["system"],
        }
        print(f"  {'[DRY-RUN] ' if a.dry_run else ''}add {m['company']} {m['system']:8} {m['short']}"
              f"  owner={'xlsx' if m['owner'] else 'placeholder'}")
        if not a.dry_run:
            p.post(f"{_GRAPH}/sites/{p.site_id}/lists/{lst['id']}/items", {"fields": fields})
            added += 1
    print(f"{'would add' if a.dry_run else 'added'} {len(todo) if a.dry_run else added} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
