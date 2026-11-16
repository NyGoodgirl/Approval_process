/* =============================================================================
   Unified Final Table (SAP): dbo.sap_target
   -----------------------------------------------------------------------------
   โครงเดียวกับ dbo.non_sap_target ทุกอย่าง (ดู sql/non_sap_target.sql) ต่างกันแค่
   เป็นปลายทางของบริษัทที่ routing_rule.source_system = 'SAP' เพื่อแยก SAP กับ
   NON_SAP ไม่ให้ปนกันในตารางเดียว
   - merge เลือกตารางจาก source_system ของบริษัท (src/target_systems.py)
   - snapshot รายเดือนแยกเป็น SAP_<yyyyMM> (ฝั่ง NON_SAP คือ NON_SAP_<yyyyMM>)
   idempotent: รันซ้ำได้ (IF OBJECT_ID / IF NOT EXISTS)
   ============================================================================= */
SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO
IF OBJECT_ID(N'[dbo].[sap_target]', N'U') IS NULL
BEGIN
    CREATE TABLE [dbo].[sap_target] (
        row_sk          BIGINT IDENTITY(1,1) NOT NULL,
        source_key      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        company_code    NVARCHAR(64)   COLLATE Latin1_General_100_CS_AS  NOT NULL,
        business_key    NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        record_name     NVARCHAR(256)  NULL,
        record_status   NVARCHAR(64)   NULL,
        effective_date  DATE           NULL,
        attributes_json NVARCHAR(MAX)  NULL,
        row_hash        VARBINARY(32)  NOT NULL,
        valid_from      DATETIME2(3)   NOT NULL,
        valid_to        DATETIME2(3)   NULL,
        is_active       BIT            NOT NULL,
        row_state       NVARCHAR(16)   NOT NULL,  -- ACTIVE / DELETED
        source_system   NVARCHAR(16)   NOT NULL CONSTRAINT DF_sat_ss DEFAULT ('SAP'),
        cycle_id        CHAR(7)        NOT NULL,  -- 'YYYY-MM'
        request_id      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        load_batch_key  NVARCHAR(256)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        loaded_at   DATETIME2(3)   NOT NULL,
        source_as_of DATETIME2(3)  NULL,
        deleted_at  DATETIME2(3)   NULL,
        CONSTRAINT PK_sap_target PRIMARY KEY (row_sk),
        CONSTRAINT FK_sat_source FOREIGN KEY (source_key)
            REFERENCES [approval].[source_registry] (source_key),
        CONSTRAINT CK_sat_attr_json CHECK (attributes_json IS NULL OR ISJSON(attributes_json)=1),
        CONSTRAINT CK_sat_row_state CHECK (row_state IN ('ACTIVE','DELETED')),
        CONSTRAINT CK_sat_system CHECK (source_system = 'SAP'),
        CONSTRAINT CK_sat_cycle CHECK (
            cycle_id LIKE '[0-9][0-9][0-9][0-9]-[01][0-9]'
            AND SUBSTRING(cycle_id, 6, 2) BETWEEN '01' AND '12')
    );
END
GO
-- 1 (source, company, business_key) active ได้แถวเดียว
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UQ_sap_active'
               AND object_id = OBJECT_ID(N'[dbo].[sap_target]'))
    CREATE UNIQUE INDEX UQ_sap_active
        ON [dbo].[sap_target] (source_key, company_code, business_key)
        WHERE is_active = 1;
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_sap_scope'
               AND object_id = OBJECT_ID(N'[dbo].[sap_target]'))
    CREATE INDEX IX_sap_scope
        ON [dbo].[sap_target] (source_key, company_code, is_active)
        INCLUDE (business_key, row_state, row_hash);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_sap_batch'
               AND object_id = OBJECT_ID(N'[dbo].[sap_target]'))
    CREATE INDEX IX_sap_batch
        ON [dbo].[sap_target] (load_batch_key)
        INCLUDE (source_key, company_code, is_active, row_state);
GO
PRINT 'dbo.sap_target ready (SAP final table).';
GO
