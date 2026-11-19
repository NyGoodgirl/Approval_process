"""Add one company row to the SharePoint 'Approver Config' list.

The sync finds the source from the company code and System, so the list has no Source column.
Never edits or deletes an existing row.

  py scripts/sp_add_company_row.py --company 6590 --owner someone@example.com --admin boss@example.com --dry-run
  py scripts/sp_add_company_row.py --company 6590 --owner someone@example.com --admin boss@example.com
  py scripts/sp_add_company_row.py ... --inactive      # add the row with Active = No

Company name / short name / system come from data/Companycode-name.xlsx.
Run sync_routing_from_sharepoint.py afterwards to copy the row into routing_rule.
To add every company of the xlsx at once, use scripts/sp_seed_companies.py.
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
from setup_sharepoint_lists import Provisioner, read_companies  # noqa: E402
from sync_routing_from_sharepoint import (  # noqa: E402
    COL_ACTIVE, COL_ADMIN, COL_COMPANY, COL_MASTER_NAME, COL_MASTER_SHORT,
    COL_MASTER_SYSTEM, COL_OWNER, _GRAPH)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--company", required=True)
    ap.add_argument("--owner", required=True, help="data owner email (gets the card)")
    ap.add_argument("--admin", default="", help="admin email (optional; leave empty for none)")
    ap.add_argument("--inactive", action="store_true", help="add with Active = No")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    master = {c["Title"]: c for c in read_companies()}.get(a.company)
    if master is None:
        raise SystemExit(f"company {a.company} not in data/Companycode-name.xlsx")

    p = Provisioner()
    list_name = os.environ.get("SP_APPROVER_LIST", "Approver Config").strip()
    lst = p.find_list(list_name)
    if lst is None:
        raise SystemExit(f"list {list_name!r} not found")

    for it in p.list_items(list_name):
        if str(it.get("fields", {}).get(COL_COMPANY, "")).strip() == a.company:
            print(f"row already exists (item {it.get('id')}); left unchanged")
            return 0
    fields = {
        "Title": f"{a.company} - {master[COL_MASTER_NAME]}",
        COL_COMPANY: a.company,
        COL_OWNER: a.owner.strip(), COL_ADMIN: a.admin.strip(),
        COL_ACTIVE: not a.inactive,
        COL_MASTER_NAME: master[COL_MASTER_NAME], COL_MASTER_SHORT: master[COL_MASTER_SHORT],
        COL_MASTER_SYSTEM: master[COL_MASTER_SYSTEM],
    }
    print("will add row:", fields)
    if a.dry_run:
        print("[DRY-RUN] nothing written")
        return 0
    created = p.post(f"{_GRAPH}/sites/{p.site_id}/lists/{lst['id']}/items", {"fields": fields})
    print(f"row added (item {created.get('id')})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
