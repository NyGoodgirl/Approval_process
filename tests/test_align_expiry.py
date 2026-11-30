"""Unit tests: align_expiry_to_job ทำให้การ์ดหมดอายุตรงรอบ job 06:00 และถูกส่งใหม่ทุกวัน.

Run: py tests/test_align_expiry.py
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from approval_store import align_expiry_to_job, clamp_expiry_to_cycle  # noqa: E402

ICT = timezone(timedelta(hours=7))
GRACE = timedelta(minutes=60)  # เท่ากับ EXPIRY_GRACE_MINUTES ใน expire_and_resend


def t(s):
    return datetime.fromisoformat(s).replace(tzinfo=ICT)


def expiry(now):
    return clamp_expiry_to_cycle(now, align_expiry_to_job(now, now + timedelta(hours=24)), "2026-11")


def check(name, got, want):
    assert got == want, f"{name}: got {got}, want {want}"
    print("ok", name, got.isoformat())


# ใบแรก 25 พ.ย. 06:30 -> หมด 26 พ.ย. 06:00 (job วันรุ่งขึ้นหยิบได้)
check("first card 06:30", expiry(t("2026-11-25T06:30:00")), t("2026-11-26T06:00:00"))
# ใบที่ job ส่งใหม่ตอน 06:00:40 -> หมด 06:00 วันถัดไป
check("resend 06:00:40", expiry(t("2026-11-26T06:00:40")), t("2026-11-27T06:00:00"))
# ส่งมือ 14:00 -> หมด 06:00 วันถัดไป (ไม่ค้างหมดอายุถึงวันมะรืน)
check("manual 14:00", expiry(t("2026-11-26T14:00:00")), t("2026-11-27T06:00:00"))
# ส่งมือ 23:00 -> เหลือไม่ถึง 12 ชม. ถ้าตัดที่ 06:00 พรุ่งนี้ จึงเลื่อนไป 06:00 วันมะรืน
check("manual 23:00", expiry(t("2026-11-26T23:00:00")), t("2026-11-28T06:00:00"))
# ใกล้เส้นตัดรอบ (1 ธ.ค. 00:00) ยังถูก clamp เหมือนเดิม
check("near cutoff", expiry(t("2026-11-30T06:00:30")), t("2026-12-01T00:00:00"))

# จำลอง job 06:00 ทุกวัน: ต้องส่งใหม่ทุกวันตั้งแต่ 26 ถึง 30
exp = expiry(t("2026-11-25T06:30:00"))
for day in range(26, 31):
    run = t(f"2026-11-{day}T06:00:00")
    assert run + GRACE >= exp, f"day {day}: card not due ({exp})"
    exp = expiry(run + timedelta(seconds=40))
print("ok daily resend 26..30")
