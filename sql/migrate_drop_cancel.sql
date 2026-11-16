/* =============================================================================
   Migration: ยุบ cancel (Flow 5) + ลด status เหลือ 4 ค่า
   -----------------------------------------------------------------------------
   เหตุผล: ไม่ใช้ flow ยกเลิกหลังอนุมัติ. เหลือ state หลัก 4 ค่า:
           PENDING / APPROVED / REJECTED / EXPIRED
   (ตัด NO_NOTIFICATION + CANCELLED/CANCEL_REQUESTED/CANCELLED_REVERSED/CANCEL_FAILED)

   ไฟล์นี้ sync ตารางที่สร้างไปก่อนหน้า (datatank_thai) ให้ตรงกับ schema ใหม่:
     1) approval_status: ลด status CHECK -> 4 ค่า, ลบคอลัมน์ cancel_*
     2) approval_log: ลด decision CHECK -> APPROVE/REJECT
     3) hr_position_target: ลบคอลัมน์ cancel_* + revert row_state CHECK -> ACTIVE/DELETED
        (+ ลบ index IX_target_batch ที่มีไว้ให้ compensation)

   idempotent: เช็คการมีอยู่ก่อนทุกขั้น. รันซ้ำได้.
   ⚠️ ต้องไม่มีข้อมูลที่ status หรือ row_state เป็นค่า cancel ค้างอยู่ (ไม่งั้น CHECK ใหม่ fail).
      DB นี้เป็น POC เพิ่ง setup -> ไม่มีแถว cancel. ถ้ามีข้อมูลจริง ต้อง clean ก่อน.
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- =============================================================================
-- 1) approval_status
-- =============================================================================
-- drop CHECK เดิมก่อน (อ้างค่า cancel/NO_NOTIFICATION)
IF EXISTS (SELECT 1 FROM sys.check_constraints
           WHERE name = N'CK_approval_status_status'
             AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status] DROP CONSTRAINT CK_approval_status_status;
GO
-- ลบคอลัมน์ cancel_*
IF COL_LENGTH(N'[approval].[approval_status]', N'cancel_event_id') IS NOT NULL
    ALTER TABLE [approval].[approval_status] DROP COLUMN cancel_event_id;
GO
IF COL_LENGTH(N'[approval].[approval_status]', N'cancelled_by') IS NOT NULL
    ALTER TABLE [approval].[approval_status] DROP COLUMN cancelled_by;
GO
IF COL_LENGTH(N'[approval].[approval_status]', N'cancelled_at_utc') IS NOT NULL
    ALTER TABLE [approval].[approval_status] DROP COLUMN cancelled_at_utc;
GO
IF COL_LENGTH(N'[approval].[approval_status]', N'cancel_reason') IS NOT NULL
    ALTER TABLE [approval].[approval_status] DROP COLUMN cancel_reason;
GO
-- สร้าง CHECK ใหม่ (4 ค่า)
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_status'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_status CHECK (status IN (
            'PENDING','APPROVED','REJECTED','EXPIRED'));
GO

-- =============================================================================
-- 2) approval_log — decision CHECK -> APPROVE/REJECT
-- =============================================================================
IF EXISTS (SELECT 1 FROM sys.check_constraints
           WHERE name = N'CK_approval_log_decision'
             AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    ALTER TABLE [approval].[approval_log] DROP CONSTRAINT CK_approval_log_decision;
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_log_decision'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    ALTER TABLE [approval].[approval_log]
        ADD CONSTRAINT CK_approval_log_decision CHECK (decision IN ('APPROVE','REJECT'));
GO

-- =============================================================================
-- 3) hr_position_target — ลบ cancel_* + revert row_state CHECK + drop IX_target_batch
-- =============================================================================
IF EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_target_batch'
           AND object_id = OBJECT_ID(N'[dbo].[hr_position_target]'))
    DROP INDEX IX_target_batch ON [dbo].[hr_position_target];
GO
IF EXISTS (SELECT 1 FROM sys.check_constraints
           WHERE name = N'CK_tgt_row_state'
             AND parent_object_id = OBJECT_ID(N'[dbo].[hr_position_target]'))
    ALTER TABLE [dbo].[hr_position_target] DROP CONSTRAINT CK_tgt_row_state;
GO
IF COL_LENGTH(N'[dbo].[hr_position_target]', N'cancel_event_id') IS NOT NULL
    ALTER TABLE [dbo].[hr_position_target] DROP COLUMN cancel_event_id;
GO
IF COL_LENGTH(N'[dbo].[hr_position_target]', N'cancelled_at_utc') IS NOT NULL
    ALTER TABLE [dbo].[hr_position_target] DROP COLUMN cancelled_at_utc;
GO
IF COL_LENGTH(N'[dbo].[hr_position_target]', N'cancel_reason') IS NOT NULL
    ALTER TABLE [dbo].[hr_position_target] DROP COLUMN cancel_reason;
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_tgt_row_state'
                 AND parent_object_id = OBJECT_ID(N'[dbo].[hr_position_target]'))
    ALTER TABLE [dbo].[hr_position_target]
        ADD CONSTRAINT CK_tgt_row_state CHECK (row_state IN ('ACTIVE','DELETED'));
GO

PRINT 'cancel feature dropped: status=4 values, cancel columns removed, CHECKs tightened.';
GO
