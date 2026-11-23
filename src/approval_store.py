"""Approval status store backed by Azure SQL (pyodbc + T-SQL).

Holds the state machine and validation for every approval card. All queries
are parameterized, and transitions that can race use a conditional UPDATE and
check the affected row count so each one stays atomic.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

# --- ค่าที่อนุญาต / รูปแบบ ---------------------------------------------------

_SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SOURCE_SYSTEMS = {"NON_SAP", "SAP"}

STATUS_PENDING = "PENDING"
STATUS_APPROVED = "APPROVED"
STATUS_REJECTED = "REJECTED"
STATUS_EXPIRED = "EXPIRED"

# สถานะที่จบไม่สำเร็จ ส่งใหม่ได้
_RESUBMITTABLE = {
    STATUS_REJECTED,
    STATUS_EXPIRED,
}


class RaceLostError(Exception):
    """A guarded resend/resubmit UPDATE matched 0 rows because the card moved on.

    Raised instead of silently overwriting a row whose status/card_version
    changed between the caller's atomic mark and the write (e.g. an approval
    landed in the gap). The caller should treat the card as already decided and
    NOT retry blindly.
    """


class CardExistsError(Exception):
    """A first send (no expected_card_version) found a card already there for the cycle.

    Overwriting it would reset a decided card (even APPROVED and LOADED) back to PENDING,
    wipe responded_by / load_status and move card_version backwards. The message says
    which command to use instead.
    """

    def __init__(self, cycle_id: str, request_id: str, status: str, card_version: int) -> None:
        self.cycle_id, self.request_id = cycle_id, request_id
        self.status, self.card_version = status, card_version
        super().__init__(
            f"มีการ์ดของ {request_id} รอบ {cycle_id} อยู่แล้ว (status={status}, card_version={card_version}) "
            f"ไม่เขียนทับ: {existing_card_hint(status)}")


def existing_card_hint(status: str) -> str:
    """What to do instead of a second first-send, per status of the existing card."""
    if status == STATUS_PENDING:
        return ("การ์ดยังรอตอบ ให้รอ expire_and_resend ส่งใบใหม่เมื่อหมดอายุ "
                "หรือ run/_manual_resend.py ถ้าผู้รับไม่ได้รับการ์ด")
    if status in _RESUBMITTABLE:
        return "ใช้ src/resubmit_card.py เพื่อส่งการ์ดใหม่ (card_version+1)"
    return "การ์ดถูกอนุมัติแล้ว จบสำหรับรอบนี้ ห้ามส่งทับ"

# คอลัมน์ทั้งหมดของตาราง status เรียงตามลำดับที่อ่านมาเป็น dict
_STATUS_COLUMNS = (
    "cycle_id", "request_id", "source_system", "status", "card_version",
    "event_id", "notified_at", "expires_at", "responded_at",
    "responded_by", "record_count", "target_table",
    "source_key", "routing_value", "source_table",
    "resend_count", "escalated_at", "responder_role", "updated_at",
    # คอลัมน์สำหรับสถานะการโหลดเข้า target
    "loaded_at", "load_status",
    # รอใครกดอยู่ (snapshot ตอนส่งการ์ด; NULL เมื่อไม่ใช่ PENDING)
    "waiting",
    # ผู้รับที่ Power Automate รับการ์ดใบล่าสุดจริง: OWNER,ADMIN / OWNER / ADMIN (NULL = ไม่ได้ส่ง)
    "sent_to",
    # เหตุการณ์ล่าสุดของการ์ด: SENT / RESEND / EXPIRED / RESPONDED
    "action",
)

# ค่าที่ sent_to รับได้ (บทบาทของผู้รับที่ Power Automate รับการ์ดจริง)
_SENT_TO_VALUES = {"OWNER,ADMIN", "OWNER", "ADMIN"}

# ค่าของคอลัมน์ action (escalate นับเป็น RESEND; ดู escalated_at ประกอบถ้าต้องแยก)
ACTION_SENT = "SENT"            # ส่งครั้งแรก
ACTION_RESEND = "RESEND"        # ส่งซ้ำ: resend หลังหมดอายุ, manual resend, resubmit, escalate
ACTION_EXPIRED = "EXPIRED"      # หมดอายุ
ACTION_RESPONDED = "RESPONDED"  # มีคนกด approve/reject


# --- helpers ------------------------------------------------------------------

# ระบบเก็บเวลา "เวลาไทย (ICT = UTC+7)" ลง DB (ไม่ใช่ UTC) — ดู docs/system_overview.md หัวข้อ 10
# ทั้ง Python now และ SQL DATEADD(HOUR, 7, SYSUTCDATETIME())+7 ต้องเป็น ICT ให้สม่ำเสมอ ไม่งั้นเทียบเพี้ยน
_ICT = timezone(timedelta(hours=7))


def _nowict() -> datetime:
    """Current Thailand local time (ICT) as a naive datetime, ready to store."""
    return datetime.now(_ICT).replace(tzinfo=None)


def _parse_dt(value: Any) -> datetime:
    """Turn a datetime or ISO string into a timezone-aware ICT datetime.

    ค่าที่ไม่มี tzinfo ถือว่าเป็นเวลาไทย (ตรงกับที่เก็บใน DB). ค่าที่มี tz
    (เช่น ISO +00:00) จะถูกแปลงมาเป็น ICT ก่อนเทียบ.
    """
    if isinstance(value, datetime):
        return value.astimezone(_ICT) if value.tzinfo is not None else value.replace(tzinfo=_ICT)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.astimezone(_ICT) if parsed.tzinfo is not None else parsed.replace(tzinfo=_ICT)


def _to_db_dt(iso_or_dt: Any) -> Optional[datetime]:
    """Convert a caller's timestamp into a naive ICT datetime for the DB."""
    if iso_or_dt is None or iso_or_dt == "":
        return None
    return _parse_dt(iso_or_dt).astimezone(_ICT).replace(tzinfo=None)


