"""Is the SQL server reachable? Prints only yes/no and timings, never the host or credentials."""
import os
import socket
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
from dotenv import load_dotenv  # noqa: E402

load_dotenv(_ROOT / ".env")
host = os.environ.get("AZURE_SQL_SERVER", "")
if not host:
    raise SystemExit("AZURE_SQL_SERVER not set")
kind = "private-ip" if host.replace(".", "").isdigit() and (
    host.startswith(("10.", "192.168.")) or host.startswith("172.")) else "hostname"
print(f"server kind: {kind}")
t0 = time.time()
try:
    ip = socket.gethostbyname(host)
    print(f"dns: ok ({time.time() - t0:.1f}s)")
except Exception as e:  # noqa: BLE001
    print(f"dns: FAIL {type(e).__name__}")
    sys.exit(1)
t0 = time.time()
try:
    s = socket.create_connection((ip, 1433), timeout=10)
    s.close()
    print(f"tcp 1433: ok ({time.time() - t0:.1f}s)")
except Exception as e:  # noqa: BLE001
    print(f"tcp 1433: FAIL {type(e).__name__} after {time.time() - t0:.1f}s")
