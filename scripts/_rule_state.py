"""Save / compare / restore the active flags of routing_rule around the old test suite.

Several old tests deactivate other sources' rules while they run and turn them back on at the end.
If one stops half way, rules stay off. This keeps a copy of (source_key, routing_value, active,
closed_from_cycle) only (no emails) so we can see and undo that.

  py scripts/_rule_state.py save  [file]
  py scripts/_rule_state.py diff  [file]
  py scripts/_rule_state.py restore [file]      # only touches active / closed_from_cycle of saved rows
"""
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
from _db import connect  # noqa: E402

mode = sys.argv[1] if len(sys.argv) > 1 else "diff"
path = Path(sys.argv[2]) if len(sys.argv) > 2 else _ROOT / "_rule_state_backup.json"

conn = connect()
cur = conn.cursor()
cur.execute("SELECT source_key, routing_value, CAST(active AS INT), closed_from_cycle "
            "FROM approval.routing_rule ORDER BY source_key, routing_value")
now = {f"{r[0]}|{r[1]}": [int(r[2]), r[3]] for r in cur.fetchall()}

if mode == "save":
    path.write_text(json.dumps(now, indent=0), encoding="utf-8")
    print(f"saved {len(now)} rules to {path.name}; active now: {sum(v[0] for v in now.values())}")
else:
    saved = json.loads(path.read_text(encoding="utf-8"))
    changed = {k: (saved.get(k), now.get(k)) for k in set(saved) | set(now) if saved.get(k) != now.get(k)}
    print(f"rules saved={len(saved)} now={len(now)}; differing={len(changed)}")
    for k, (a, b) in sorted(changed.items())[:30]:
        print(f"   {k}: saved={a} now={b}")
    if mode == "restore" and changed:
        for k, (a, b) in changed.items():
            if a is None:
                continue
            sk, rv = k.split("|", 1)
            cur.execute("UPDATE approval.routing_rule SET active = ?, closed_from_cycle = ? "
                        "WHERE source_key = ? AND routing_value = ?", a[0], a[1], sk, rv)
        conn.commit()
        print("restored")
conn.close()
