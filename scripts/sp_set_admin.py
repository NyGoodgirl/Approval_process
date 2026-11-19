"""Set (or clear) the AdminEmail of rows in the SharePoint 'Approver Config' list.

Changes only the AdminEmail column, only on the rows it names. Run
sync_routing_from_sharepoint.py afterwards to copy the change into routing_rule.

  py scripts/sp_set_admin.py --company 0250 --admin someone@scg.com [--dry-run]
  py scripts/sp_set_admin.py --company 0250 --clear
  py scripts/sp_set_admin.py --all-companies --admin someone@scg.com   # every row of the list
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
from setup_sharepoint_lists import Provisioner  # noqa: E402
from sync_routing_from_sharepoint import COL_ADMIN, COL_COMPANY, COL_OWNER, _GRAPH  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
ap.add_argument("--company", help="one company code")
ap.add_argument("--all-companies", action="store_true", help="every row of the list")
g = ap.add_mutually_exclusive_group(required=True)
g.add_argument("--admin", help="admin email")
g.add_argument("--clear", action="store_true", help="empty the AdminEmail")
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()
if bool(a.company) == bool(a.all_companies):
    raise SystemExit("give exactly one of --company or --all-companies")
new = "" if a.clear else a.admin.strip()

p = Provisioner()
name = os.environ.get("SP_APPROVER_LIST", "Approver Config").strip()
lst = p.find_list(name)
if lst is None:
    raise SystemExit(f"list {name!r} not found")
hits = [it for it in p.list_items(name)
        if a.all_companies or str(it["fields"].get(COL_COMPANY, "")).strip() == a.company]
if not hits:
    raise SystemExit("no matching row")

changed = 0
for it in hits:
    f = it["fields"]
    old = str(f.get(COL_ADMIN) or "").strip()
    company = str(f.get(COL_COMPANY, "")).strip()
    if old.lower() == new.lower():
        print(f"item {it['id']} {company}: already {new!r}, skipped")
        continue
    if new and new.lower() == str(f.get(COL_OWNER) or "").strip().lower():
        print(f"item {it['id']} {company}: admin equals the owner, skipped (the sync would reject it)")
        continue
    print(f"item {it['id']} {company}: AdminEmail {old!r} -> {new!r}")
    if not a.dry_run:
        p.patch(f"{_GRAPH}/sites/{p.site_id}/lists/{lst['id']}/items/{it['id']}/fields", {COL_ADMIN: new})
    changed += 1
print(f"{'[DRY-RUN] would change' if a.dry_run else 'changed'} {changed} of {len(hits)} rows")
