"""Add one (source, company) row to the SharePoint 'Approver Config' list.

Also adds the source to the Choice values of the 'Source' column when it is missing (without
that the list does not accept the value). Never edits or deletes an existing row.

  py scripts/sp_add_source_row.py --source NON_SAP_UPPC --company 6590 \
      --owner someone@example.com --dry-run
  py scripts/sp_add_source_row.py --source NON_SAP_UPPC --company 6590 --owner someone@example.com
  py scripts/sp_add_source_row.py ... --inactive      # add the row with Active = No

Company name / short name / system come from data/Companycode-name.xlsx.
Run sync_routing_from_sharepoint.py afterwards to copy the row into routing_rule.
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
    COL_MASTER_SYSTEM, COL_OWNER, COL_SOURCE, _GRAPH)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--source", default="",
                    help="leave out to let the sync find the source from the company and System")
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
    list_id = lst["id"]

    # 1) the Source column must accept the new value
    cols = list(p._pages(f"{_GRAPH}/sites/{p.site_id}/lists/{list_id}/columns"))
    src_col = next((c for c in cols if c.get("name") == COL_SOURCE), None)
    if src_col is None or "choice" not in src_col:
        raise SystemExit(f"column {COL_SOURCE!r} is not a Choice column")
    choices = list(src_col["choice"].get("choices", []))
    print(f"Source choices now: {choices}")
    if a.source and a.source not in choices:
        print(f"will add choice {a.source!r} to column {COL_SOURCE}")
        if not a.dry_run:
            body = {"choice": {**src_col["choice"], "choices": choices + [a.source]}}
            p.patch(f"{_GRAPH}/sites/{p.site_id}/lists/{list_id}/columns/{src_col['id']}", body)
            print("choice added")

    # 2) the row (skip when the pair is already there)
    for it in p.list_items(list_name):
        f = it.get("fields", {})
        if (str(f.get(COL_SOURCE, "")).strip(), str(f.get(COL_COMPANY, "")).strip()) == (a.source, a.company):
            print(f"row already exists (item {it.get('id')}); left unchanged")
            return 0
    fields = {
        "Title": f"{a.company} - {master[COL_MASTER_NAME]}",
        **({COL_SOURCE: a.source} if a.source else {}),
        COL_COMPANY: a.company,
        COL_OWNER: a.owner.strip(), COL_ADMIN: a.admin.strip(),
        COL_ACTIVE: not a.inactive,
        COL_MASTER_NAME: master[COL_MASTER_NAME], COL_MASTER_SHORT: master[COL_MASTER_SHORT],
        COL_MASTER_SYSTEM: master[COL_MASTER_SYSTEM],
    }
    print("will add row:", {k: v for k, v in fields.items()})
    if a.dry_run:
        print("[DRY-RUN] nothing written")
        return 0
    created = p.post(f"{_GRAPH}/sites/{p.site_id}/lists/{list_id}/items", {"fields": fields})
    print(f"row added (item {created.get('id')})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
