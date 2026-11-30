# Design: Retention — ลบ snapshot รายเดือนที่ครบ 1 ปี

> ไฟล์: `src/retention_snapshot_tables.py` (รายเดือน วันที่ 1 04:30 ผ่าน `scheduler/run_monthly_snapshot_retention.ps1`)
> **สถานะ:** task ปิดไว้เป็นค่าเริ่มต้น เปิดด้วย `register_tasks.ps1 -EnableSnapshotRetention` (`DROP TABLE` กู้คืนไม่ได้)
> retention เดิม (`retention_purge.py` ล้าง `scan_load_log` / `approval_log` / snapshot ตอนส่งการ์ด) ถูกเลิกใช้และลบแล้ว

## ขอบเขต

ลบเฉพาะตาราง `dbo.NON_SAP_<yyyyMM>` และ `dbo.SAP_<yyyyMM>` (schema ตาม `SNAPSHOT_SCHEMA`, default `dbo`) ที่ `snapshot_unified.py` สร้างตอนปิดรอบรายเดือน
ชื่อต้องตรง `^(NON_SAP|SAP)_\d{4}(0[1-9]|1[0-2])$` เท่านั้น จึงไม่แตะ `__tmp`, `non_sap_target`, `sap_target`, ตาราง `approval.*` หรือตารางอื่น

## กติกา

อายุ = (ปี×12+เดือนปัจจุบัน ตามเวลาไทย) − (ปี×12+เดือนในชื่อตาราง) ลบเมื่ออายุ ≥ `--months` (default 12, ขั้นต่ำ 12)
ตัวอย่าง 2026-12: `NON_SAP_202512` (ครบ 12 เดือน) ถูกลบ, `NON_SAP_202601` ยังอยู่

## วิธีรัน

```
py src/retention_snapshot_tables.py --dry-run
py src/retention_snapshot_tables.py [--months 12]
```

exit code: 0 ปกติ, 1 เมื่อ exception, `SystemExit` เมื่อ `--months` < 12 · ไม่มี archive ก่อนลบ