_CYCLE_CUTOFF_RE = re.compile(r"^(\d{4})-(\d{2})$")


def cycle_cutoff(cycle_id: str) -> Optional[datetime]:
    """First day of the month after the card's cycle, 00:00 Thai time (aware, ICT).

    cycle '2026-11' -> 2026-12-01T00:00:00+07. A card must be decided before this
    instant to be loaded by the monthly scan; from this instant a PENDING card has
    missed its window. Returns None when cycle_id is not YYYY-MM (callers then
    apply no cut-off rather than cutting wrongly).
    """
    m = _CYCLE_CUTOFF_RE.match((cycle_id or "").strip())
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    if not 1 <= month <= 12:
        return None
    if month == 12:
        year, month = year + 1, 1
    else:
        month += 1
    return datetime(year, month, 1, 0, 0, 0, tzinfo=_ICT)


def clamp_expiry_to_cycle(now: datetime, expires_at: datetime, cycle_id: str) -> datetime:
    """Limit a card's expires_at to the cycle cut-off, only when sending before the cut-off.

    Sending at/after the cut-off (a manual resubmit once the month has rolled over) is
    left alone, otherwise the card would expire the moment it is sent.
    """
    cutoff = cycle_cutoff(cycle_id)
    if cutoff is not None and now < cutoff:
        return min(expires_at, cutoff)
    return expires_at


def _t(value: Optional[str]) -> Optional[str]:
    """Trim a key before storing or looking it up."""
    return value.strip() if isinstance(value, str) else value


def _validate_table_name(name: str) -> None:
    """Allow only a safe two- or three-part table identifier."""
    if not re.fullmatch(
        r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){1,2}", name
    ):
        raise ValueError("table_name must be a safe two- or three-part identifier.")


def _validate_send_inputs(
    cycle_id: str, request_id: str, source_system: str, event_id: str
) -> None:
    for col_name, value in (("cycle_id", cycle_id), ("request_id", request_id),
                            ("event_id", event_id)):
        if not _SAFE_ID_PATTERN.fullmatch(value):
            raise ValueError(f"{col_name} must be a safe identifier of 1-128 characters.")
    if source_system not in _SOURCE_SYSTEMS:
        raise ValueError("source_system must be NON_SAP or SAP.")


