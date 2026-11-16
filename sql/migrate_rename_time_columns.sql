-- =============================================================================
-- migrate: rename คอลัมน์เวลา ตัด suffix _utc ออก
--   ค่าในคอลัมน์เป็น "เวลาไทย (ICT)" แล้ว (ดู migrate_store_thai_time.sql)
--   suffix _utc จึงไม่ตรงความจริง -> rename ให้ชื่อไม่ผูก timezone
--     notified_at_utc   -> notified_at
--     responded_at_utc  -> responded_at   ... ฯลฯ (ตัด _utc ทุกคอลัมน์)
--
-- idempotent: rename เฉพาะถ้าคอลัมน์ชื่อเก่ายังมีอยู่ (รันซ้ำได้).
-- sp_rename ไม่กระทบ index/constraint/default (ชื่อคอลัมน์ใน definition อัปเดตเอง).
-- ⚠️ ต้องรันคู่กับโค้ด/DDL เวอร์ชันที่อ้างชื่อใหม่ (เฟส 2).
-- =============================================================================
SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- helper: rename ถ้าคอลัมน์เก่ายังอยู่
--   (เขียนเป็น batch ต่อคอลัมน์ ใช้ COL_LENGTH กันรันซ้ำ)

-- approval.approval_status
IF COL_LENGTH('approval.approval_status','notified_at_utc')  IS NOT NULL EXEC sp_rename 'approval.approval_status.notified_at_utc','notified_at','COLUMN';
IF COL_LENGTH('approval.approval_status','expires_at_utc')   IS NOT NULL EXEC sp_rename 'approval.approval_status.expires_at_utc','expires_at','COLUMN';
IF COL_LENGTH('approval.approval_status','responded_at_utc') IS NOT NULL EXEC sp_rename 'approval.approval_status.responded_at_utc','responded_at','COLUMN';
IF COL_LENGTH('approval.approval_status','escalated_at_utc') IS NOT NULL EXEC sp_rename 'approval.approval_status.escalated_at_utc','escalated_at','COLUMN';
IF COL_LENGTH('approval.approval_status','loaded_at_utc')    IS NOT NULL EXEC sp_rename 'approval.approval_status.loaded_at_utc','loaded_at','COLUMN';
IF COL_LENGTH('approval.approval_status','updated_at_utc')   IS NOT NULL EXEC sp_rename 'approval.approval_status.updated_at_utc','updated_at','COLUMN';
GO

-- approval.approval_log
IF COL_LENGTH('approval.approval_log','responded_at_utc') IS NOT NULL EXEC sp_rename 'approval.approval_log.responded_at_utc','responded_at','COLUMN';
IF COL_LENGTH('approval.approval_log','received_at_utc')  IS NOT NULL EXEC sp_rename 'approval.approval_log.received_at_utc','received_at','COLUMN';
IF COL_LENGTH('approval.approval_log','processed_at_utc') IS NOT NULL EXEC sp_rename 'approval.approval_log.processed_at_utc','processed_at','COLUMN';
GO

-- approval.approval_snapshot / header
IF COL_LENGTH('approval.approval_snapshot','source_as_of_utc') IS NOT NULL EXEC sp_rename 'approval.approval_snapshot.source_as_of_utc','source_as_of','COLUMN';
IF COL_LENGTH('approval.approval_snapshot_header','captured_at_utc') IS NOT NULL EXEC sp_rename 'approval.approval_snapshot_header.captured_at_utc','captured_at','COLUMN';
GO

-- approval.scan_load_log
IF COL_LENGTH('approval.scan_load_log','started_at_utc')  IS NOT NULL EXEC sp_rename 'approval.scan_load_log.started_at_utc','started_at','COLUMN';
IF COL_LENGTH('approval.scan_load_log','finished_at_utc') IS NOT NULL EXEC sp_rename 'approval.scan_load_log.finished_at_utc','finished_at','COLUMN';
IF COL_LENGTH('approval.scan_load_log','source_as_of_utc') IS NOT NULL EXEC sp_rename 'approval.scan_load_log.source_as_of_utc','source_as_of','COLUMN';
GO

-- approval.source_registry / routing_rule
IF COL_LENGTH('approval.source_registry','updated_at_utc') IS NOT NULL EXEC sp_rename 'approval.source_registry.updated_at_utc','updated_at','COLUMN';
IF COL_LENGTH('approval.routing_rule','updated_at_utc')    IS NOT NULL EXEC sp_rename 'approval.routing_rule.updated_at_utc','updated_at','COLUMN';
GO

-- dbo.non_sap_target
IF COL_LENGTH('dbo.non_sap_target','loaded_at_utc')    IS NOT NULL EXEC sp_rename 'dbo.non_sap_target.loaded_at_utc','loaded_at','COLUMN';
IF COL_LENGTH('dbo.non_sap_target','source_as_of_utc') IS NOT NULL EXEC sp_rename 'dbo.non_sap_target.source_as_of_utc','source_as_of','COLUMN';
IF COL_LENGTH('dbo.non_sap_target','deleted_at_utc')   IS NOT NULL EXEC sp_rename 'dbo.non_sap_target.deleted_at_utc','deleted_at','COLUMN';
GO

-- dbo.hr_position_target (legacy)
IF COL_LENGTH('dbo.hr_position_target','loaded_at_utc')  IS NOT NULL EXEC sp_rename 'dbo.hr_position_target.loaded_at_utc','loaded_at','COLUMN';
IF COL_LENGTH('dbo.hr_position_target','deleted_at_utc') IS NOT NULL EXEC sp_rename 'dbo.hr_position_target.deleted_at_utc','deleted_at','COLUMN';
GO

-- dbo.ods_* (source tables)
IF COL_LENGTH('dbo.ods_hr_position','source_as_of_utc') IS NOT NULL EXEC sp_rename 'dbo.ods_hr_position.source_as_of_utc','source_as_of','COLUMN';
IF COL_LENGTH('dbo.ods_source_b','source_as_of_utc')    IS NOT NULL EXEC sp_rename 'dbo.ods_source_b.source_as_of_utc','source_as_of','COLUMN';
IF COL_LENGTH('dbo.ods_source_c','source_as_of_utc')    IS NOT NULL EXEC sp_rename 'dbo.ods_source_c.source_as_of_utc','source_as_of','COLUMN';
GO

-- ops.source_load_status
IF COL_LENGTH('ops.source_load_status','last_loaded_at_utc')  IS NOT NULL EXEC sp_rename 'ops.source_load_status.last_loaded_at_utc','last_loaded_at','COLUMN';
IF COL_LENGTH('ops.source_load_status','last_attempt_at_utc') IS NOT NULL EXEC sp_rename 'ops.source_load_status.last_attempt_at_utc','last_attempt_at','COLUMN';
IF COL_LENGTH('ops.source_load_status','source_as_of_utc')    IS NOT NULL EXEC sp_rename 'ops.source_load_status.source_as_of_utc','source_as_of','COLUMN';
GO

PRINT 'migrate_rename_time_columns applied: time columns no longer carry _utc suffix.';
GO
