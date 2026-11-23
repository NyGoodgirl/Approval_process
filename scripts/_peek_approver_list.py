"""Read-only look at the SharePoint 'Approver Config' list (no writes anywhere).

  py scripts/_peek_approver_list.py            # summary by source + rows for company 6590
  py scripts/_peek_approver_list.py --company 0740
"""
import argparse
import os
import sys
from collections import Counter
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(_ROOT / ".env")
import sync_routing_from_sharepoint as s  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--company", default="6590")
a = ap.parse_args()

g = s.Graph()
items = s.read_config_items(g, os.environ.get("SP_APPROVER_LIST", "Approver Config").strip())
print(f"rows in list: {len(items)}")
print("by source:", dict(Counter(i["source"] for i in items)))
print("by system:", dict(Counter(i["system"] for i in items)))
print(f"\nrows for company {a.company}:")
for i in items:
    if i["company"] == a.company:
        print({k: i[k] for k in ("item_id", "source", "company", "owner", "admin", "active",
                                 "system", "sync_status", "sync_message")})
