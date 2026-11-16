/* =============================================================================
   Migration: ล้างค่า result ที่ไม่ได้ใช้ออกจาก CK_scan_load_log_result
   -----------------------------------------------------------------------------
   เหตุผล: ตรวจโค้ด src/ ทั้งหมดแล้ว ไม่มีจุดใดเขียน 3 ค่านี้ลง scan_load_log.result
     - SUPERSEDED       -> เป็นค่าของ approval_status.load_status (คนละตาราง)
     - CANCELLED        -> เป็นค่าของ non_sap_target.row_state (คนละตาราง)
     - NOT_LATEST_BATCH -> ไม่มีการเขียนที่ไหนเลย (วางแผนไว้แต่ไม่ได้ทำ)

   ค่าที่เหลือ = ที่โค้ดเขียนจริง:
     unified_load.py : LOADED, SKIPPED_EMPTY_SOURCE, NO_CONFIG, REJECTED_OLDER_CYCLE,
                       FAILED_DQ, CLOSED, DRY_RUN, FAILED_*
     scan_load.py    : LOADED, SKIPPED_EMPTY_SOURCE, NO_CONFIG, BAD_CONFIG, DRY_RUN, FAILED_*
     snapshot*.py    : SNAPSHOT, SNAPSHOT_SKIPPED, SNAPSHOT_BLOCKED, SNAPSHOT_FAILED

   idempotent: drop CHECK เดิม (ถ้ามี) แล้วสร้างใหม่ด้วยรายการที่ล้างแล้ว
   ⚠️ ถ้ามีแถวเดิม result เป็น SUPERSEDED/CANCELLED/NOT_LATEST_BATCH อยู่ในตาราง
      ADD CONSTRAINT จะ fail — เช็กก่อน:
        SELECT DISTINCT result FROM approval.scan_load_log
         WHERE result IN ('SUPERSEDED','CANCELLED','NOT_LATEST_BATCH');
      (ปกติ query นี้ควรว่าง เพราะไม่มีโค้ดเขียนค่าเหล่านี้)
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF EXISTS (SELECT 1 FROM sys.check_constraints
           WHERE name = N'CK_scan_load_log_result'
             AND parent_object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    ALTER TABLE [approval].[scan_load_log] DROP CONSTRAINT CK_scan_load_log_result;
GO

ALTER TABLE [approval].[scan_load_log]
    ADD CONSTRAINT CK_scan_load_log_result CHECK (
        result IN ('LOADED','SKIPPED_EMPTY_SOURCE','NO_CONFIG',
                   'BAD_CONFIG','DRY_RUN',
                   'SNAPSHOT','SNAPSHOT_SKIPPED','SNAPSHOT_BLOCKED','SNAPSHOT_FAILED',
                   'REJECTED_OLDER_CYCLE','FAILED_DQ','CLOSED')
        OR result LIKE 'FAILED[_]%'
    );
GO

PRINT 'CK_scan_load_log_result cleaned (removed SUPERSEDED / CANCELLED / NOT_LATEST_BATCH).';
GO
