/* =============================================================================
   Migration: ถอน BAD_CONFIG และ DRY_RUN ออกจาก CK_scan_load_log_result
   -----------------------------------------------------------------------------
   เหตุผล: flow จริงที่ scheduler รัน (scan_unified -> unified_load.merge_one) ไม่เขียน 2 ค่านี้ลง log
     - BAD_CONFIG : merge_one ไม่มี path นี้ (อ่านจาก snapshot แล้ว ไม่มี contract check ตอน merge);
                    มีเฉพาะ scan_load.py เดิม (เลิก schedule แล้ว)
     - DRY_RUN    : merge_one โหมด dry-run คืน dict แล้ว rollback โดยไม่เขียน log;
                    มีเฉพาะ scan_load.py เดิมที่เขียน

   ค่าที่เหลือ = ที่ flow ปัจจุบันเขียนจริง:
     merge   : LOADED, CLOSED, SKIPPED_EMPTY_SOURCE, REJECTED_OLDER_CYCLE, NO_CONFIG,
               FAILED_DQ, FAILED_* (LOCK/NO_SNAPSHOT/SNAPSHOT_INCOMPLETE/DELETE_THRESHOLD/EXCEPTION)
     snapshot: SNAPSHOT, SNAPSHOT_SKIPPED, SNAPSHOT_BLOCKED, SNAPSHOT_FAILED

   หมายเหตุ: คอลัมน์ dry_run (BIT) คงไว้ — ops.v_source_sla_history และ snapshot guard ยัง filter ด้วยมัน
   ⚠️ scan_load.py เดิม (ไม่ได้ schedule) ถ้าถูกรันมือด้วยกรณี NO_CONFIG/BAD_CONFIG/DRY_RUN
      จะเขียน log ไม่ได้ (โค้ดดัก exception แล้วพิมพ์ [WARN] — scan ไม่พัง)

   idempotent. ⚠️ ADD CONSTRAINT จะ fail ถ้ามีแถวเดิม result เป็น BAD_CONFIG/DRY_RUN — เช็กก่อน:
        SELECT DISTINCT result FROM approval.scan_load_log WHERE result IN ('BAD_CONFIG','DRY_RUN');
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
                   'SNAPSHOT','SNAPSHOT_SKIPPED','SNAPSHOT_BLOCKED','SNAPSHOT_FAILED',
                   'REJECTED_OLDER_CYCLE','FAILED_DQ','CLOSED')
        OR result LIKE 'FAILED[_]%'
    );
GO

PRINT 'CK_scan_load_log_result updated (removed BAD_CONFIG / DRY_RUN).';
GO
