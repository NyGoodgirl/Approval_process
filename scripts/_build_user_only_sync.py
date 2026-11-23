"""Build /tmp/sync_user_only.py = HEAD version of the sync file + only the user's own uncommitted work.

The user's part in src/sync_routing_from_sharepoint.py is exactly:
  (a) the functions reject_unknown_companies() and ods_has_data()
  (b) in run(): `ok, unknown = reject_unknown_companies(ok, existing, ods_has_data(conn))` and
      `bad = bad + locked + unknown`
Everything else in the working file is mine. The text of (a) is copied from the working file, so it is
byte for byte what the user wrote.
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REL = "src/sync_routing_from_sharepoint.py"
head = subprocess.run(["git", "show", f"HEAD:{REL}"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
work = (ROOT / REL).read_text(encoding="utf-8")

a0 = work.index("def reject_unknown_companies(")
a1 = work.index("def resolve_blank_sources(")
block_a = work[a0:a1]                      # the two user functions (+ trailing blank lines)

anchor = "def plan_changes("
assert head.count(anchor) == 1
out = head.replace(anchor, block_a + anchor, 1)

old = "        bad = bad + locked\n"
new = ("        ok, unknown = reject_unknown_companies(ok, existing, ods_has_data(conn))\n"
       "        bad = bad + locked + unknown\n")
assert out.count(old) == 1
out = out.replace(old, new, 1)

Path("/tmp/sync_user_only.py").write_text(out, encoding="utf-8")
print("wrote /tmp/sync_user_only.py", len(out.splitlines()), "lines")
sys.exit(0)
