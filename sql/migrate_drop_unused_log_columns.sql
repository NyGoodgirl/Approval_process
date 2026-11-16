/* =============================================================================
   Migration: ถอดของที่ "ไม่เกิด/ไม่ได้ใช้" ออกจาก event log 2 ตาราง
   -----------------------------------------------------------------------------
   ตรวจจากโค้ด src/ ทั้งหมดแล้ว:

   1) approval.approval_log.processing_status — ค่า 'RECEIVED' ไม่เคยถูกเขียน
      audit_store.claim() INSERT เป็น 'PROCESSING' ตรง ๆ, complete()→'COMPLETED',
      fail()→'FAILED'. ไม่มีจุดใดเขียน 'RECEIVED' และ retry path เทียบแค่ FAILED.
      -> ลบ 'RECEIVED' ออกจาก CK_approval_log_proc_status

   2) approval.scan_load_log.load_batch_key — เขียนทุกแถวแต่ไม่มี SELECT/JOIN/WHERE
      ไหนในโค้ดอ่านคอลัมน์นี้จาก log นี้เลย. load_batch_key ที่ "ใช้จริง" อยู่ที่
      approval_status + dbo.non_sap_target (มี index IX_non_sap_batch + ใช้ตอน cancel)
      -> DROP COLUMN load_batch_key ออกจาก scan_load_log (+ สร้าง index ที่เคย INCLUDE
         มันใหม่โดยไม่มีคอลัมน์นี้)

   idempotent: เช็กก่อนทุกขั้น รันซ้ำได้
   ⚠️ รันหลัง schema.sql / target_hr_position.sql / migrate_scan_load_log_collation.sql
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- -----------------------------------------------------------------------------
-- 1) approval_log.processing_status — ลบ 'RECEIVED' ออกจาก CHECK
--    ⚠️ ถ้ามีแถวเดิม processing_status='RECEIVED' อยู่ ADD จะ fail — เช็กก่อน:
--       SELECT COUNT(*) FROM approval.approval_log WHERE processing_status='RECEIVED';
--       (ปกติควรเป็น 0 เพราะไม่มีโค้ดเขียนค่านี้)
-- -----------------------------------------------------------------------------
IF EXISTS (SELECT 1 FROM sys.check_constraints
           WHERE name = N'CK_approval_log_proc_status'
             AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    ALTER TABLE [approval].[approval_log] DROP CONSTRAINT CK_approval_log_proc_status;
GO
ALTER TABLE [approval].[approval_log]
    ADD CONSTRAINT CK_approval_log_proc_status CHECK (processing_status IN
        ('PROCESSING','COMPLETED','FAILED'));
GO

-- -----------------------------------------------------------------------------
-- 2) scan_load_log.load_batch_key — DROP COLUMN
--    คอลัมน์นี้อยู่ใน INCLUDE ของ IX_scan_load_log_src_comp -> ต้อง drop index ก่อน
-- -----------------------------------------------------------------------------
IF EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_scan_load_log_src_comp'
           AND object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    DROP INDEX IX_scan_load_log_src_comp ON [approval].[scan_load_log];
GO
IF COL_LENGTH(N'[approval].[scan_load_log]', N'load_batch_key') IS NOT NULL
    ALTER TABLE [approval].[scan_load_log] DROP COLUMN load_batch_key;
GO
-- สร้าง index กลับ (ไม่มี load_batch_key ใน INCLUDE แล้ว)
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_scan_load_log_src_comp'
               AND object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    CREATE INDEX IX_scan_load_log_src_comp
        ON [approval].[scan_load_log] (source_key, company_code, log_id)
        INCLUDE (result, cycle_id);
GO

PRINT 'Dropped unused: approval_log RECEIVED enum + scan_load_log.load_batch_key column.';
GO
