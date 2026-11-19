"""Send approval card (Flow 1).

Resolve config, build the card, post to Power Automate, then mark PENDING.
Set DRY_RUN=1 to test without actually sending.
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
from approval_store import ApprovalStatusStore, RaceLostError  # noqa: E402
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


def _should_export(export_view: Optional[bool], dry_run: bool) -> bool:
    """None = auto (เปิด ยกเว้น dry-run หรือ SP_EXPORT_ENABLED=0); True/False = บังคับ."""
    if export_view is not None:
        return export_view
    if dry_run:
        return False
    return os.environ.get("SP_EXPORT_ENABLED", "1").strip() != "0"


def build_request_id(source_key: str, routing_value: str) -> str:
    """รหัสคำขออนุมัติมาตรฐาน = source_key:routing_value (1 company = 1 request/รอบ).

    request_id เป็นส่วนหนึ่งของ business key (คู่กับ cycle_id) จึงต้องเป็นค่าที่
    "คำนวณจาก source + company" ไม่ใช่ค่าที่คนตั้งเอง — ไม่งั้น company เดียวกัน
    ตั้งชื่อต่างกันจะกลายเป็นหลายการ์ด/รอบ (ดู unique index กันซ้ำที่ชั้น DB ด้วย).
    """
    return f"{source_key}:{routing_value}"


def send_card(
    *, source_key: str, routing_value: str, cycle_id: str,
    request_id: Optional[str] = None, record_count: int = 0,
    expiry_hours: int = 24, dry_run: bool = False, export_view: Optional[bool] = None,
    card_version: int = 1, escalate_to_admin: bool = False,
    expected_card_version: Optional[int] = None,
    expected_status: Optional[str] = None,
) -> dict:
    # request_id ต้องสื่อถึง (source, company) เสมอ. ถ้า caller ไม่ส่งมา (ส่งครั้งแรก)
    # ให้ประกอบเองจาก source_key:routing_value — ไม่เปิดให้ตั้งชื่ออิสระ.
    # internal flow (resend/escalate/resubmit) ส่ง request_id เดิมกลับมาเพื่อ UPDATE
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

        event_id = str(uuid.uuid4())
        now = datetime.now(_ICT)
        expires_at = _iso(now + timedelta(hours=expiry_hours))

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

        if escalate_to_admin:
            # โหมด escalate (legacy): ส่งเฉพาะ admin เป็นการเตือนซ้ำ. ต้องมี admin.
            if not admin_upn_v:
                raise SystemExit(
                    f"escalate ไม่ได้: ไม่มี admin_upn ใน routing_rule สำหรับ "
                    f"{source_key}/{routing_value} (seed admin ก่อน)"
                )
            recipients = [{"upn": admin_upn_v, "object_id": admin_oid, "role": "ADMIN"}]
        else:
            # flow ปกติ: owner เสมอ + admin ด้วยถ้ามี (ส่งพร้อมกัน)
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
                escalated=escalate_to_admin,
                owner_upn=owner_upn_v,
                recipients=[r],
            )))

        # ยิง PA (ข้ามถ้า dry-run)
        http_status = None
        sent_to = []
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
                    print(f"ส่งการ์ดไป Power Automate แล้ว: {r['role']} (HTTP {http_status})")
                except Exception as exc:  # noqa: BLE001 — ผู้รับอีกคนยังต้องได้รับ
                    errors.append(exc)
                    print(f"[WARN] ส่งการ์ดถึง {r['role']} ไม่สำเร็จ: {type(exc).__name__}: {exc}",
                          file=sys.stderr)
            if not sent_to:
                # ไม่มีใครได้รับเลย = ไม่บันทึก PENDING
                raise errors[0]

        # ส่งสำเร็จแล้วค่อยบันทึกสถานะ PENDING
        store = ApprovalStatusStore(conn, _STATUS_TABLE)
        try:
            store.register_send(
                cycle_id=cycle_id, request_id=request_id,
                source_system=ctx["source_system"], event_id=event_id,
                card_version=card_version, notified_at=_iso(now),
                expires_at=expires_at, record_count=effective_record_count,
                target_table=ctx["target_table"], source_key=ctx["source_key"],
                routing_value=ctx["routing_value"],
                source_table=ctx.get("source_table") or "",
                # escalate มาที่นี่หลัง mark_escalated แล้ว ต้องคง escalated_at ไว้
                keep_escalation=escalate_to_admin,
                # waiting = data owner เสมอ แม้ escalate (owner ยังกดได้, admin เป็นแค่ผู้กดสำรอง)
                # ผู้รับการ์ดจริงยังเป็น recipient_upn (admin ตอน escalate) — แยกจาก responded_by
                waiting=ctx["approver_upn"],
                # guard resend: เขียนทับเฉพาะถ้า row ยังอยู่ version+status ที่ caller
                # mark มา (กัน decision แทรกช่วง mark->send_card ถูกลบ). ส่งครั้งแรก=None.
                expected_card_version=expected_card_version,
                expected_status=expected_status,
            )
        except RaceLostError:
            # การ์ดใบเดิมถูกตัดสิน (approve/reject) ไปแล้วในจังหวะ mark->send_card
            # จงใจไม่เขียนทับ. การ์ดใบใหม่อาจถูกส่งไป Teams แล้ว แต่ไม่เป็นไร:
            # ถ้ามีใครกด callback จะเจอ row ที่จบแล้ว -> REJECTED_STAMP (ปลอดภัย).
            # ไม่ใช่เหตุร้าย ไม่ต้อง log CRITICAL — โยนต่อให้ caller (expire/escalate)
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
        result = {
            "status": "SUBMITTED", "dry_run": dry_run, "http_status": http_status,
            "event_id": event_id, "cycle_id": cycle_id, "request_id": request_id,
            "card_version": card_version, "approver_upn": ctx["approver_upn"],
            "recipient_upn": recipient_upn, "escalated": escalate_to_admin,
            "recipient_event_ids": {r["upn"]: e for r, e, _ in sends},
            "sent_to": sent_to,
            "expires_at": expires_at, "record_count": effective_record_count,
            "summary_metrics": metrics,
        }
        return result
    finally:
        conn.close()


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
    ap.add_argument("--dry-run", action="store_true",
                    help="ไม่ยิง Power Automate (ปั้น card + register_send เท่านั้น)")
    ap.add_argument("--export-view", dest="export_view", action="store_true", default=None,
                    help="บังคับ export ขึ้น SharePoint (ปกติเปิดอัตโนมัติ ยกเว้น --dry-run)")
    ap.add_argument("--no-export-view", dest="export_view", action="store_false",
                    help="ไม่ export ส่งการ์ดโดยไม่มีปุ่ม View")
    ap.add_argument("--escalate-to-admin", action="store_true",
                    help="ส่งการ์ดให้ admin แทน owner (ป้าย Escalated) — ปกติเรียกโดย escalate_to_admin.py")
    args = ap.parse_args()

    dry = args.dry_run or os.environ.get("DRY_RUN", "").strip() == "1"
    result = send_card(
        source_key=args.source_key, routing_value=args.routing_value,
        cycle_id=args.cycle,
        record_count=args.record_count, expiry_hours=args.expiry_hours, dry_run=dry,
        export_view=args.export_view, card_version=args.card_version,
        escalate_to_admin=args.escalate_to_admin,
    )
    import json
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if dry:
        print("[WARN] --dry-run ไม่ได้ส่งการ์ด แต่บันทึกการ์ด PENDING + snapshot ลง DB แล้ว "
              "send_monthly จะข้ามบริษัทนี้ของรอบนี้ "
              "(การ์ดจะถึงผู้อนุมัติได้เมื่อหมดอายุแล้ว expire_and_resend ส่งใบใหม่ให้ หรือให้ผู้ดูแลลบแถว PENDING นี้)",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
