/* =============================================================================
   Retention — index ช่วยล้างแถวเก่าของ append-only tables (เก็บ 1 ปี)
   -----------------------------------------------------------------------------
   รันซ้ำได้ (IF NOT EXISTS). ดูดีไซน์: docs/design_retention.md

   ล้าง (โดย src/retention_purge.py):
     approval.scan_load_log   anchor = finished_at  (มี IX_scan_load_log_cycle ครอบอยู่แล้ว)
     approval.approval_log    anchor = received_at   (ยังไม่มี index -> เพิ่มที่นี่)

   ทำไมต้อง index บน anchor:
     DELETE TOP (N) ... WHERE <anchor> < @cutoff แบบ batched จะวนหลายรอบ
     ถ้าไม่มี index บน anchor -> ทุก batch ต้อง scan ตารางหา row เก่า (ยิ่งตารางใหญ่ยิ่งช้า)
     index บน anchor -> seek ช่วงเวลาที่จะลบได้ตรง
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- -----------------------------------------------------------------------------
-- approval_log : index บน received_at (anchor ของ retention)
-- -----------------------------------------------------------------------------
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_log_received_at'
               AND object_id = OBJECT_ID(N'[approval].[approval_log]'))
    CREATE INDEX IX_log_received_at
        ON [approval].[approval_log] (received_at);
GO

-- -----------------------------------------------------------------------------
-- scan_load_log : finished_at อยู่ใน IX_scan_load_log_cycle (cycle_id, finished_at)
--   leading column เป็น cycle_id ทำให้ seek ด้วย finished_at เดี่ยว ๆ ไม่ตรงนัก
--   -> เพิ่ม index บน finished_at ตรง ๆ ช่วย batched delete ให้ seek ช่วงเวลาได้
-- -----------------------------------------------------------------------------
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_scan_load_log_finished_at'
               AND object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    CREATE INDEX IX_scan_load_log_finished_at
        ON [approval].[scan_load_log] (finished_at);
GO

PRINT 'Retention indexes created / verified (approval_log.received_at, scan_load_log.finished_at).';
GO
