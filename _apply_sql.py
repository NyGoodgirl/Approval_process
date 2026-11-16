"""apply ไฟล์ SQL (แยก batch ด้วย GO) + รายงานผลลงไฟล์. args: <sql_path>"""
import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect

sql_path = Path(sys.argv[1])
out = open(_ROOT / (sys.argv[2] if len(sys.argv) > 2 else "_apply_out.txt"), "w", encoding="utf-8")
def P(*a): out.write(" ".join(str(x) for x in a)+"\n"); out.flush()

text = sql_path.read_text(encoding="utf-8")
batches, cur_lines = [], []
for line in text.splitlines():
    if line.strip().upper() == "GO":
        chunk = "\n".join(cur_lines).strip()
        if chunk: batches.append(chunk)
        cur_lines = []
    else:
        cur_lines.append(line)
tail = "\n".join(cur_lines).strip()
if tail: batches.append(tail)

P(f"file: {sql_path.name}  batches: {len(batches)}")
conn = connect()
cur = conn.cursor()
try:
    for i, b in enumerate(batches, 1):
        try:
            cur.execute(b)
            # drain messages/PRINT
            while cur.nextset():
                pass
            conn.commit()
        except Exception as e:
            P(f"batch {i} FAILED: {type(e).__name__}: {str(e).splitlines()[0]}")
            P("  SQL:", b[:200].replace(chr(10), ' '))
            conn.rollback()
            raise
    P("APPLIED OK")
except Exception:
    P("MIGRATION FAILED")
finally:
    conn.close(); out.close()
