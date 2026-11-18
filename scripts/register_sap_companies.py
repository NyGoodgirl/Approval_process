"""Register the SAP company tables of hr as one WIDE source each (SAP_<company>).

Each hr.v_sap_<company> view becomes its own source_key, like NON_SAP_UPPC does for non-SAP.
Runs register_wide_source.py one company at a time: first a dry-run for every company; only if all
pass does it register for real. Registers sources only (no routing rule, so nobody gets a card).

  py scripts/register_sap_companies.py [--dry-run] [--companies 0250,0740]
"""
import argparse
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
ALL = ["0250", "0740", "0750", "0760", "0780", "1260", "1360", "7250", "7540"]

ap = argparse.ArgumentParser()
ap.add_argument("--dry-run", action="store_true")
ap.add_argument("--companies", default=",".join(ALL))
a = ap.parse_args()
companies = [c.strip() for c in a.companies.split(",") if c.strip()]


def run(company: str, dry: bool) -> bool:
    cmd = [sys.executable, str(_ROOT / "scripts" / "register_wide_source.py"),
           "--source-key", f"SAP_{company}", "--system", "SAP",
           "--view", f"hr.v_sap_{company}", "--id-col", "personnel_number"]
    if dry:
        cmd.append("--dry-run")
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(_ROOT))
    lines = [ln for ln in (p.stdout + p.stderr).splitlines()
             if "Warning" not in ln and "warnings.warn" not in ln and ln.strip()]
    print(f"  SAP_{company}: {'OK' if p.returncode == 0 else 'FAIL'} - {lines[-1] if lines else ''}")
    if p.returncode != 0:
        print("\n".join("      " + ln for ln in lines[-6:]))
    return p.returncode == 0


print("dry-run:")
ok = all([run(c, True) for c in companies])
if not ok:
    raise SystemExit("some companies failed the check; nothing registered")
if a.dry_run:
    raise SystemExit(0)
print("registering:")
if not all([run(c, False) for c in companies]):
    raise SystemExit("registration stopped on a failure")
print("done")
