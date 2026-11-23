"""Read-only: companies of data/Companycode-name.xlsx that no hr view holds (for rejection tests)."""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))
from _db import connect  # noqa: E402
from setup_sharepoint_lists import read_companies  # noqa: E402
import source_discovery as sd  # noqa: E402

c = connect()
cur = c.cursor()
cmap, _ = sd.company_map(cur, sd.list_candidates(cur))
have = {code for (_system, code) in cmap}
master = read_companies()
missing = [(m["Title"], m["System"]) for m in master if m["Title"] not in have]
print(f"companies in the xlsx: {len(master)}, with data in hr: {len(master) - len(missing)}")
print("without data (first 8):", missing[:8])
c.close()