class ApprovalStatusStore:
    """Status table on Azure SQL shared by every approval flow.

    Expects a pyodbc connection with autocommit off; each logical operation
    commits itself so transitions stay atomic.
    """

    def __init__(self, conn: Any, table_name: str) -> None:
        _validate_table_name(table_name)
        self._conn = conn
        self._table = table_name  # เช่น approval.approval_status
        # แยก schema.table เป็น [schema].[table] กัน identifier เพี้ยน
        parts = table_name.split(".")
        self._qualified = ".".join(f"[{p}]" for p in parts)

    # -- read ------------------------------------------------------------------

    def get(self, cycle_id: str, request_id: str) -> Optional[Dict[str, Any]]:
        """Return the current row for (cycle_id, request_id), or None."""
        cur = self._conn.cursor()
        cur.execute(
            f"SELECT {', '.join(_STATUS_COLUMNS)} FROM {self._qualified} "
            "WHERE cycle_id = ? AND request_id = ?",
            _t(cycle_id), _t(request_id),
        )
        row = cur.fetchone()
        return dict(zip(_STATUS_COLUMNS, row)) if row else None

    def list_pending(self, source_key: Optional[str] = None) -> List[Dict[str, Any]]:
        """All rows still PENDING, used by expire and resend.

        Pass source_key to limit the result to one source; leave it None to
        cover every source, which is the normal daily behaviour.
        """
        cur = self._conn.cursor()
        if source_key is None:
            cur.execute(
                f"SELECT {', '.join(_STATUS_COLUMNS)} FROM {self._qualified} "
                "WHERE status = ?",
                STATUS_PENDING,
            )
        else:
            cur.execute(
                f"SELECT {', '.join(_STATUS_COLUMNS)} FROM {self._qualified} "
                "WHERE status = ? AND source_key = ?",
                STATUS_PENDING, _t(source_key),
            )
        return [dict(zip(_STATUS_COLUMNS, r)) for r in cur.fetchall()]

    def list_loadable(self, cutoff: Any) -> List[Dict[str, Any]]:
        """APPROVED rows responded to before the cutoff (strict less-than)."""
        cutoff = _to_db_dt(cutoff)
        cur = self._conn.cursor()
        cur.execute(
            f"SELECT {', '.join(_STATUS_COLUMNS)} FROM {self._qualified} "
            "WHERE status = ? AND responded_at IS NOT NULL "
            "AND responded_at < ?",
            STATUS_APPROVED, cutoff,
        )
        return [dict(zip(_STATUS_COLUMNS, r)) for r in cur.fetchall()]

    def _stamp_company_name(self, cycle_id: str, request_id: str) -> None:
        """Copy company_name from routing_rule onto the status row (no commit).

        Runs inside the caller's transaction so the name lands with the send.
        routing_rule is assumed to live in the same schema as the status table.
        """
        parts = self._qualified.split(".")
        rule = f"{parts[0]}.[routing_rule]" if len(parts) > 1 else "[routing_rule]"
        self._conn.cursor().execute(
            f"UPDATE s SET s.company_name = r.company_name "
            f"FROM {self._qualified} s JOIN {rule} r "
            f"ON r.source_key = s.source_key AND r.routing_value = s.routing_value "
            f"WHERE s.cycle_id = ? AND s.request_id = ?",
            cycle_id, request_id,
        )

    # -- ส่งการ์ด --------------------------------------------------------------

    def register_send(
        self, *, cycle_id: str, request_id: str, source_system: str, event_id: str,
        card_version: int, notified_at: Any, expires_at: Any,
        record_count: int, target_table: str, source_key: str = "",
        routing_value: str = "", source_table: str = "",
        keep_escalation: bool = False,
        waiting: Optional[str] = None,
        expected_card_version: Optional[int] = None,
        expected_status: Optional[str] = None,
        sent_to: Optional[str] = None,
    ) -> None:
        """Insert a new PENDING row, or bump card_version on resend.

        sent_to records which roles Power Automate really accepted the card for
        ('OWNER,ADMIN', 'OWNER', 'ADMIN'; None = not sent, e.g. dry-run).

        waiting snapshots who this card was sent to so reports show who a
        PENDING card is waiting on, independent of later routing_rule changes.
        Kept apart from responded_by, which only ever means who actually clicked.

        keep_escalation=True keeps escalated_at on an existing row instead of
        clearing it. The escalation job marks the row escalated and then calls
        send_card, which routes here; without this flag that stamp would be wiped
        right after it is set. A plain resend (expire→resend) leaves it False so
        a fresh cycle starts clean.

        expected_card_version + expected_status guard the resend UPDATE so it
        only overwrites the row while it is still at that version AND status.
        Resend/escalate first mark the row atomically at version N:
          - expire->resend: mark_expired -> row is EXPIRED vN  (expected_status=EXPIRED)
          - escalate:       mark_escalated -> row stays PENDING vN (expected_status=PENDING)
        then call send_card -> here. Without BOTH guards, a decision landing in
        the gap (owner approves the old card) would be silently overwritten back
        to PENDING and responded_* wiped -- a lost approval. Crucially
        mark_decision keeps card_version=N (only flips status to APPROVED), so a
        card_version-only guard would NOT catch an in-place approve; the
        status guard is what closes that hole. When the guard matches 0 rows we
        raise RaceLostError so the caller learns the card moved on. Pass None
        only for a first send: when a row already exists and expected_card_version
        is None, CardExistsError is raised and nothing is written.
        """
        _validate_send_inputs(cycle_id, request_id, source_system, event_id)
        cycle_id, request_id = _t(cycle_id), _t(request_id)
        waiting_value = _t(waiting) or None
        if sent_to is not None and sent_to not in _SENT_TO_VALUES:
            raise ValueError(f"sent_to must be one of {sorted(_SENT_TO_VALUES)} or None")
        cur = self._conn.cursor()
        existing = self.get(cycle_id, request_id)
        if existing is not None and expected_card_version is None:
            # ไม่บอกว่าการ์ดเดิมควรอยู่สถานะไหน = ผู้เรียกคิดว่าเป็นการส่งครั้งแรก แต่มีการ์ดอยู่แล้ว
            # ห้ามเขียนทับ (เคยทำให้การ์ดที่ APPROVED/LOADED กลับเป็น PENDING และ card_version ถอยหลัง)
            raise CardExistsError(cycle_id, request_id, existing["status"], int(existing["card_version"]))
        params = (
            STATUS_PENDING, int(card_version), event_id,
            _to_db_dt(notified_at), _to_db_dt(expires_at),
            int(record_count), target_table, _t(source_key) or "",
            _t(routing_value) or "", source_table or "",
        )
        if existing is None:
            cur.execute(
                f"INSERT INTO {self._qualified} "
                "(cycle_id, request_id, source_system, status, card_version, event_id, "
                " notified_at, expires_at, record_count, target_table, source_key, "
                " routing_value, source_table, resend_count, updated_at, "
                " waiting, action, sent_to) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, DATEADD(HOUR, 7, SYSUTCDATETIME()), ?, "
                f"'{ACTION_SENT}', ?)",
                cycle_id, request_id, source_system, *params,
                waiting_value, sent_to,
            )
        else:
            # escalate: mark_escalated เพิ่งประทับ escalated_at มาก่อน send_card
            # จึงต้องคงไว้ ไม่งั้น audit หาย + job escalate ซ้ำได้. resend ปกติล้างทิ้ง.
            escalation_clause = "" if keep_escalation else "escalated_at = NULL, "
            # guard: เขียนทับเฉพาะถ้า row ยังอยู่ "version + status" ที่ caller mark มา.
            # ต้องเช็ก status ด้วย เพราะ mark_decision (approve/reject) ไม่ bump
            # card_version — ถ้า guard แค่ version, owner approve ที่ vN เดิมจะหลุด
            # guard แล้วถูกเขียนทับกลับเป็น PENDING (approval หาย). เช็ก status จับได้.
            guard_sql = ""
            guard_params: tuple = ()
            if expected_card_version is not None:
                guard_sql = " AND card_version = ?"
                guard_params = (int(expected_card_version),)
                if expected_status is not None:
                    guard_sql += " AND status = ?"
                    guard_params = guard_params + (expected_status,)
            cur.execute(
                f"UPDATE {self._qualified} SET "
                "status = ?, card_version = ?, event_id = ?, notified_at = ?, "
                "expires_at = ?, record_count = ?, target_table = ?, source_key = ?, "
                "routing_value = ?, source_table = ?, "
                "resend_count = ISNULL(resend_count, 0) + 1, "
                "responded_at = NULL, responded_by = NULL, responder_role = NULL, "
                "load_status = NULL, loaded_at = NULL, "
                f"waiting = ?, action = '{ACTION_RESEND}', sent_to = ?, "
                f"{escalation_clause}updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) "
                f"WHERE cycle_id = ? AND request_id = ?{guard_sql}",
                *params, waiting_value, sent_to, cycle_id, request_id, *guard_params,
            )
            if expected_card_version is not None and cur.rowcount == 0:
                # row เปลี่ยนไปแล้วระหว่าง mark -> send_card (เช่น ถูก approve)
                # ไม่เขียนทับ ไม่ commit — โยนให้ caller รู้ว่าแพ้ race
                self._conn.rollback()
                raise RaceLostError(
                    f"resend lost race: {cycle_id}/{request_id} no longer at "
                    f"card_version={expected_card_version}")
        self._stamp_company_name(cycle_id, request_id)
        self._conn.commit()

    # -- รับผลตัดสิน -----------------------------------------------------------

    def mark_decision(
        self, *, cycle_id: str, request_id: str, card_version: int, decision: str,
        responded_by: str, responded_at: Any,
        responder_role: Optional[str] = None,
    ) -> str:
        """Stamp APPROVE/REJECT on the latest card only while it is PENDING and unexpired.

        responder_role records who acted (OWNER or ADMIN). Returns one of
        APPLIED, STALE_CARD, NOT_PENDING, or EXPIRED. The conditional UPDATE and
        row-count check keep this safe against a racing callback or expire job.
        """
        decision = decision.upper()
        if decision not in {"APPROVE", "REJECT"}:
            raise ValueError("decision must be APPROVE or REJECT.")
        cycle_id, request_id = _t(cycle_id), _t(request_id)

        current = self.get(cycle_id, request_id)
        if current is None:
            return "STALE_CARD"
        if int(card_version) != int(current["card_version"]):
            return "STALE_CARD"
        if current["status"] != STATUS_PENDING:
            return "NOT_PENDING"
        responded_dt = _to_db_dt(responded_at)
        if current.get("expires_at") is not None and _parse_dt(responded_at) >= _parse_dt(current["expires_at"]):
            return "EXPIRED"

        new_status = STATUS_APPROVED if decision == "APPROVE" else STATUS_REJECTED
        cur = self._conn.cursor()
        # เขียนได้เฉพาะถ้ายัง PENDING + card_version ตรง + "ยังไม่หมดอายุ ณ เวลาที่กด"
        # การเช็ก expiry ซ้ำใน SQL (ไม่ใช่แค่ Python ด้านบน) ปิดช่อง TOCTOU: การ์ดที่
        # เลย expires_at แล้วแต่ expire job ยังไม่ sweep จะไม่ถูกประทับ decision
        # (เทียบ expires_at กับ responded_at ที่ผู้ใช้กด — NULL = ไม่มีกำหนด ถือว่าผ่าน)
        cur.execute(
            f"UPDATE {self._qualified} SET "
            "status = ?, responded_by = ?, responded_at = ?, "
            f"responder_role = ?, waiting = NULL, action = '{ACTION_RESPONDED}', "
            "updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) "
            "WHERE cycle_id = ? AND request_id = ? AND status = ? AND card_version = ? "
            "AND (expires_at IS NULL OR expires_at > ?)",
            new_status, responded_by, responded_dt, responder_role,
            cycle_id, request_id, STATUS_PENDING, int(card_version), responded_dt,
        )
        affected = cur.rowcount
        self._conn.commit()
        if affected == 0:
            # มีอะไรเปลี่ยนไปก่อน อ่านใหม่เพื่อบอกเหตุผลให้ตรง
            latest = self.get(cycle_id, request_id)
            if latest is None or int(card_version) != int(latest["card_version"]):
                return "STALE_CARD"
            if latest["status"] != STATUS_PENDING:
                return "NOT_PENDING"
            # ยัง PENDING + version ตรง แต่ UPDATE ไม่โดน -> ตกเงื่อนไข expiry (หมดอายุแล้ว)
            return "EXPIRED"
        return "APPLIED"

    # -- หมดอายุรายวัน + ส่งใหม่ ------------------------------------------------

    def mark_expired(self, *, cycle_id: str, request_id: str, card_version: int) -> bool:
        """Move the given PENDING card to EXPIRED, atomically.

        Returns True if it actually changed (still PENDING with matching
        card_version), False if something else already changed it.
        """
        cur = self._conn.cursor()
        cur.execute(
            f"UPDATE {self._qualified} SET "
            f"status = ?, waiting = NULL, action = '{ACTION_EXPIRED}', "
            "updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) "
            "WHERE cycle_id = ? AND request_id = ? AND status = ? AND card_version = ?",
            STATUS_EXPIRED, _t(cycle_id), _t(request_id), STATUS_PENDING, int(card_version),
        )
        affected = cur.rowcount
        self._conn.commit()
        return affected > 0

    # -- Escalation ส่งต่อให้ admin เมื่อ owner ยังไม่กด -------------------------

    def list_pending_unescalated(self, source_key: Optional[str] = None) -> List[Dict[str, Any]]:
        """PENDING rows that have not been escalated yet, for the escalation job."""
        cur = self._conn.cursor()
        if source_key is None:
            cur.execute(
                f"SELECT {', '.join(_STATUS_COLUMNS)} FROM {self._qualified} "
                "WHERE status = ? AND escalated_at IS NULL",
                STATUS_PENDING,
            )
        else:
            cur.execute(
                f"SELECT {', '.join(_STATUS_COLUMNS)} FROM {self._qualified} "
                "WHERE status = ? AND escalated_at IS NULL AND source_key = ?",
                STATUS_PENDING, _t(source_key),
            )
        return [dict(zip(_STATUS_COLUMNS, r)) for r in cur.fetchall()]

    def mark_escalated(self, *, cycle_id: str, request_id: str, card_version: int) -> bool:
        """Mark this card as escalated to admin, atomically, without escalating twice.

        Requires it to still be PENDING, card_version to match, and not already
        escalated. Returns True if marked, False if the job should skip it.
        """
        cur = self._conn.cursor()
        cur.execute(
            f"UPDATE {self._qualified} SET "
            "escalated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()), updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) "
            "WHERE cycle_id = ? AND request_id = ? AND status = ? AND card_version = ? "
            "AND escalated_at IS NULL",
            _t(cycle_id), _t(request_id), STATUS_PENDING, int(card_version),
        )
        affected = cur.rowcount
        self._conn.commit()
        return affected > 0

    # -- บันทึกการโหลดเข้า target ------------------------------------------------

    def record_load(self, *, cycle_id: str, request_id: str) -> None:
        """Record that this approval has been loaded into the target.

        Sets load_status='LOADED' and loaded_at.
        """
        cur = self._conn.cursor()
        cur.execute(
            f"UPDATE {self._qualified} SET load_status = 'LOADED', "
            "loaded_at = DATEADD(HOUR, 7, SYSUTCDATETIME()), "
            "updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) WHERE cycle_id = ? AND request_id = ?",
            _t(cycle_id), _t(request_id),
        )
        self._conn.commit()

    # -- ส่งใหม่ ----------------------------------------------------------------

    def can_resubmit(self, cycle_id: str, request_id: str) -> Dict[str, Any]:
        """Check whether a resubmit is allowed without changing anything."""
        current = self.get(_t(cycle_id), _t(request_id))
        if current is None:
            return {"ok": False, "reason": "NOT_FOUND",
                    "current_status": None, "current_card_version": None}
        status = current["status"]
        cv = int(current["card_version"])
        if status in _RESUBMITTABLE:
            return {"ok": True, "reason": status,
                    "current_status": status, "current_card_version": cv}
        return {"ok": False, "reason": "NOT_RESUBMITTABLE",
                "current_status": status, "current_card_version": cv}

    def resubmit(
        self, *, cycle_id: str, request_id: str, source_system: str, event_id: str,
        notified_at: Any, expires_at: Any, record_count: int,
        target_table: str, new_cycle_id: Optional[str] = None,
        source_key: str = "", routing_value: str = "",
        source_table: str = "",
        waiting: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Send a fresh card after an unsuccessful outcome (reject, expired, ...).

        With new_cycle_id=None, the existing row is rewritten as PENDING with
        card_version+1. With a new cycle id, the old row is marked resubmitted
        and a new v1 row is registered.
        """
        cycle_id, request_id = _t(cycle_id), _t(request_id)
        check = self.can_resubmit(cycle_id, request_id)
        if not check["ok"]:
            return {"status": check["reason"], "resubmitted": False,
                    "current_status": check["current_status"]}

        # ---- โหมด cycle ใหม่ ----
        if new_cycle_id and _t(new_cycle_id) != cycle_id:
            new_cycle_id = _t(new_cycle_id)
            if not _SAFE_ID_PATTERN.fullmatch(new_cycle_id):
                raise ValueError("new_cycle_id must be a safe identifier of 1-128 characters.")
            cur = self._conn.cursor()
            cur.execute(
                f"UPDATE {self._qualified} SET updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) "
                "WHERE cycle_id = ? AND request_id = ?",
                cycle_id, request_id,
            )
            self._conn.commit()
            self.register_send(
                cycle_id=new_cycle_id, request_id=request_id,
                source_system=source_system, event_id=event_id, card_version=1,
                notified_at=notified_at, expires_at=expires_at,
                record_count=record_count, target_table=target_table,
                source_key=source_key, routing_value=routing_value,
                source_table=source_table,
                waiting=waiting,
            )
            return {"status": "RESUBMITTED_NEW_CYCLE", "resubmitted": True,
                    "cycle_id": new_cycle_id, "card_version": 1,
                    "from_status": check["current_status"]}

        # ---- โหมด cycle เดิม: PENDING card_version+1 ----
        # guard: can_resubmit อ่านสถานะ/version มาแล้ว เขียนทับเฉพาะถ้า row ยังอยู่
        # status เดิม (REJECTED/EXPIRED) + version เดิม. ถ้ามี resubmit/decision อื่น
        # เข้ามาแทรกในช่วงนี้ rowcount=0 -> ไม่เขียนทับ คืน RACE_LOST ให้ caller.
        expected_status = check["current_status"]
        expected_version = int(check["current_card_version"])
        next_version = expected_version + 1
        cur = self._conn.cursor()
        cur.execute(
            f"UPDATE {self._qualified} SET "
            "status = ?, card_version = ?, event_id = ?, notified_at = ?, "
            "expires_at = ?, record_count = ?, target_table = ?, source_key = ?, "
            "routing_value = ?, source_table = ?, "
            "resend_count = ISNULL(resend_count, 0) + 1, "
            "responded_at = NULL, responded_by = NULL, responder_role = NULL, "
            "load_status = NULL, loaded_at = NULL, "
            f"waiting = ?, action = '{ACTION_RESEND}', "
            "escalated_at = NULL, updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) "
            "WHERE cycle_id = ? AND request_id = ? AND status = ? AND card_version = ?",
            STATUS_PENDING, next_version, event_id, _to_db_dt(notified_at),
            _to_db_dt(expires_at), int(record_count), target_table,
            _t(source_key) or "", _t(routing_value) or "",
            source_table or "", _t(waiting) or None,
            cycle_id, request_id, expected_status, expected_version,
        )
        affected = cur.rowcount
        if affected == 0:
            self._conn.rollback()
            latest = self.get(cycle_id, request_id)
            return {"status": "RACE_LOST", "resubmitted": False,
                    "current_status": latest["status"] if latest else None,
                    "current_card_version": (int(latest["card_version"])
                                             if latest else None)}
        self._stamp_company_name(cycle_id, request_id)
        self._conn.commit()
        return {"status": "RESUBMITTED_SAME_CYCLE", "resubmitted": True,
                "cycle_id": cycle_id, "card_version": next_version,
                "from_status": check["current_status"]}

    # -- manual resend (ส่งการ์ด PENDING ซ้ำด้วยมือ) ----------------------------

    def bump_for_manual_resend(
        self, *, cycle_id: str, request_id: str, card_version: int,
    ) -> Dict[str, Any]:
        """Bump a still-PENDING card to the next version for a manual resend.

        Unlike resubmit (which only works on REJECTED/EXPIRED), this targets a
        card that is still live (PENDING) -- e.g. the owner never got the card.
        It is a conditional UPDATE guarded on status=PENDING and a matching
        card_version, with a row-count check, so it never races a decision or
        an expire happening at the same instant: if the card was just approved,
        rejected, expired, or already bumped, the bump is refused and nothing
        changes. responded/load/escalation are cleared like a resend,
        and resend_count is incremented. The caller then sends a fresh card
        (new event_id) at the returned card_version.

        Returns a dict with ok/reason and, when ok, the next_card_version to use.
        """
        cycle_id, request_id = _t(cycle_id), _t(request_id)
        current = self.get(cycle_id, request_id)
        if current is None:
            return {"ok": False, "reason": "NOT_FOUND",
                    "current_status": None, "current_card_version": None}
        if current["status"] != STATUS_PENDING:
            # จบไปแล้ว (APPROVED/REJECTED/EXPIRED) -> ใช้ resubmit แทน ไม่ใช่ทางนี้
            return {"ok": False, "reason": "NOT_PENDING",
                    "current_status": current["status"],
                    "current_card_version": int(current["card_version"])}
        if int(card_version) != int(current["card_version"]):
            # มีใบใหม่กว่าถูก resend/escalate ไปแล้ว -> ใบที่ขอ resend เป็น stale
            return {"ok": False, "reason": "STALE_CARD",
                    "current_status": current["status"],
                    "current_card_version": int(current["card_version"])}

        next_version = int(current["card_version"]) + 1
        cur = self._conn.cursor()
        # bump ได้เฉพาะถ้ายัง PENDING และ card_version ตรง (atomic กัน race approve/expire)
        cur.execute(
            f"UPDATE {self._qualified} SET "
            "card_version = ?, resend_count = ISNULL(resend_count, 0) + 1, "
            "responded_at = NULL, responded_by = NULL, "
            "responder_role = NULL, load_status = NULL, "
            "loaded_at = NULL, escalated_at = NULL, "
            f"action = '{ACTION_RESEND}', updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME()) "
            "WHERE cycle_id = ? AND request_id = ? AND status = ? AND card_version = ?",
            next_version, cycle_id, request_id, STATUS_PENDING, int(card_version),
        )
        affected = cur.rowcount
        self._conn.commit()
        if affected == 0:
            # มีคนเปลี่ยนสถานะ/เวอร์ชันไปก่อนในเสี้ยววินาที -> อ่านใหม่บอกเหตุผลให้ตรง
            latest = self.get(cycle_id, request_id)
            if latest is None or int(card_version) != int(latest["card_version"]):
                return {"ok": False, "reason": "STALE_CARD",
                        "current_status": latest["status"] if latest else None,
                        "current_card_version": int(latest["card_version"]) if latest else None}
            return {"ok": False, "reason": "NOT_PENDING",
                    "current_status": latest["status"],
                    "current_card_version": int(latest["card_version"])}
        return {"ok": True, "reason": "BUMPED",
                "cycle_id": cycle_id, "request_id": request_id,
                "next_card_version": next_version}
