"""Run the old test suites one by one; keep each full output under /tmp/approval_tests/.

Does not touch _runall_result.txt. Prints one line per suite as soon as it finishes.

  py scripts/_run_old_tests.py [outdir]
"""
import re
import subprocess
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/approval_tests")
out.mkdir(parents=True, exist_ok=True)

SUITES = [
    "tests/smoke_schema.py",
    "tests/test_expire_cutoff_unit.py",
    "tests/test_store_azuresql.py",
    "tests/test_scan_load.py",
    "tests/test_scan_load_log.py",
    "tests/test_expire_and_resend.py",
    "tests/test_callback_endpoint.py",
    "tests/test_snapshot.py",
    "tests/test_unified.py",
    "tests/test_scan_unified.py",
    "tests/test_approval_snapshot.py",
    "tests/test_sap_split.py",
    "tests/test_source_discovery.py",
]
for rel in SUITES:
    t0 = time.time()
    try:
        p = subprocess.run([sys.executable, str(_ROOT / rel)], capture_output=True, text=True,
                           cwd=str(_ROOT), timeout=900)
        text, code = (p.stdout or "") + (p.stderr or ""), p.returncode
    except subprocess.TimeoutExpired as e:
        text, code = f"TIMEOUT after 900s\n{e.stdout or ''}", 124
    name = Path(rel).stem
    (out / f"{name}.log").write_text(text, encoding="utf-8")
    summ = ""
    for line in text.splitlines():
        if re.search(r"\d+ passed", line):
            summ = line.strip()
    print(f"[{'OK  ' if code == 0 else 'FAIL'}] {name:<28} exit={code:<3} {summ}  ({time.time() - t0:.0f}s)", flush=True)
print("done", flush=True)
