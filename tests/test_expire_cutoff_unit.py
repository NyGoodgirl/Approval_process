"""Unit tests for the monthly cut-off in expire_and_resend — no DB, no network.

Proves the "lapse at the 1st" rule in isolation with a fake connection/store and
a stubbed send_card:

  1. cutoff_math          : _cycle_cutoff maps YYYY-MM to the 1st of next month
  2. cutoff_dec_rollover  : December cycle rolls the year over
  3. cutoff_bad_cycle     : non YYYY-MM returns None (never wrongly cut)
  4. before_cutoff_resend : overdue PENDING before the 1st -> EXPIRED then resent
  5. after_cutoff_lapsed  : overdue PENDING on/after the 1st -> EXPIRED, NOT resent
  6. boundary_is_lapse    : exactly 1st 00:00:00Z counts as lapsed (>= cutoff)
  7. not_due_untouched    : not yet expired -> skipped, never touched

Run: python3 tests/test_expire_cutoff_unit.py
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone

# ระบบเก็บ/เทียบเวลาเป็นเวลาไทย (ICT = UTC+7); cutoff = เที่ยงคืนวันที่ 1 เวลาไทย
_ICT = timezone(timedelta(hours=7))
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "scripts"))
sys.path.insert(0, str(_ROOT / "src"))

import approval_store as ast  # noqa: E402
import expire_and_resend as ear  # noqa: E402

_PASS, _FAIL = [], []


def _ok(name):
    _PASS.append(name)
    print(f"  PASS {name}")


def _fail(name, detail=""):
    _FAIL.append(name)
    print(f"  FAIL {name} {detail}")


def _check(name, cond, detail=""):
    _ok(name) if cond else _fail(name, detail)


# --- fakes -------------------------------------------------------------------

class FakeStore:
    """Stand-in for ApprovalStatusStore that records calls instead of hitting SQL."""

    def __init__(self, pending):
        self._pending = pending
        self.expired_calls = []   # (cycle_id, request_id, card_version)

    def list_pending(self, source_key=None):
        return list(self._pending)

    def mark_expired(self, *, cycle_id, request_id, card_version):
        self.expired_calls.append((cycle_id, request_id, card_version))
        return True  # pretend the row was still PENDING


class FakeConn:
    def close(self):
        pass


def _row(cycle, expires_iso, cv=1):
    return {
        "cycle_id": cycle, "request_id": "r1", "card_version": cv,
        "expires_at": expires_iso, "record_count": 5,
        "source_key": "SRC", "routing_value": "1000",
    }


def _run(pending, now_iso):
    """Run expire_and_resend against fakes; capture send_card (resend) calls."""
    sent = []

    def fake_send_card(**kwargs):
        sent.append(kwargs)
        return {"card_version": kwargs.get("card_version"), "event_id": "e",
                "http_status": 200}

    store = FakeStore(pending)
    orig_connect = ear.connect
    orig_store_cls = ear.ApprovalStatusStore
    orig_send = ear.send_card
    ear.connect = lambda: FakeConn()
    ear.ApprovalStatusStore = lambda conn, table: store
    ear.send_card = fake_send_card
    try:
        summary = ear.expire_and_resend(now_utc=now_iso, dry_run=True)
    finally:
        ear.connect = orig_connect
        ear.ApprovalStatusStore = orig_store_cls
        ear.send_card = orig_send
    return summary, store, sent


def main() -> int:
    # 1-3) pure cutoff math
    _check("cutoff_math",
           ear._cycle_cutoff("2026-11") == datetime(2026, 12, 1, tzinfo=_ICT),
           f"got {ear._cycle_cutoff('2026-11')}")
    _check("cutoff_dec_rollover",
           ear._cycle_cutoff("2026-12") == datetime(2027, 1, 1, tzinfo=_ICT),
           f"got {ear._cycle_cutoff('2026-12')}")
    _check("cutoff_bad_cycle",
           ear._cycle_cutoff("not-a-cycle") is None,
           f"got {ear._cycle_cutoff('not-a-cycle')}")

    # 4) overdue, still within cycle window (before the 1st) -> resend
    # cycle 2026-11, card expired 2026-11-15, now 2026-11-16 (< 2026-12-01 cutoff)
    summary, store, sent = _run(
        [_row("2026-11", "2026-11-15T12:00:00+07:00", cv=1)],
        "2026-11-16T01:00:00+07:00",
    )
    _check("before_cutoff_resend",
           summary["expired"] == 1 and summary["resent"] == 1
           and summary["lapsed"] == 0 and len(sent) == 1
           and sent[0]["card_version"] == 2,
           f"(summary={ {k: summary[k] for k in ('expired','resent','lapsed')} }, sent={len(sent)})")

    # 5) overdue, cycle already past (after the 1st) -> lapsed, NOT resent
    # cycle 2026-11, now 2026-12-02 (>= 2026-12-01 cutoff)
    summary, store, sent = _run(
        [_row("2026-11", "2026-11-30T12:00:00+07:00", cv=4)],
        "2026-12-02T01:00:00+07:00",
    )
    _check("after_cutoff_lapsed",
           summary["expired"] == 1 and summary["lapsed"] == 1
           and summary["resent"] == 0 and len(sent) == 0
           and store.expired_calls == [("2026-11", "r1", 4)],
           f"(summary={ {k: summary[k] for k in ('expired','resent','lapsed')} }, sent={len(sent)})")

    # 6) exactly at the boundary (1st 00:00:00 Thai time) counts as lapsed
    summary, store, sent = _run(
        [_row("2026-11", "2026-11-30T12:00:00+07:00", cv=1)],
        "2026-12-01T00:00:00+07:00",
    )
    _check("boundary_is_lapse",
           summary["lapsed"] == 1 and summary["resent"] == 0 and len(sent) == 0,
           f"(summary={ {k: summary[k] for k in ('expired','resent','lapsed')} })")

    # 6b) one second before the Thai boundary is still inside the cycle -> resend
    summary, store, sent = _run(
        [_row("2026-11", "2026-11-30T12:00:00+07:00", cv=1)],
        "2026-11-30T23:59:59+07:00",
    )
    _check("just_before_boundary_resend",
           summary["resent"] == 1 and summary["lapsed"] == 0 and len(sent) == 1,
           f"(summary={ {k: summary[k] for k in ('expired','resent','lapsed')} })")

    # 6c) timezone trap: 20:00Z on Nov 30 is already 03:00 on Dec 1 in Thailand,
    # so the cycle has lapsed even though the UTC date is still Nov 30
    summary, store, sent = _run(
        [_row("2026-11", "2026-11-30T12:00:00+07:00", cv=1)],
        "2026-11-30T20:00:00Z",
    )
    _check("utc_date_still_nov_but_thai_lapsed",
           summary["lapsed"] == 1 and summary["resent"] == 0 and len(sent) == 0,
           f"(summary={ {k: summary[k] for k in ('expired','resent','lapsed')} })")

    # 7) not yet expired -> skipped entirely (no expire, no resend, no lapse)
    summary, store, sent = _run(
        [_row("2026-11", "2026-11-20T12:00:00+07:00", cv=1)],
        "2026-11-18T01:00:00+07:00",
    )
    _check("not_due_untouched",
           summary["expired"] == 0 and summary["resent"] == 0
           and summary["lapsed"] == 0 and summary["skipped_not_due"] == 1
           and store.expired_calls == [],
           f"(summary={ {k: summary[k] for k in ('expired','resent','lapsed','skipped_not_due')} })")

    # 8) grace: card expires 06:00:40 tomorrow, job starts 06:00:00 -> still picked up
    summary, store, sent = _run(
        [_row("2026-11", "2026-11-11T06:00:40+07:00", cv=2)],
        "2026-11-11T06:00:00+07:00",
    )
    _check("grace_picks_up_drifted_card",
           summary["expired"] == 1 and summary["resent"] == 1 and len(sent) == 1,
           f"(summary={ {k: summary[k] for k in ('expired','resent','skipped_not_due')} })")

    # 8b) first card (sent 06:30) vs the 06:00 job -> within 60 min grace
    summary, store, sent = _run(
        [_row("2026-11", "2026-11-26T06:30:00+07:00", cv=1)],
        "2026-11-26T06:00:00+07:00",
    )
    _check("grace_picks_up_first_card",
           summary["resent"] == 1 and len(sent) == 1,
           f"(summary={ {k: summary[k] for k in ('expired','resent','skipped_not_due')} })")

    # 8c) beyond grace -> untouched (expires 07:01, now 06:00)
    summary, store, sent = _run(
        [_row("2026-11", "2026-11-26T07:01:00+07:00", cv=1)],
        "2026-11-26T06:00:00+07:00",
    )
    _check("beyond_grace_untouched",
           summary["expired"] == 0 and summary["skipped_not_due"] == 1,
           f"(summary={ {k: summary[k] for k in ('expired','skipped_not_due')} })")

    # 9) clamp: sent on the 30th at 06:00 -> expires 00:00 on the 1st (not 06:00 on the 31st)
    clamp = ast.clamp_expiry_to_cycle
    cut = datetime(2026, 12, 1, tzinfo=_ICT)
    sent_at = datetime(2026, 11, 30, 6, 0, tzinfo=_ICT)
    got = clamp(sent_at, sent_at + timedelta(hours=24), "2026-11")
    _check("clamp_sent_on_30th", got == cut, f"got {got}")

    # 9b) sent early in the month -> unchanged
    early = datetime(2026, 11, 25, 6, 30, tzinfo=_ICT)
    got = clamp(early, early + timedelta(hours=24), "2026-11")
    _check("clamp_early_unchanged", got == early + timedelta(hours=24), f"got {got}")

    # 9c) sent after the cut-off (manual resubmit) -> not clamped
    late = datetime(2026, 12, 2, 10, 0, tzinfo=_ICT)
    got = clamp(late, late + timedelta(hours=24), "2026-11")
    _check("clamp_after_cutoff_unchanged", got == late + timedelta(hours=24), f"got {got}")

    # 9d) bad cycle -> unchanged (never wrongly cut); December rolls the year
    got = clamp(early, early + timedelta(hours=24), "bad")
    _check("clamp_bad_cycle_unchanged", got == early + timedelta(hours=24), f"got {got}")
    dec = datetime(2026, 12, 31, 6, 0, tzinfo=_ICT)
    got = clamp(dec, dec + timedelta(hours=24), "2026-12")
    _check("clamp_december", got == datetime(2027, 1, 1, tzinfo=_ICT), f"got {got}")

    # 10) mark_decision at 00:30 on the 1st on a clamped card -> EXPIRED
    class _Store(ast.ApprovalStatusStore):
        def __init__(self):  # no DB
            pass

        def get(self, cycle_id, request_id):
            return {"status": "PENDING", "card_version": 3,
                    "expires_at": datetime(2026, 12, 1, 0, 0)}  # naive ICT, as stored

    res = _Store().mark_decision(
        cycle_id="2026-11", request_id="r1", card_version=3, decision="APPROVE",
        responded_by="u@x", responded_at="2026-12-01T00:30:00+07:00")
    _check("decision_after_cutoff_expired", res == "EXPIRED", f"got {res}")

    # 11) send_card warns when the clamped card lives < 2h (stderr), silent otherwise
    import io
    import contextlib
    import send_card as sc
    buf = io.StringIO()
    t = datetime(2026, 11, 30, 23, 50, tzinfo=_ICT)
    with contextlib.redirect_stderr(buf):
        sc._warn_short_expiry(t, clamp(t, t + timedelta(hours=24), "2026-11"), "2026-11")
    _check("short_expiry_warns", "[WARN]" in buf.getvalue() and "10 นาที" in buf.getvalue(),
           f"got {buf.getvalue()!r}")
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        sc._warn_short_expiry(early, early + timedelta(hours=24), "2026-11")
    _check("normal_expiry_silent", buf.getvalue() == "", f"got {buf.getvalue()!r}")

    print(f"\n{len(_PASS)} passed, {len(_FAIL)} failed")
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
