"""Make the 'Source' column of the SharePoint 'Approver Config' list optional.

A row may then name only a company and System; the sync finds the hr source of that company
(src/source_discovery.py). Rows that fill Source in keep working. Changes only the required flag and
the description of that one column.

  py scripts/sp_make_source_optional.py --dry-run
  py scripts/sp_make_source_optional.py
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from urllib.parse import quote

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(_ROOT / ".env")
from setup_sharepoint_lists import Provisioner  # noqa: E402
from sync_routing_from_sharepoint import COL_SOURCE, _GRAPH  # noqa: E402

DESCRIPTION = "เว้นว่างได้ ระบบหา source จาก Company และ System ให้เอง"

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()

p = Provisioner()
name = os.environ.get("SP_APPROVER_LIST", "Approver Config").strip()
lst = p.find_list(name)
if lst is None:
    raise SystemExit(f"list {name!r} not found")
cols = list(p._pages(f"{_GRAPH}/sites/{p.site_id}/lists/{lst['id']}/columns"))
col = next((c for c in cols if c.get("name") == COL_SOURCE), None)
if col is None:
    raise SystemExit(f"column {COL_SOURCE!r} not found")
print(f"Source: required={col.get('required')} description={col.get('description')!r}")
if col.get("required") is False and col.get("description") == DESCRIPTION:
    print("already optional, nothing to do")
    raise SystemExit(0)
print(f"will set required=False and description={DESCRIPTION!r}")
if a.dry_run:
    print("[DRY-RUN] nothing written")
    raise SystemExit(0)
p.patch(f"{_GRAPH}/sites/{p.site_id}/lists/{lst['id']}/columns/{quote(COL_SOURCE)}",
        {"required": False, "description": DESCRIPTION})
print("updated")
