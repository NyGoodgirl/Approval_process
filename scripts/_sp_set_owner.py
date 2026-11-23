"""Set DataOwnerEmail of one company row in the SharePoint list (test helper).

  py scripts/_sp_set_owner.py 0250 someone@example.com
"""
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts")); sys.path.insert(0, str(_ROOT / "src"))
from dotenv import load_dotenv

load_dotenv(_ROOT / ".env")
from setup_sharepoint_lists import Provisioner
from sync_routing_from_sharepoint import COL_COMPANY, COL_OWNER, _GRAPH

company, owner = sys.argv[1], sys.argv[2]
p = Provisioner()
name = os.environ.get("SP_APPROVER_LIST", "Approver Config").strip()
lst = p.find_list(name)
hits = [i for i in p.list_items(name) if str(i["fields"].get(COL_COMPANY, "")).strip() == company]
assert len(hits) == 1, f"expected 1 row for {company}, found {len(hits)}"
it = hits[0]
print(f"item {it['id']} {company}: owner {it['fields'].get(COL_OWNER)!r} -> {owner!r}")
p.patch(f"{_GRAPH}/sites/{p.site_id}/lists/{lst['id']}/items/{it['id']}/fields", {COL_OWNER: owner})
