"""Audit and idempotency store for approval callbacks (Azure SQL, pyodbc).

Keeps one row per event_id so a callback is never processed twice, and records
the audit trail. claim() inserts a new event or rejects a duplicate, complete()
marks it done, and fail() records the error and bumps the retry count.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

try:
    import pyodbc  # สำหรับจับ IntegrityError (PK ชน) ตอน claim แข่งกัน
except ImportError:  # pragma: no cover
    pyodbc = None  # type: ignore

_SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_VALID_DECISIONS = {"APPROVE", "REJECT"}


def _t(v: Optional[str]) -> Optional[str]:
    return v.strip() if isinstance(v, str) else v


_ICT = timezone(timedelta(hours=7))


def _to_db_dt(iso_or_dt: Any) -> datetime:
    """Convert an ISO string or datetime to a naive Thai-time (ICT) datetime for the DB.

    DB เก็บเวลาไทย: ค่าที่ไม่มี tz ถือเป็น ICT, ค่าที่มี tz (เช่น +07:00 จาก
    callback) แปลงมาเป็น ICT ก่อนตัด tzinfo. เดิมแปลงเป็น UTC -> responded_at
    ใน approval_log จะเพี้ยน 7 ชม. จากคอลัมน์อื่น.
    """
    if isinstance(iso_or_dt, datetime):
        dt = iso_or_dt
    else:
        dt = datetime.fromisoformat(str(iso_or_dt).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_ICT)
    return dt.astimezone(_ICT).replace(tzinfo=None)


@dataclass(frozen=True)
class ApprovalDecision:
    """A validated approval event received from the callback endpoint."""

    event_id: str
    request_id: str
    cycle_id: str
    card_version: int
    decision: str
    responded_by: str
    responded_at: str
    source_key: str = ""
    routing_value: str = ""
    responder_object_id: str = ""
    responder_role: str = ""      # กดในฐานะอะไร OWNER หรือ ADMIN
    acted_on_behalf_of: str = ""  # ถ้า ADMIN กดแทน เก็บ UPN ของ owner

    def validate(self) -> None:
        for name, value in (("event_id", self.event_id), ("request_id", self.request_id),
                            ("cycle_id", self.cycle_id)):
            if not _SAFE_ID_PATTERN.fullmatch(value or ""):
                raise ValueError(f"{name} must be a safe identifier of 1-128 characters.")
        if self.decision not in _VALID_DECISIONS:
            raise ValueError("decision must be APPROVE or REJECT.")
        if not self.responded_by or len(self.responded_by) > 256:
            raise ValueError("responded_by is required and must be <= 256 characters.")
        if int(self.card_version) < 1:
            raise ValueError("card_version must be >= 1.")
        # responded_at ต้อง parse ได้และมี timezone
        dt = datetime.fromisoformat(self.responded_at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError("responded_at must include a timezone.")


class ApprovalAuditStore:
    """Azure SQL-backed idempotency + audit store."""

    def __init__(self, conn: Any, table_name: str = "approval.approval_log") -> None:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){1,2}", table_name):
            raise ValueError("table_name must be a safe two- or three-part identifier.")
        self._conn = conn
        self._q = ".".join(f"[{p}]" for p in table_name.split("."))

    def claim(self, event: ApprovalDecision) -> bool:
        """Claim an event, inserting it if new. Returns False for a duplicate.

        A new event is inserted as PROCESSING. A repeat that is still FAILED can
        retry (bumping retry_count). A repeat already PROCESSING or COMPLETED
        returns False. A reused event_id with different business data raises
        ValueError as a collision.
        """
        cur = self._conn.cursor()
        cur.execute(
            f"SELECT request_id, decision, responded_by, processing_status, retry_count "
            f"FROM {self._q} WHERE event_id = ?",
            _t(event.event_id),
        )
        row = cur.fetchone()

        if row is None:
            # TOCTOU: อีก callback (event_id เดียวกัน) อาจ INSERT แทรกหลังเรา SELECT เจอ None
            # PK บน event_id จะทำให้ตัวที่สองชน IntegrityError -> แปลว่า "มีคนเคลมไปแล้ว"
            # ไม่ใช่ error จริง: จับแล้วคืน False (= duplicate) เหมือน path ซ้ำปกติ
            # กันไม่ให้ callback โยน 500 ตอนกดซ้ำพอดีจังหวะ
            try:
                cur.execute(
                    f"INSERT INTO {self._q} "
                    "(event_id, request_id, cycle_id, card_version, decision, responded_by, "
                    " responded_at, received_at, source_key, "
                    " routing_value, responder_role, acted_on_behalf_of, "
                    " processing_status, retry_count) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, DATEADD(HOUR, 7, SYSUTCDATETIME()), ?, ?, ?, ?, 'PROCESSING', 0)",
                    _t(event.event_id), _t(event.request_id), _t(event.cycle_id),
                    int(event.card_version), event.decision, event.responded_by,
                    _to_db_dt(event.responded_at),
                    _t(event.source_key) or "",
                    _t(event.routing_value) or "",
                    event.responder_role or None, event.acted_on_behalf_of or None,
                )
                self._conn.commit()
                return True
            except Exception as exc:  # noqa: BLE001
                if pyodbc is not None and isinstance(exc, pyodbc.IntegrityError):
                    # event_id ชน PK -> อีก request เคลมไปก่อนแล้ว ถือเป็น duplicate
                    self._conn.rollback()
                    return False
                raise

        db_request, db_decision, db_responder, status, retry = row
        # event_id เดิมแต่ข้อมูลต่างกัน ถือว่าชนกัน ไม่ใช่การ retry
        if (db_request != event.request_id or db_decision != event.decision
                or db_responder != event.responded_by):
            raise ValueError("Event ID collision detected (business data differs).")

        if status in ("PROCESSING", "COMPLETED"):
            return False

        # retry ได้ ตั้งเป็น PROCESSING แล้วเพิ่ม retry_count
        cur.execute(
            f"UPDATE {self._q} SET processing_status = 'PROCESSING', "
            "retry_count = ISNULL(retry_count,0) + 1, error_type = NULL "
            "WHERE event_id = ?",
            _t(event.event_id),
        )
        self._conn.commit()
        return True

    def complete(self, event: ApprovalDecision) -> None:
        cur = self._conn.cursor()
        cur.execute(
            f"UPDATE {self._q} SET processing_status = 'COMPLETED', "
            "processed_at = DATEADD(HOUR, 7, SYSUTCDATETIME()), error_type = NULL "
            "WHERE event_id = ?",
            _t(event.event_id),
        )
        self._conn.commit()

    def fail(self, event: ApprovalDecision, error_type: str) -> None:
        """Mark FAILED and keep only the exception class name (no free-text message)."""
        safe_type = re.sub(r"[^A-Za-z0-9_.]", "", error_type)[:200]
        cur = self._conn.cursor()
        cur.execute(
            f"UPDATE {self._q} SET processing_status = 'FAILED', "
            "processed_at = DATEADD(HOUR, 7, SYSUTCDATETIME()), error_type = ? "
            "WHERE event_id = ?",
            safe_type, _t(event.event_id),
        )
        self._conn.commit()
