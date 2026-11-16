/* =============================================================================
   Migration: deprecate + DROP applied_scd2_keys จาก approval.approval_status
   -----------------------------------------------------------------------------
   applied_scd2_keys เป็นมรดกจากระบบ Databricks เดิม (เก็บ JSON array ของ load key).
   ระบบ Azure SQL ปัจจุบันใช้ load_batch_key (คอลัมน์แยก) เป็นตัวเชื่อม status -> target
   สำหรับ cancel case B แทนแล้ว — applied_scd2_keys ไม่มี logic พึ่งพาอีกต่อไป.

   ขั้นตอน (idempotent):
     1) drop CHECK constraint CK_approval_status_applied_scd2_json (ถ้ามี)
     2) drop column applied_scd2_keys (ถ้ายังมี)
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- 1) drop CHECK constraint ก่อน (ต้องเอาออกก่อน drop column)
IF EXISTS (SELECT 1 FROM sys.check_constraints
           WHERE name = N'CK_approval_status_applied_scd2_json'
             AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        DROP CONSTRAINT CK_approval_status_applied_scd2_json;
GO

-- 2) drop column (เผื่อมี default/constraint อื่นผูกอยู่ ให้ drop ออกก่อนแบบ dynamic)
IF COL_LENGTH(N'[approval].[approval_status]', N'applied_scd2_keys') IS NOT NULL
BEGIN
    DECLARE @df sysname;
    SELECT @df = dc.name
    FROM sys.default_constraints dc
    JOIN sys.columns c ON c.object_id = dc.parent_object_id AND c.column_id = dc.parent_column_id
    WHERE dc.parent_object_id = OBJECT_ID(N'[approval].[approval_status]')
      AND c.name = N'applied_scd2_keys';
    IF @df IS NOT NULL
        EXEC(N'ALTER TABLE [approval].[approval_status] DROP CONSTRAINT ' + @df);

    ALTER TABLE [approval].[approval_status] DROP COLUMN applied_scd2_keys;
    PRINT 'dropped column applied_scd2_keys';
END
ELSE
    PRINT 'applied_scd2_keys already dropped (no-op)';
GO
