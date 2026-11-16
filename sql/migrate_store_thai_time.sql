-- =============================================================================
-- migrate: เปลี่ยนให้ DB เก็บ "เวลาไทย (ICT = UTC+7)" แทน UTC
--   - เปลี่ยน DEFAULT constraint ของคอลัมน์เวลา จาก SYSUTCDATETIME()
--     เป็น DATEADD(HOUR,7,SYSUTCDATETIME()) ให้ default ที่ fire ตอน INSERT
--     (ไม่ระบุค่า) เป็นเวลาไทยด้วย
--   - ชื่อคอลัมน์ยังเป็น *_utc (เฟสนี้ไม่ rename) แต่ค่าข้างในเป็น ICT
--
-- หมายเหตุ: ค่าส่วนใหญ่ถูก set จากโค้ด (Python ICT / SQL DATEADD+7) อยู่แล้ว;
--   migration นี้คุม "ส่วนที่พึ่ง DEFAULT" ให้ตรงกัน. idempotent: drop ถ้ามี แล้ว add.
--
-- ⚠️ POC: ข้อมูลเก่าที่เป็น UTC ควรล้างทิ้งก่อน (ดู sandbox/_wipe_for_thai_time.py)
--   เพราะปนค่า UTC กับ ICT ในคอลัมน์เดียวไม่ได้.
-- =============================================================================
SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- helper pattern: ถ้ามี default constraint เดิม -> drop แล้ว add ใหม่เป็น ICT
-- (ทำทีละตัว ชื่อ constraint ตาม DDL เดิม)

-- approval_status.updated_at_utc
IF EXISTS (SELECT 1 FROM sys.default_constraints WHERE name='DF_status_updated_at')
    ALTER TABLE [approval].[approval_status] DROP CONSTRAINT DF_status_updated_at;
GO
ALTER TABLE [approval].[approval_status]
    ADD CONSTRAINT DF_status_updated_at DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())) FOR updated_at_utc;
GO

-- approval_log.received_at_utc
IF EXISTS (SELECT 1 FROM sys.default_constraints WHERE name='DF_log_received_at')
    ALTER TABLE [approval].[approval_log] DROP CONSTRAINT DF_log_received_at;
GO
ALTER TABLE [approval].[approval_log]
    ADD CONSTRAINT DF_log_received_at DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())) FOR received_at_utc;
GO

-- source_registry.updated_at_utc
IF EXISTS (SELECT 1 FROM sys.default_constraints WHERE name='DF_reg_updated_at')
    ALTER TABLE [approval].[source_registry] DROP CONSTRAINT DF_reg_updated_at;
GO
ALTER TABLE [approval].[source_registry]
    ADD CONSTRAINT DF_reg_updated_at DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())) FOR updated_at_utc;
GO

-- routing_rule.updated_at_utc
IF EXISTS (SELECT 1 FROM sys.default_constraints WHERE name='DF_rule_updated_at')
    ALTER TABLE [approval].[routing_rule] DROP CONSTRAINT DF_rule_updated_at;
GO
ALTER TABLE [approval].[routing_rule]
    ADD CONSTRAINT DF_rule_updated_at DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())) FOR updated_at_utc;
GO

-- approval_snapshot_header.captured_at_utc
IF EXISTS (SELECT 1 FROM sys.default_constraints WHERE name='DF_snaph_captured')
    ALTER TABLE [approval].[approval_snapshot_header] DROP CONSTRAINT DF_snaph_captured;
GO
ALTER TABLE [approval].[approval_snapshot_header]
    ADD CONSTRAINT DF_snaph_captured DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())) FOR captured_at_utc;
GO

-- hr_position_target.loaded_at_utc (legacy target)
IF EXISTS (SELECT 1 FROM sys.default_constraints WHERE name='DF_tgt_loaded_at')
BEGIN
    ALTER TABLE [dbo].[hr_position_target] DROP CONSTRAINT DF_tgt_loaded_at;
    ALTER TABLE [dbo].[hr_position_target]
        ADD CONSTRAINT DF_tgt_loaded_at DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())) FOR loaded_at_utc;
END
GO

-- scan_load_log.finished_at_utc
IF EXISTS (SELECT 1 FROM sys.default_constraints WHERE name='DF_sll_fin')
BEGIN
    ALTER TABLE [approval].[scan_load_log] DROP CONSTRAINT DF_sll_fin;
    ALTER TABLE [approval].[scan_load_log]
        ADD CONSTRAINT DF_sll_fin DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())) FOR finished_at_utc;
END
GO

PRINT 'migrate_store_thai_time applied: time DEFAULTs now store Thai (ICT) time.';
GO
