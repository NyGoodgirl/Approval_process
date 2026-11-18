"""Delete rows of the SharePoint 'Approver Config' list: one row by item id, or every row of a source.

Shows what it would delete first and deletes nothing without --yes. It refuses when any selected row
is active, so a live approver cannot be removed by a typo. Deleting a row does NOT switch off its
routing rule or touch the database (the sync never does that on its own); the rule keeps the
approver and admin that were synced, which is the record of who they were.

  py scripts/sp_delete_row.py --item-id 47            # shows the row, deletes nothing
  py scripts/sp_delete_row.py --item-id 47 --yes
  py scripts/sp_delete_row.py --source HR_POSITION --all            # shows every row of the source
  py scripts/sp_delete_row.py --source HR_POSITION --all --yes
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
ap.add_argument("--item-id", help="one row by its item id")
ap.add_argument("--source", help="with --all: every row whose Source is this")
ap.add_argument("--all", action="store_true", help="delete every row of --source")
ap.add_argument("--yes", action="store_true", help="really delete")
a = ap.parse_args()
if bool(a.item_id) == bool(a.source and a.all):
    raise SystemExit("give either --item-id N, or --source S --all")

p = Provisioner()
name = os.environ.get("SP_APPROVER_LIST", "Approver Config").strip()
lst = p.find_list(name)
if lst is None:
    raise SystemExit(f"list {name!r} not found")
items = p.list_items(name)
if a.item_id:
    rows = [it for it in items if str(it.get("id")) == str(a.item_id)]
else:
    rows = [it for it in items if str(it.get("fields", {}).get(COL_SOURCE, "")).strip() == a.source]
if not rows:
    raise SystemExit("no matching row")


def label(it) -> str:
    f = it["fields"]
    return (f"item {it.get('id')}: source={f.get(COL_SOURCE)!r} company={f.get(COL_COMPANY)!r} "
            f"active={f.get(COL_ACTIVE)}")


active = [it for it in rows if it["fields"].get(COL_ACTIVE)]
if len(rows) <= 5:
    for it in rows:
        f = it["fields"]
        print(f"{label(it)} status={f.get('SyncStatus')!r} message={f.get('SyncMessage')!r}")
else:
    print(f"{len(rows)} rows selected, e.g. {label(rows[0])}")
    print("companies:", ", ".join(sorted(str(it['fields'].get(COL_COMPANY, '')).strip() for it in rows)))
print(f"rows in the list: {len(items)}; selected: {len(rows)}; active among them: {len(active)}")
if active:
    raise SystemExit("STOP: some selected rows are active: "
                     + ", ".join(str(it.get("id")) for it in active) + " (set Active = No first)")
if not a.yes:
    print("nothing deleted (add --yes)")
    raise SystemExit(0)

failed = []
for it in rows:
    r = p._requests.delete(f"{_GRAPH}/sites/{p.site_id}/lists/{lst['id']}/items/{it['id']}",
                           headers=p._h, timeout=60)
    if not r.ok:
        failed.append((it.get("id"), r.status_code))
print(f"deleted {len(rows) - len(failed)} of {len(rows)} rows" + (f"; failed: {failed}" if failed else ""))
raise SystemExit(1 if failed else 0)
