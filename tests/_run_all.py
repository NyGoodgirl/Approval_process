"""Runner: รันทุกเทสต์ในชุด แล้วสรุปผลลง _runall_result.txt (เลี่ยง terminal flaky).

รัน: py tests/_run_all.py
exit 0 ถ้าทุกชุดผ่าน, 1 ถ้ามีชุดใด fail
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_RESULT = _ROOT / "_runall_result.txt"

# flow เดิม (regression) + unified ใหม่
TESTS = [
    "test_store_azuresql.py",
    "test_scan_load.py",
    "test_scan_load_log.py",
    "test_expire_and_resend.py",
    "test_callback_endpoint.py",
    "test_snapshot.py",
    "test_unified.py",
    "test_scan_unified.py",
    "test_approval_snapshot.py",
    "test_sap_split.py",
    "test_source_discovery.py",   # หา source จากบริษัทใน hr + ลงทะเบียนอัตโนมัติ (อ่านอย่างเดียว)
]

_lines = []


def _emit(s: str) -> None:
    _lines.append(s)
    _RESULT.write_text("\n".join(_lines), encoding="utf-8")


def main() -> int:
    total_pass = total_fail = 0
    any_fail = False
    for t in TESTS:
        path = _ROOT / "tests" / t
        proc = subprocess.run([sys.executable, str(path)], capture_output=True, text=True)
        out = (proc.stdout or "") + (proc.stderr or "")
        # หาบรรทัดสรุป "<n> passed, <m> failed"
        summary = ""
        for line in out.splitlines():
            if "passed," in line and "failed" in line:
                summary = line.strip()
        if summary:
            try:
                p = int(summary.split(" passed")[0].strip())
                f = int(summary.split(",")[1].split(" failed")[0].strip())
                total_pass += p
                total_fail += f
            except Exception:
                pass
        status = "OK" if proc.returncode == 0 else "FAIL"
        if proc.returncode != 0:
            any_fail = True
        _emit(f"[{status}] {t}: {summary or '(no summary)'} (exit={proc.returncode})")
        if proc.returncode != 0:
            # เก็บ tail ของ output ช่วย debug
            tail = "\n".join(out.splitlines()[-25:])
            _emit("---- output tail ----\n" + tail + "\n---------------------")

    _emit(f"\nTOTAL: {total_pass} passed, {total_fail} failed across {len(TESTS)} suites")
    _emit("ALL SUITES PASSED" if not any_fail else "SOME SUITES FAILED")
    return 1 if any_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
