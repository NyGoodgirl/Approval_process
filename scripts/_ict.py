"""Thai-time (ICT = UTC+7) helpers for tests, demos and mock data.

The system stores wall-clock Thai time in the database (see approval_store._ICT and
the DATEADD(HOUR, 7, SYSUTCDATETIME()) used across src/). Mock data must follow the
same rule, otherwise it ends up 7 hours behind and cutoff/expiry comparisons drift.

Use these instead of datetime.now(timezone.utc) or a bare SYSUTCDATETIME() when
seeding rows or building timestamps in tests.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

ICT = timezone(timedelta(hours=7))

# SQL expression for "now" in ICT, matching what the stores write.
SQL_NOW_ICT = "DATEADD(HOUR, 7, SYSUTCDATETIME())"


def now_ict() -> datetime:
    """Current Thailand time as an aware datetime (+07:00)."""
    return datetime.now(ICT)


def now_ict_naive() -> datetime:
    """Current Thailand wall-clock time without tzinfo, as the DB stores it."""
    return now_ict().replace(tzinfo=None)


def iso_ict(dt: datetime) -> str:
    """ISO string in +07:00. Naive datetimes are treated as already being ICT."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ICT)
    return dt.astimezone(ICT).isoformat()
