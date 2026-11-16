/* =============================================================================
   Migration: scan_load_log รองรับ unified non_sap_target (โซน A ของ design_unified_target.md)
   -----------------------------------------------------------------------------
   ทำ (idempotent):
   1) เปลี่ยน company_code -> Latin1_General_100_CS_AS (เดิม CI) เพื่อ join กับ
      ops.source_load_status (CS_AS) ได้โดยไม่ชน collation
   2) เพิ่ม source_key NVARCHAR(128) CS_AS (snapshot guard หาผลล่าสุดต่อ (source_key, company_code))
   3) เพิ่ม source_as_of DATETIME2(3) (ทำ ops.v_source_sla_history)
   4) เพิ่ม post_snapshot BIT (flag approve ช้าหลังถ่าย snapshot)
   5) ปรับ result CHECK ให้ครอบ "เฉพาะค่าที่โค้ดเขียนจริง" (unified เพิ่ม
      REJECTED_OLDER_CYCLE/FAILED_DQ/CLOSED; ลบ SUPERSEDED/CANCELLED/NOT_LATEST_BATCH
      ที่ไม่มีโค้ดเขียนลงตารางนี้ — รายละเอียดดูที่ block ข้อ 5)

   ไม่แตะ source_registry / routing_rule (เช็กแล้วเป็น CS_AS อยู่แล้ว)
   company_code อยู่ใน INCLUDE ของ IX_scan_load_log_cycle -> ต้อง drop index ก่อน ALTER COLLATE
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- -----------------------------------------------------------------------------
-- 1) company_code -> CS_AS (ต้อง drop index ที่ INCLUDE company_code ก่อน)
-- -----------------------------------------------------------------------------
IF EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_scan_load_log_cycle'
           AND object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    DROP INDEX IX_scan_load_log_cycle ON [approval].[scan_load_log];
GO
-- เปลี่ยน collation เฉพาะถ้ายังไม่ใช่ CS_AS
IF EXISTS (SELECT 1 FROM sys.columns c
           WHERE c.object_id = OBJECT_ID(N'[approval].[scan_load_log]')
             AND c.name = N'company_code'
             AND c.collation_name <> N'Latin1_General_100_CS_AS')
    ALTER TABLE [approval].[scan_load_log]
        ALTER COLUMN company_code NVARCHAR(64) COLLATE Latin1_General_100_CS_AS NULL;
GO

-- -----------------------------------------------------------------------------
-- 2) source_key CS_AS
-- -----------------------------------------------------------------------------
IF COL_LENGTH(N'[approval].[scan_load_log]', N'source_key') IS NULL
    ALTER TABLE [approval].[scan_load_log]
        ADD source_key NVARCHAR(128) COLLATE Latin1_General_100_CS_AS NULL;
GO

-- -----------------------------------------------------------------------------
-- 3) source_as_of
-- -----------------------------------------------------------------------------
IF COL_LENGTH(N'[approval].[scan_load_log]', N'source_as_of') IS NULL
    ALTER TABLE [approval].[scan_load_log] ADD source_as_of DATETIME2(3) NULL;
GO

-- -----------------------------------------------------------------------------
-- 4) post_snapshot
-- -----------------------------------------------------------------------------
IF COL_LENGTH(N'[approval].[scan_load_log]', N'post_snapshot') IS NULL
    ALTER TABLE [approval].[scan_load_log]
        ADD post_snapshot BIT NOT NULL CONSTRAINT DF_sll_post_snap DEFAULT (0);
GO

-- -----------------------------------------------------------------------------
-- 5) result CHECK — ครอบ "เฉพาะค่าที่โค้ดเขียนจริง" ลง scan_load_log — drop ตัวเดิมแล้วสร้างใหม่
--    ที่มาของแต่ละค่า (ตรวจจากโค้ด src/):
--      unified_load.py : LOADED, SKIPPED_EMPTY_SOURCE, NO_CONFIG, REJECTED_OLDER_CYCLE,
--                        FAILED_DQ, CLOSED, DRY_RUN, FAILED_* (LOCK/NO_SNAPSHOT/
--                        SNAPSHOT_INCOMPLETE/DELETE_THRESHOLD/EXCEPTION)
--      scan_load.py    : LOADED, SKIPPED_EMPTY_SOURCE, NO_CONFIG, BAD_CONFIG, DRY_RUN,
--                        FAILED_* (DUPLICATE_KEY/DELETE_THRESHOLD/EXCEPTION)
--      snapshot*.py    : SNAPSHOT, SNAPSHOT_SKIPPED, SNAPSHOT_BLOCKED, SNAPSHOT_FAILED
--    ลบออกเพราะ "ไม่มีโค้ดเขียนค่านี้ลง scan_load_log เลย" (เป็นค่าของตารางอื่น/ไม่ได้ทำ):
--      SUPERSEDED       -> เป็น approval_status.load_status (คนละตาราง)
--      CANCELLED        -> เป็น non_sap_target.row_state (คนละตาราง)
--      NOT_LATEST_BATCH -> ไม่มีการเขียนที่ไหนเลย (วางแผนไว้แต่ไม่ได้ทำ)
--    ⚠️ ถ้า DB เดิมมีแถว result = ค่าเหล่านี้อยู่ ADD CONSTRAINT จะ fail —
--       เช็กก่อน: SELECT DISTINCT result FROM approval.scan_load_log;
-- -----------------------------------------------------------------------------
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

-- -----------------------------------------------------------------------------
-- 6) สร้าง index กลับ (company_code ตอนนี้ CS_AS แล้ว) + index ช่วย guard ต่อ (source_key, company_code)
-- -----------------------------------------------------------------------------
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_scan_load_log_cycle'
               AND object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    CREATE INDEX IX_scan_load_log_cycle
        ON [approval].[scan_load_log] (cycle_id, finished_at)
        INCLUDE (request_id, company_code, result,
                 inserted_count, updated_count, deleted_count);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_scan_load_log_src_comp'
               AND object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    CREATE INDEX IX_scan_load_log_src_comp
        ON [approval].[scan_load_log] (source_key, company_code, log_id)
        INCLUDE (result, cycle_id);
GO

PRINT 'scan_load_log migrated for unified (company_code CS_AS + source_key + source_as_of + post_snapshot + result CHECK).';
GO
