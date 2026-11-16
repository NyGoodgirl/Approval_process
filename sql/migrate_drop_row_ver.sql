-- =============================================================================
-- migrate: ลบคอลัมน์ row_ver (ROWVERSION) ออกจาก approval.approval_status
--
-- เหตุผล: row_ver ถูกเพิ่มไว้ทำ optimistic concurrency แต่โค้ดไม่เคยใช้ —
--   การกัน race ทำด้วย conditional UPDATE (WHERE status/card_version ตรง + @@ROWCOUNT)
--   อยู่แล้ว. row_ver จึงซ้ำซ้อน + โผล่เป็นไบนารีเพี้ยนเวลา SELECT *.
--
-- idempotent: ลบเฉพาะถ้าคอลัมน์ยังมีอยู่ (รันซ้ำได้ ไม่ error).
-- ROWVERSION ไม่มี DEFAULT/CHECK constraint แยก จึง DROP COLUMN ได้ตรง ๆ.
-- =============================================================================
IF EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id = OBJECT_ID(N'[approval].[approval_status]')
      AND name = N'row_ver'
)
BEGIN
    ALTER TABLE [approval].[approval_status] DROP COLUMN [row_ver];
    PRINT 'dropped column approval.approval_status.row_ver';
END
ELSE
    PRINT 'column row_ver not present — nothing to do';
GO
