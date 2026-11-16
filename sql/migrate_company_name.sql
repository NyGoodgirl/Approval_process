/* =============================================================================
   Migration: company_name / company_short_name ใน approval.routing_rule
   -----------------------------------------------------------------------------
   routing_value = company code -> เก็บชื่อบริษัทไว้ข้างกัน เพื่อให้ status/report
   JOIN ไปแสดงได้ (ไม่ต้องเขียนลง approval_status ซ้ำทุกแถว)
   รันซ้ำได้ (idempotent)
   ============================================================================= */

IF COL_LENGTH(N'[approval].[routing_rule]', N'company_name') IS NULL
    ALTER TABLE [approval].[routing_rule] ADD company_name NVARCHAR(256) NULL;
GO

IF COL_LENGTH(N'[approval].[routing_rule]', N'company_short_name') IS NULL
    ALTER TABLE [approval].[routing_rule] ADD company_short_name NVARCHAR(128) NULL;
GO

PRINT 'routing_rule(+company_name, +company_short_name) ready.';
GO

-- เก็บชื่อบริษัทไว้ที่ approval_status ด้วย (ให้เห็นตรงในตาราง / Power BI)
-- ค่าถูกเติมตอนส่งการ์ด (approval_store._stamp_company_name)
IF COL_LENGTH(N'[approval].[approval_status]', N'company_name') IS NULL
    ALTER TABLE [approval].[approval_status] ADD company_name NVARCHAR(256) NULL;
GO

-- backfill แถวเดิมจาก routing_rule
UPDATE s SET s.company_name = r.company_name
FROM [approval].[approval_status] s
JOIN [approval].[routing_rule] r
  ON r.source_key = s.source_key AND r.routing_value = s.routing_value
WHERE s.company_name IS NULL OR s.company_name <> r.company_name;
GO

-- source_system ต่อบริษัท (SAP / NON_SAP) เก็บที่ routing_rule
-- ตอนส่งการ์ดจะถูกคัดลอกไป approval_status.source_system
-- (NULL = ใช้ค่าจาก source_registry.source_system)
IF COL_LENGTH(N'[approval].[routing_rule]', N'source_system') IS NULL
    ALTER TABLE [approval].[routing_rule] ADD source_system NVARCHAR(16) NULL;
GO

IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_routing_rule_source_system'
                 AND parent_object_id = OBJECT_ID(N'[approval].[routing_rule]'))
    ALTER TABLE [approval].[routing_rule]
        ADD CONSTRAINT CK_routing_rule_source_system
            CHECK (source_system IS NULL OR source_system IN ('NON_SAP','SAP'));
GO

-- backfill approval_status.source_system จาก routing_rule
UPDATE s SET s.source_system = r.source_system
FROM [approval].[approval_status] s
JOIN [approval].[routing_rule] r
  ON r.source_key = s.source_key AND r.routing_value = s.routing_value
WHERE r.source_system IS NOT NULL AND s.source_system <> r.source_system;
GO
