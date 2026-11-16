/* =============================================================================
   Migration: approval.routing_rule_history  (ประวัติการเปลี่ยน owner/admin)
   -----------------------------------------------------------------------------
   sync_routing_from_sharepoint.py เขียนแถวลงตารางนี้ทุกครั้งที่ routing_rule
   ถูกเพิ่ม/แก้/ปิด เพื่อตอบได้ว่า "ใครเปลี่ยน owner/admin ของบริษัทนี้ เมื่อไร"
   append-only (ไม่ UPDATE/DELETE). รันซ้ำได้ (idempotent)
   ============================================================================= */

IF OBJECT_ID(N'[approval].[routing_rule_history]', N'U') IS NULL
BEGIN
    CREATE TABLE [approval].[routing_rule_history] (
        history_id        BIGINT IDENTITY(1,1) NOT NULL,
        source_key        NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS NOT NULL,
        routing_value     NVARCHAR(256)  COLLATE Latin1_General_100_CS_AS NOT NULL,
        change_type       NVARCHAR(16)   NOT NULL,   -- INSERT / UPDATE / DEACTIVATE
        old_approver_upn  NVARCHAR(256)  NULL,
        new_approver_upn  NVARCHAR(256)  NULL,
        old_admin_upn     NVARCHAR(256)  NULL,
        new_admin_upn     NVARCHAR(256)  NULL,
        old_active        BIT            NULL,
        new_active        BIT            NULL,
        changed_by        NVARCHAR(256)  NULL,       -- SharePoint "Modified By" ของแถวใน List
        sp_item_id        NVARCHAR(32)   NULL,       -- id ของแถวใน SharePoint List
        synced_at         DATETIME2(3)   NOT NULL
            CONSTRAINT DF_rrh_synced_at DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())),
        CONSTRAINT PK_routing_rule_history PRIMARY KEY (history_id),
        CONSTRAINT CK_rrh_change_type CHECK (change_type IN ('INSERT','UPDATE','DEACTIVATE'))
    );
    CREATE INDEX IX_rrh_scope
        ON [approval].[routing_rule_history] (source_key, routing_value, synced_at DESC);
END
GO

PRINT 'routing_rule_history ready.';
GO
