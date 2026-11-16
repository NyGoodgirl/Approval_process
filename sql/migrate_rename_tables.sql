/* =============================================================================
   Migration: rename tables ตัด "teams" ออก
   -----------------------------------------------------------------------------
     approval.teams_approval_status  ->  approval.approval_status
     approval.teams_approval_audit   ->  approval.approval_log

   เหตุผล: "teams" เป็น implementation detail (ช่องทางส่งการ์ดคือ Teams) ไม่ควร
   อยู่ในชื่อ table. ชื่อใหม่เข้าชุด: _status = สถานะปัจจุบัน (state),
   _log = บันทึก event ของ callback (idempotency + audit).

   ไฟล์นี้เปลี่ยนชื่อของจริงใน Azure SQL (ตารางถูกสร้างไปแล้ว) ให้ตรงกับ
   schema.sql / โค้ด Python เวอร์ชันใหม่. rename ครบทั้ง:
     - table (sp_rename 'schema.old', 'new')
     - PK constraint       PK_teams_approval_*  -> PK_approval_*
     - index               IX_audit_*           -> IX_log_*
     - CHECK/DEFAULT        CK_/DF_teams_approval_* -> CK_/DF_approval_*

   ⚠️ sp_rename ของ object (table) ใช้ชื่อใหม่แบบ "ไม่มี schema prefix"
      (parameter ที่ 2 เป็นชื่อใหม่ใน schema เดิม). ส่วน rename ของ
      constraint/index ใช้ 'schema.table.object' -> 'newname'.

   idempotent: เช็คการมีอยู่ก่อนทุกขั้น (rename เฉพาะเมื่อชื่อเก่ายังอยู่). รันซ้ำได้.
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- =============================================================================
-- 1) rename TABLE
-- =============================================================================
IF OBJECT_ID(N'[approval].[teams_approval_status]', N'U') IS NOT NULL
   AND OBJECT_ID(N'[approval].[approval_status]', N'U') IS NULL
    EXEC sp_rename N'approval.teams_approval_status', N'approval_status';
GO
IF OBJECT_ID(N'[approval].[teams_approval_audit]', N'U') IS NOT NULL
   AND OBJECT_ID(N'[approval].[approval_log]', N'U') IS NULL
    EXEC sp_rename N'approval.teams_approval_audit', N'approval_log';
GO

-- =============================================================================
-- 2) rename PRIMARY KEY constraints
-- =============================================================================
IF EXISTS (SELECT 1 FROM sys.key_constraints
           WHERE name = N'PK_teams_approval_status'
             AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    EXEC sp_rename N'approval.PK_teams_approval_status', N'PK_approval_status', N'OBJECT';
GO
IF EXISTS (SELECT 1 FROM sys.key_constraints
           WHERE name = N'PK_teams_approval_audit'
             AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    EXEC sp_rename N'approval.PK_teams_approval_audit', N'PK_approval_log', N'OBJECT';
GO

-- =============================================================================
-- 3) rename INDEXES
--    status: IX_status_* เดิมไม่มี "teams" อยู่แล้ว -> คงไว้
--    audit : IX_audit_* -> IX_log_*
-- =============================================================================
IF EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_cycle_request'
           AND object_id = OBJECT_ID(N'[approval].[approval_log]'))
    EXEC sp_rename N'approval.approval_log.IX_audit_cycle_request', N'IX_log_cycle_request', N'INDEX';
GO
IF EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_audit_received_at'
           AND object_id = OBJECT_ID(N'[approval].[approval_log]'))
    EXEC sp_rename N'approval.approval_log.IX_audit_received_at', N'IX_log_received_at', N'INDEX';
GO

-- =============================================================================
-- 4) rename DEFAULT constraints
--    status: DF_status_* ไม่มี "teams" -> คงไว้
--    audit : DF_audit_received_at / DF_audit_retry_count -> DF_log_*
-- =============================================================================
IF EXISTS (SELECT 1 FROM sys.default_constraints
           WHERE name = N'DF_audit_received_at'
             AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    EXEC sp_rename N'approval.DF_audit_received_at', N'DF_log_received_at', N'OBJECT';
GO
IF EXISTS (SELECT 1 FROM sys.default_constraints
           WHERE name = N'DF_audit_retry_count'
             AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    EXEC sp_rename N'approval.DF_audit_retry_count', N'DF_log_retry_count', N'OBJECT';
GO

-- =============================================================================
-- 5) rename CHECK constraints — status
--    CK_teams_approval_status_*  ->  CK_approval_status_*
-- =============================================================================
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_teams_approval_status_status'
           AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    EXEC sp_rename N'approval.CK_teams_approval_status_status', N'CK_approval_status_status', N'OBJECT';
GO
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_teams_approval_status_source_system'
           AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    EXEC sp_rename N'approval.CK_teams_approval_status_source_system', N'CK_approval_status_source_system', N'OBJECT';
GO
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_teams_approval_status_card_version'
           AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    EXEC sp_rename N'approval.CK_teams_approval_status_card_version', N'CK_approval_status_card_version', N'OBJECT';
GO
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_teams_approval_status_record_count'
           AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    EXEC sp_rename N'approval.CK_teams_approval_status_record_count', N'CK_approval_status_record_count', N'OBJECT';
GO
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_teams_approval_status_key_notrail'
           AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    EXEC sp_rename N'approval.CK_teams_approval_status_key_notrail', N'CK_approval_status_key_notrail', N'OBJECT';
GO
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_teams_approval_status_load_status'
           AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    EXEC sp_rename N'approval.CK_teams_approval_status_load_status', N'CK_approval_status_load_status', N'OBJECT';
GO

-- =============================================================================
-- 6) rename CHECK constraints — audit/log
--    CK_teams_approval_audit_*  ->  CK_approval_log_*
-- =============================================================================
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_teams_approval_audit_decision'
           AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    EXEC sp_rename N'approval.CK_teams_approval_audit_decision', N'CK_approval_log_decision', N'OBJECT';
GO
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_teams_approval_audit_proc_status'
           AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    EXEC sp_rename N'approval.CK_teams_approval_audit_proc_status', N'CK_approval_log_proc_status', N'OBJECT';
GO
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_teams_approval_audit_card_version'
           AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    EXEC sp_rename N'approval.CK_teams_approval_audit_card_version', N'CK_approval_log_card_version', N'OBJECT';
GO
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_teams_approval_audit_retry_count'
           AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    EXEC sp_rename N'approval.CK_teams_approval_audit_retry_count', N'CK_approval_log_retry_count', N'OBJECT';
GO
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_teams_approval_audit_context_json'
           AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    EXEC sp_rename N'approval.CK_teams_approval_audit_context_json', N'CK_approval_log_context_json', N'OBJECT';
GO
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_teams_approval_audit_key_notrail'
           AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    EXEC sp_rename N'approval.CK_teams_approval_audit_key_notrail', N'CK_approval_log_key_notrail', N'OBJECT';
GO

PRINT 'renamed: teams_approval_status -> approval_status, teams_approval_audit -> approval_log (+ PK/index/constraint).';
GO
