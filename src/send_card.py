"""Send approval card (Flow 1).

Resolve config, build the card, post to Power Automate, then mark PENDING.

CLI modes:
  --dry-run (or DRY_RUN=1)  plan only: nothing is written or sent (same meaning as in the other jobs)
  --no-send                 testing: clone the snapshot and register the PENDING card, but do not
                            call Power Automate (send_monthly then skips this company for the cycle)
The function send_card(dry_run=True) keeps the --no-send meaning; expire_and_resend, resubmit_card
and the tests use it that way.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

_SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(_SRC.parent / "scripts"))
sys.path.insert(0, str(_SRC))

from _db import connect  # noqa: E402
from approval_store import (  # noqa: E402
    align_expiry_to_job,
    ApprovalStatusStore, CardExistsError, RaceLostError, clamp_expiry_to_cycle, cycle_cutoff,
)
from config_store import ConfigStore  # noqa: E402
from card_builder import build_payload  # noqa: E402
from pa_client import PowerAutomateApprovalClient  # noqa: E402

_SCHEMA = os.environ.get("AZURE_SQL_SCHEMA", "approval")
_STATUS_TABLE = f"{_SCHEMA}.approval_status"


# ระบบเก็บเวลาไทย (ICT = UTC+7) ลง DB
_ICT = timezone(timedelta(hours=7))


def _iso(dt: datetime) -> str:
    """ISO string ในเขตเวลาไทย (ICT) — ค่าเวลาที่เก็บ/ส่งการ์ดเป็นเวลาไทยทั้งหมด."""
    return dt.astimezone(_ICT).isoformat()


# จัดเวลาหมดอายุให้ตรงรอบ job รายวัน (expire_and_resend) เพื่อให้ส่งใหม่ทุกวันจริง
# EXPIRE_JOB_TIME ต้องตรงกับเวลาของ task ApprovalExpireResendDaily, ปิดได้ด้วย EXPIRY_ALIGN=0
EXPIRE_JOB_TIME = os.environ.get("EXPIRE_JOB_TIME", "06:00").strip() or "06:00"
ALIGN_MIN_HOURS = 12


def _compute_expiry(now: datetime, expiry_hours: int, cycle_id: str) -> datetime:
    raw = now + timedelta(hours=expiry_hours)
    if expiry_hours >= ALIGN_MIN_HOURS and os.environ.get("EXPIRY_ALIGN", "1").strip() != "0":
        raw = align_expiry_to_job(now, raw, EXPIRE_JOB_TIME, ALIGN_MIN_HOURS)
    return clamp_expiry_to_cycle(now, raw, cycle_id)


SHORT_EXPIRY_WARN = timedelta(hours=2)


def _warn_short_expiry(now: datetime, expires_dt: datetime, cycle_id: str) -> None:
    """Warn the operator when the card gets less than ~2h because the cycle cut-off is close."""
    cutoff = cycle_cutoff(cycle_id)
    remaining = expires_dt - now
    if cutoff is not None and expires_dt == cutoff and remaining < SHORT_EXPIRY_WARN:
        minutes = max(int(remaining.total_seconds() // 60), 0)
        print(f"[WARN] การ์ดนี้จะอยู่ได้เพียง ~{minutes} นาที (หมดอายุ {_iso(expires_dt)} ตามเส้นตัดของรอบ "
              f"{cycle_id}) ถ้าไม่พอให้ผู้อนุมัติตอบ ให้รอส่งหลังเส้นตัดแทน (ไม่ถูกจำกัดอายุ) "
              f"แล้วรัน scan_unified --cycle {cycle_id} ซ้ำหลังอนุมัติ", file=sys.stderr)


def _should_export(export_view: Optional[bool], dry_run: bool) -> bool:
    """None = auto (เปิด ยกเว้น dry-run หรือ SP_EXPORT_ENABLED=0); True/False = บังคับ."""
    if export_view is not None:
        return export_view
    if dry_run:
        return False
    return os.environ.get("SP_EXPORT_ENABLED", "1").strip() != "0"


def _roles(recipients) -> Optional[str]:
    """'OWNER,ADMIN' / 'OWNER' / 'ADMIN' for the recipients that got the card; None when nobody did."""
    roles = {r["role"] for r in recipients}
    ordered = [x for x in ("OWNER", "ADMIN") if x in roles]
    return ",".join(ordered) or None


def build_request_id(source_key: str, routing_value: str) -> str:
    """รหัสคำขออนุมัติมาตรฐาน = source_key:routing_value (1 company = 1 request/รอบ).

    request_id เป็นส่วนหนึ่งของ business key (คู่กับ cycle_id) จึงต้องเป็นค่าที่
    "คำนวณจาก source + company" ไม่ใช่ค่าที่คนตั้งเอง — ไม่งั้น company เดียวกัน
    ตั้งชื่อต่างกันจะกลายเป็นหลายการ์ด/รอบ (ดู unique index กันซ้ำที่ชั้น DB ด้วย).
    """
    return f"{source_key}:{routing_value}"


def _purge_old_list_items(cycle_id: str, request_id: str, card_version: int) -> None:
    """Delete the ApprovalLog items of older versions of this card (best effort)."""
    try:
        from approval_list import ApprovalListClient, graph_available
        if not graph_available():
            return
        n = ApprovalListClient().purge(cycle_id=cycle_id, request_id=request_id,
                                       below_version=card_version)
        print(f"[list] ลบ item การ์ดใบเก่า {n} แถว (ก่อนส่ง v{card_version})")
    except Exception as exc:  # noqa: BLE001 — ห้ามบล็อกการส่งการ์ด
        print(f"[WARN] ลบ item ใบเก่าใน SharePoint ไม่สำเร็จ: {type(exc).__name__}", file=sys.stderr)
def send_card(
    *, source_key: str, routing_value: str, cycle_id: str,
    request_id: Optional[str] = None, record_count: int = 0,
    expiry_hours: int = 24, dry_run: bool = False, export_view: Optional[bool] = None,
    card_version: int = 1,
    expected_card_version: Optional[int] = None,
    expected_status: Optional[str] = None,
) -> dict:
    # request_id ต้องสื่อถึง (source, company) เสมอ. ถ้า caller ไม่ส่งมา (ส่งครั้งแรก)
    # ให้ประกอบเองจาก source_key:routing_value — ไม่เปิดให้ตั้งชื่ออิสระ.
    # internal flow (resend/resubmit) ส่ง request_id เดิมกลับมาเพื่อ UPDATE
    # แถวเดิม ซึ่งตัวมันก็อยู่ในรูปแบบนี้อยู่แล้ว.
    request_id = request_id or build_request_id(source_key, routing_value)
    conn = connect()
    try:
        cfg = ConfigStore(conn, _SCHEMA)
        ctx = cfg.resolve_card_context(source_key, routing_value)
        if ctx is None:
            raise SystemExit(
                f"ไม่พบ config สำหรับ source_key={source_key}, routing_value={routing_value} "
                f"(seed source_registry + routing_rule ก่อน)"
            )

        # ส่งครั้งแรก (ไม่มี expected_*) ต้องยังไม่มีการ์ดของรอบนี้ ตรวจตรงนี้ก่อน clone/export/ยิง PA
        # ไม่งั้นการ์ดจริงจะถึงผู้รับก่อนที่ register_send จะปฏิเสธ
        if expected_card_version is None:
            existing = ApprovalStatusStore(conn, _STATUS_TABLE).get(cycle_id, request_id)
            if existing is not None:
                raise SystemExit(str(CardExistsError(
                    cycle_id, request_id, existing["status"], int(existing["card_version"]))))

        event_id = str(uuid.uuid4())
        now = datetime.now(_ICT)
        # การ์ดต้องถูกตัดสินก่อนเส้นตัดรายเดือน (00:00 วันที่ 1 เดือนถัดจาก cycle) เพราะ scan รันวันที่ 1
        # ส่งหลังเส้นตัด (resubmit มือ) ไม่ clamp ไม่งั้นการ์ดหมดอายุทันที
        expires_dt = _compute_expiry(now, expiry_hours, cycle_id)
        expires_at = _iso(expires_dt)
        _warn_short_expiry(now, expires_dt, cycle_id)

        # เก็บภาพข้อมูลไว้ก่อนส่ง เพื่อให้ยอดบนการ์ดกับตอน merge เป็นชุดเดียวกัน
        from snapshot_source import clone_on_send, summary_by_status
        snap = clone_on_send(
            source_key=ctx["source_key"], company=ctx["routing_value"],
            cycle=cycle_id, request_id=request_id, card_version=card_version,
        )
        print(f"[snapshot] {snap['status']} — {snap['row_count']} แถว "
              f"(cv={card_version}, header_id={snap['snapshot_header_id']})")

        # ยอดและ breakdown เอาจาก snapshot ตัวเดียวกัน
        metrics = summary_by_status(ctx["source_key"], ctx["routing_value"],
                                    cycle_id, card_version)
        effective_record_count = int(snap["row_count"])

        # export ไฟล์จาก snapshot ขึ้น SharePoint แล้วเอา URL ใส่ปุ่ม View
        # export ล้ม = ยังส่งการ์ดต่อ แต่ไม่มีปุ่ม View (ไม่ใส่ลิงก์หลอก)
        view_url = None
        if _should_export(export_view, dry_run):
            try:
                from sharepoint_export import export_cycle
                exp = export_cycle(source_key=ctx["source_key"],
                                   routing_value=ctx["routing_value"], cycle_id=cycle_id)
                view_url = exp["view_url"]
                print(f"export ขึ้น SharePoint แล้ว: {exp['file_name']} ({exp['row_count']} แถว)")
            except Exception as exc:  # noqa: BLE001 — export ห้ามบล็อกการส่งการ์ด
                print(f"[WARN] export SharePoint ไม่สำเร็จ ส่งการ์ดโดยไม่มีปุ่ม View: "
                      f"{type(exc).__name__}: {exc}", file=sys.stderr)

        # ส่งหา owner + admin พร้อมกันตั้งแต่แรก (ใครกดก่อนชนะ). admin ไม่มีก็ส่ง owner คนเดียว.
        owner_upn_v = ctx["approver_upn"]
        owner_oid = ctx["approver_object_id"] or ""
        admin_upn_v = (ctx.get("admin_upn") or "").strip()
        admin_oid = (ctx.get("admin_object_id") or "")

        # owner เสมอ + admin ด้วยถ้ามี (ส่งพร้อมกัน)
        recipients = [{"upn": owner_upn_v, "object_id": owner_oid, "role": "OWNER"}]
        if admin_upn_v:
            recipients.append({"upn": admin_upn_v, "object_id": admin_oid, "role": "ADMIN"})

        # recipient_upn = คนแรก (ไว้รายงาน/ log)
        recipient_upn = recipients[0]["upn"]

        # ส่งแยกรายผู้รับ: 1 payload = 1 ผู้รับ = 1 flow run. แต่ละคนได้ event_id ของตัวเอง
        # เพื่อให้ callback แยกได้ว่าใครกด (responder_email = ผู้รับของอีเมลฉบับนั้น)
        # และคนที่กดทีหลังไม่ชน event_id เดิม -> callback ตอบ REJECTED_STAMP/NOT_PENDING
        # แล้ว flow ส่ง [Not Recorded] ให้คนนั้น (ใครกดก่อนชนะ)
        sends = []
        for r in recipients:
            r_event_id = event_id if not sends else str(uuid.uuid4())
            sends.append((r, r_event_id, build_payload(
                event_id=r_event_id, request_id=request_id, cycle_id=cycle_id,
                source_system=ctx["source_system"], card_version=card_version,
                expires_at=expires_at, record_count=effective_record_count,
                routing_value=ctx["routing_value"],
                target_table=ctx["target_table"], source_key=ctx["source_key"],
                title=(f"{source_key} approval - {routing_value}"
                       + (f" {ctx['company_short_name'] or ctx['company_name']}"
                          if (ctx.get("company_short_name") or ctx.get("company_name")) else "")),
                company_name=ctx.get("company_name") or "",
                company_short_name=ctx.get("company_short_name") or "",
                approver_upn=r["upn"],
                approver_object_id=r["object_id"],
                view_query_url=view_url,
                context={"environment": "poc", "target_table": ctx["target_table"]},
                summary_metrics=metrics or None,
                recipients=[r],
            )))

        # ส่งใหม่ (resend/resubmit): ลบ item ของการ์ดใบเก่าใน SharePoint list ก่อนส่งใบใหม่
        # (ล้มก็ส่งต่อได้ item เก่าถูกปฏิเสธเป็น STALE_CARD อยู่แล้ว)
        if not dry_run and card_version > 1:
            _purge_old_list_items(cycle_id, request_id, card_version)
        # ยิง PA (ข้ามถ้า dry-run)
        http_status = None
        sent_to = []
        delivered = []   # (recipient, event_id) ที่ Power Automate รับจริง
        if dry_run:
            print("[DRY-RUN] ข้ามการยิง Power Automate — ปั้นการ์ด + register_send เท่านั้น")
        else:
            flow_url = os.environ.get("POWER_AUTOMATE_FLOW_URL", "").strip()
            if not flow_url:
                raise SystemExit("ยังไม่ตั้ง POWER_AUTOMATE_FLOW_URL ใน .env (หรือใช้ --dry-run)")
            client = PowerAutomateApprovalClient(flow_url=flow_url)
            errors = []
            for r, r_event_id, r_payload in sends:
                try:
                    http_status = client.send(r_payload)
                    sent_to.append(r["upn"])
                    delivered.append((r, r_event_id))
                    print(f"ส่งการ์ดไป Power Automate แล้ว: {r['role']} (HTTP {http_status})")
                except Exception as exc:  # noqa: BLE001 — ผู้รับอีกคนยังต้องได้รับ
                    errors.append(exc)
                    print(f"[WARN] ส่งการ์ดถึง {r['role']} ไม่สำเร็จ: {type(exc).__name__}: {exc}",
                          file=sys.stderr)
            if not sent_to:
                # ไม่มีใครได้รับเลย = ไม่บันทึก PENDING
                raise errors[0]
            if len(delivered) < len(sends):
                missed = [r["role"] for r, _, _ in sends if r not in [d for d, _ in delivered]]
                print(f"[WARN] การ์ดถึงเฉพาะ {', '.join(d['role'] for d, _ in delivered)} "
                      f"ไม่ถึง {', '.join(missed)} — บันทึก sent_to ตามที่ถึงจริง", file=sys.stderr)

        # ส่งสำเร็จแล้วค่อยบันทึกสถานะ PENDING
        store = ApprovalStatusStore(conn, _STATUS_TABLE)
        try:
            store.register_send(
                cycle_id=cycle_id, request_id=request_id,
                source_system=ctx["source_system"],
                # event ของผู้รับคนแรกที่ได้การ์ดจริง (dry-run = คนแรกในรายชื่อ)
                event_id=delivered[0][1] if delivered else event_id,
                card_version=card_version, notified_at=_iso(now),
                expires_at=expires_at, record_count=effective_record_count,
                target_table=ctx["target_table"], source_key=ctx["source_key"],
                routing_value=ctx["routing_value"],
                source_table=ctx.get("source_table") or "",
                # waiting = data owner เสมอ (owner และ admin กดได้ทั้งคู่ ใครกดก่อนชนะ)
                # แยกจาก responded_by ซึ่งเป็นผู้กดจริง
                waiting=ctx["approver_upn"],
                # guard resend: เขียนทับเฉพาะถ้า row ยังอยู่ version+status ที่ caller
                # mark มา (กัน decision แทรกช่วง mark->send_card ถูกลบ). ส่งครั้งแรก=None.
                expected_card_version=expected_card_version,
                expected_status=expected_status,
                sent_to=_roles(d for d, _ in delivered),
            )
        except RaceLostError:
            # การ์ดใบเดิมถูกตัดสิน (approve/reject) ไปแล้วในจังหวะ mark->send_card
            # จงใจไม่เขียนทับ. การ์ดใบใหม่อาจถูกส่งไป Teams แล้ว แต่ไม่เป็นไร:
            # ถ้ามีใครกด callback จะเจอ row ที่จบแล้ว -> REJECTED_STAMP (ปลอดภัย).
            # ไม่ใช่เหตุร้าย ไม่ต้อง log CRITICAL — โยนต่อให้ caller (expire)
            # จัดเป็น skipped_race.
            raise
        except Exception as exc:
            # เคสอันตราย: การ์ดถึงผู้อนุมัติแล้วแต่บันทึกสถานะไม่สำเร็จ
            # callback จะหา row ไม่เจอ ต้อง log ให้เด่นเพื่อตามแก้มือ
            if http_status is not None:
                print(
                    f"[CRITICAL] การ์ดส่งไป Power Automate แล้ว (HTTP {http_status}) "
                    f"แต่บันทึก PENDING ไม่สำเร็จ: cycle={cycle_id} request={request_id} "
                    f"event={event_id} cv={card_version} — {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
            raise
        return {
            "status": "SUBMITTED", "dry_run": dry_run, "http_status": http_status,
            "event_id": delivered[0][1] if delivered else event_id,
            "cycle_id": cycle_id, "request_id": request_id,
            "card_version": card_version, "approver_upn": ctx["approver_upn"],
            "recipient_upn": recipient_upn,
            "recipient_event_ids": {r["upn"]: e for r, e, _ in sends},
            "sent_to": sent_to,
            "expires_at": expires_at, "record_count": effective_record_count,
            "summary_metrics": metrics,
        }
    finally:
        conn.close()


def plan_send(*, source_key: str, routing_value: str, cycle_id: str,
              expiry_hours: int = 24, export_view: Optional[bool] = None) -> dict:
    """Show what a send would do, writing nothing (no snapshot, no card row, no Power Automate).

    The row count comes from the hr view as it is now; the real send clones it again at send time.
    The column check is the same one clone_on_send runs, so column drift in hr shows up here first.
    Problems are listed in "problems" instead of raising, so one run shows all of them.
    """
    import wide_layout as wl
    from snapshot_source import _q

    request_id = build_request_id(source_key, routing_value)
    plan: dict = {"status": "PLANNED", "cycle_id": cycle_id, "request_id": request_id,
                  "would_write": False, "problems": []}
    conn = connect()
    try:
        ctx = ConfigStore(conn, _SCHEMA).resolve_card_context(source_key, routing_value)
        if ctx is None:
            plan["problems"].append(
                f"ไม่พบ config ที่ active ของ {source_key}/{routing_value} (ตรวจ SharePoint List แล้ว sync)")
            plan["status"] = "WOULD_FAIL"
            return plan
        recipients = [{"role": "OWNER", "upn": ctx["approver_upn"]}]
        if (ctx.get("admin_upn") or "").strip():
            recipients.append({"role": "ADMIN", "upn": ctx["admin_upn"].strip()})
        now = datetime.now(_ICT)
        expires_dt = _compute_expiry(now, expiry_hours, cycle_id)
        plan.update({"source_system": ctx["source_system"], "target_table": ctx["target_table"],
                     "recipients": recipients,
                     "expires_in_hours": expiry_hours,
                     "expires_at": _iso(expires_dt),
                     "expires_in_hours_effective": round((expires_dt - now).total_seconds() / 3600, 2),
                     "clamped_to_cycle_cutoff": expires_dt == cycle_cutoff(cycle_id),
                     "card_version": 1})
        _warn_short_expiry(now, expires_dt, cycle_id)

        existing = ApprovalStatusStore(conn, _STATUS_TABLE).get(cycle_id, request_id)
        if existing is not None:
            plan["existing_card"] = {"status": existing["status"],
                                     "card_version": int(existing["card_version"])}
            plan["problems"].append(str(CardExistsError(
                cycle_id, request_id, existing["status"], int(existing["card_version"]))))

        cur = conn.cursor()
        cfg = wl.get_source_cfg(cur, ctx["source_key"])
        if cfg is None:
            plan["problems"].append(f"ไม่พบ source ที่ active ของ {ctx['source_key']} ใน source_registry")
        else:
            view = _q(cfg["src_view"])
            plan["source_view"] = cfg["src_view"]
            if cfg["layout"] == "WIDE":
                try:
                    data_cols = wl.snapshot_data_columns(cur, cfg["source_system"])
                    wl.check_view_matches(cur, view, data_cols, cfg["id_col"])
                    plan["columns_match"] = True
                except SystemExit as e:
                    plan["columns_match"] = False
                    plan["problems"].append(str(e))
            cur.execute(f"SELECT COUNT(*) FROM {view} WHERE company_code = ?", ctx["routing_value"])
            plan["rows_in_hr_now"] = int(cur.fetchone()[0])

        if _should_export(export_view, False):
            root = os.environ.get("SP_ROOT_FOLDER", "Approval_Exports").strip() or "Approval_Exports"
            plan["excel_file"] = (f"{root}/{cycle_id}/"
                                  f"{ctx['source_key']}_{ctx['routing_value']}_{cycle_id}.xlsx")
        else:
            plan["excel_file"] = None
    finally:
        conn.close()
    if plan["problems"]:
        plan["status"] = "WOULD_FAIL"
    return plan


def main() -> int:
    ap = argparse.ArgumentParser(description="ส่งการ์ดอนุมัติ (Flow 1)")
    ap.add_argument("--source-key", required=True)
    ap.add_argument("--routing-value", required=True)
    ap.add_argument("--cycle", required=True, help="cycle_id เช่น 2026-11")
    # ไม่มี --request-id โดยตั้งใจ: request_id ถูกประกอบจาก source_key:routing_value
    # เสมอ (build_request_id) เพื่อบังคับ 1 company = 1 request/รอบ.
    ap.add_argument("--record-count", type=int, default=0)
    ap.add_argument("--expiry-hours", type=int, default=24)
    ap.add_argument("--card-version", type=int, default=1,
                    help="เลข version การ์ด (resend ใช้ค่าเดิม+1)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true",
                      help="ดูแผนเท่านั้น: ไม่เขียน DB ไม่ clone snapshot ไม่ส่งอะไร (เหมือน --dry-run ของงานอื่น)")
    mode.add_argument("--no-send", action="store_true",
                      help="ทดสอบเท่านั้น: clone snapshot + บันทึกการ์ด PENDING จริง แต่ไม่ยิง Power Automate "
                           "(send_monthly จะข้ามบริษัทนี้ของรอบนี้)")
    ap.add_argument("--export-view", dest="export_view", action="store_true", default=None,
                    help="บังคับ export ขึ้น SharePoint (ปกติเปิดอัตโนมัติ ยกเว้น --no-send)")
    ap.add_argument("--no-export-view", dest="export_view", action="store_false",
                    help="ไม่ export ส่งการ์ดโดยไม่มีปุ่ม View")
    args = ap.parse_args()

    import json
    # DRY_RUN=1 = ดูแผน เหมือน --dry-run (ตรงกับ expire_and_resend)
    if args.dry_run or os.environ.get("DRY_RUN", "").strip() == "1":
        plan = plan_send(source_key=args.source_key, routing_value=args.routing_value,
                         cycle_id=args.cycle, expiry_hours=args.expiry_hours,
                         export_view=args.export_view)
        print(json.dumps(plan, ensure_ascii=False, indent=2, default=str))
        print("[DRY-RUN] ดูแผนเท่านั้น ไม่ได้เขียน DB และไม่ได้ส่งการ์ด", file=sys.stderr)
        return 0 if plan["status"] == "PLANNED" else 1

    result = send_card(
        source_key=args.source_key, routing_value=args.routing_value,
        cycle_id=args.cycle,
        record_count=args.record_count, expiry_hours=args.expiry_hours, dry_run=args.no_send,
        export_view=args.export_view, card_version=args.card_version,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.no_send:
        print("[WARN] --no-send ไม่ได้ส่งการ์ด แต่บันทึกการ์ด PENDING + snapshot ลง DB แล้ว "
              "send_monthly จะข้ามบริษัทนี้ของรอบนี้ "
              "(ล้างด้วย scripts/_undo_dry_run_card.py หรือรอให้หมดอายุแล้ว expire_and_resend ส่งใบใหม่)",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
