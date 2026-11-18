"""Set Active = Yes/No on rows of the SharePoint 'Approver Config' list.

Changes only the Active column, only on the rows it names. Run sync_routing_from_sharepoint.py
afterwards to copy the change into routing_rule.

  py scripts/sp_set_active.py --source NON_SAP_UPPC --company 6590 --no  [--dry-run]
  py scripts/sp_set_active.py --source NON_SAP_UPPC --company 6590 --yes
  py scripts/sp_set_active.py --source HR_POSITION --all-companies --no   # every row of that source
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
from sync_routing_from_sharepoint import COL_ACTIVE, COL_COMPANY, COL_SOURCE, _GRAPH  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
ap.add_argument("--source", required=True)
ap.add_argument("--company", help="one company code")
ap.add_argument("--all-companies", action="store_true", help="every row of the source")
g = ap.add_mutually_exclusive_group(required=True)
g.add_argument("--yes", action="store_true")
g.add_argument("--no", action="store_true")
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()
if bool(a.company) == bool(a.all_companies):
    raise SystemExit("give exactly one of --company or --all-companies")

p = Provisioner()
name = os.environ.get("SP_APPROVER_LIST", "Approver Config").strip()
lst = p.find_list(name)
if lst is None:
    raise SystemExit(f"list {name!r} not found")
new = bool(a.yes)


def wanted(it) -> bool:
    f = it.get("fields", {})
    if str(f.get(COL_SOURCE, "")).strip() != a.source:
        return False
    return a.all_companies or str(f.get(COL_COMPANY, "")).strip() == a.company


hits = [it for it in p.list_items(name) if wanted(it)]
if not hits:
    raise SystemExit("no matching row")
if a.company and len(hits) != 1:
    raise SystemExit(f"expected exactly 1 row for {a.source}/{a.company}, found {len(hits)}")

changed = 0
for item in hits:
    f = item["fields"]
    cur_val = bool(f.get(COL_ACTIVE))
    label = f"item {item['id']} {a.source}/{str(f.get(COL_COMPANY, '')).strip()}"
    if cur_val == new:
        print(f"{label}: already {new}, skipped")
        continue
    print(f"{label}: Active {cur_val} -> {new}")
    if not a.dry_run:
        p.patch(f"{_GRAPH}/sites/{p.site_id}/lists/{lst['id']}/items/{item['id']}/fields", {COL_ACTIVE: new})
    changed += 1
print(f"{'[DRY-RUN] would change' if a.dry_run else 'changed'} {changed} of {len(hits)} rows")
