/* =============================================================================
   Migration: ลบคอลัมน์ approval.approval_status.escalated_at
   -----------------------------------------------------------------------------
   เหตุผล: escalate เลิกใช้แล้ว (การ์ดทุกใบส่งถึง owner และ admin พร้อมกัน) ไม่มีโค้ดอ่านหรือเขียนคอลัมน์นี้
   และลบ src/escalate_to_admin.py ที่เป็นตัวเดียวที่เคยเขียนค่าออกแล้ว
   ก่อนรัน: สำรองค่าเดิมที่ไม่ว่างไว้ เช่น
     SELECT cycle_id, request_id, card_version, status, escalated_at
     FROM approval.approval_status WHERE escalated_at IS NOT NULL;
   idempotent: รันซ้ำได้ (ไม่ทำอะไรถ้าไม่มีคอลัมน์แล้ว)
   ============================================================================= */
SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO
IF COL_LENGTH(N'[approval].[approval_status]', N'escalated_at') IS NOT NULL
BEGIN
    -- default constraint (ถ้ามี) ต้องถอนก่อน ไม่งั้น DROP COLUMN ล้ม
    DECLARE @df sysname;
    SELECT @df = dc.name
    FROM sys.default_constraints dc
    JOIN sys.columns c ON c.object_id = dc.parent_object_id AND c.column_id = dc.parent_column_id
    WHERE dc.parent_object_id = OBJECT_ID(N'[approval].[approval_status]') AND c.name = N'escalated_at';
    IF @df IS NOT NULL
    BEGIN
        DECLARE @sql nvarchar(400) = N'ALTER TABLE [approval].[approval_status] DROP CONSTRAINT ' + QUOTENAME(@df);
        EXEC(@sql);
    END
    ALTER TABLE [approval].[approval_status] DROP COLUMN escalated_at;
    PRINT 'dropped approval.approval_status.escalated_at';
END
ELSE
    PRINT 'approval.approval_status.escalated_at not present - nothing to do';
GO
