/* =============================================================================
   LEGACY (เส้นทาง CANONICAL 7 คอลัมน์) — เก็บไว้ให้เทสต์เดิม (tests/*) เท่านั้น
   ตารางจริงของระบบตอนนี้คือ dbo.non_sap_target แบบ WIDE (sql/wide_non_sap.sql, docs/wide_layout.md)
   ชื่อชั้นนี้ลงท้าย _old7 เพื่อไม่ให้ชนกับตาราง WIDE (ชื่อ constraint ซ้ำกันไม่ได้ทั้ง schema)
   -----------------------------------------------------------------------------
   Unified Final Table (legacy): dbo.non_sap_target_old7 (design_unified_target.md ข้อ 3)
   -----------------------------------------------------------------------------
   รวมทุก source ไว้ตารางเดียว กันปนด้วย source_key ใน business key
   idempotent: รันซ้ำได้ (IF OBJECT_ID / IF NOT EXISTS)
   - FK source_key -> approval.source_registry (ทั้งคู่ CS_AS แล้ว)
   - UQ_non_sap_active: 1 (source, company, business_key) active ได้แถวเดียว
   - cycle_id CHAR(7) + CHECK YYYY-MM เดือน 01-12
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF OBJECT_ID(N'[dbo].[non_sap_target_old7]', N'U') IS NULL
BEGIN
    CREATE TABLE [dbo].[non_sap_target_old7] (
        row_sk          BIGINT IDENTITY(1,1) NOT NULL,
        -- business key (collation CS_AS ตรงกับ source_registry.source_key)
        source_key      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        company_code    NVARCHAR(64)   COLLATE Latin1_General_100_CS_AS  NOT NULL,
        business_key    NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        -- canonical data
        record_name     NVARCHAR(256)  NULL,
        record_status   NVARCHAR(64)   NULL,     -- ค่า raw (hash ที่ raw)
        effective_date  DATE           NULL,
        attributes_json NVARCHAR(MAX)  NULL,
        -- versioning + track delete
        row_hash        VARBINARY(32)  NOT NULL,
        valid_from      DATETIME2(3)   NOT NULL,  -- datetime2 (async merge ได้หลายครั้ง/วัน)
        valid_to        DATETIME2(3)   NULL,
        is_active       BIT            NOT NULL,
        row_state       NVARCHAR(16)   NOT NULL,  -- ACTIVE / DELETED
        -- lineage + freshness
        source_system   NVARCHAR(16)   NOT NULL CONSTRAINT DF_nst_ss DEFAULT ('NON_SAP'),
        cycle_id        CHAR(7)        NOT NULL,  -- 'YYYY-MM'
        request_id      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        load_batch_key  NVARCHAR(256)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        loaded_at   DATETIME2(3)   NOT NULL,
        source_as_of DATETIME2(3)  NULL,
        deleted_at  DATETIME2(3)   NULL,
        CONSTRAINT PK_non_sap_target_old7 PRIMARY KEY (row_sk),
        CONSTRAINT FK_nst_source FOREIGN KEY (source_key)
            REFERENCES [approval].[source_registry] (source_key),
        CONSTRAINT CK_nst_attr_json CHECK (attributes_json IS NULL OR ISJSON(attributes_json)=1),
        CONSTRAINT CK_nst_row_state CHECK (row_state IN ('ACTIVE','DELETED')),
        CONSTRAINT CK_nst_cycle CHECK (
            cycle_id LIKE '[0-9][0-9][0-9][0-9]-[01][0-9]'
            AND SUBSTRING(cycle_id, 6, 2) BETWEEN '01' AND '12')
    );
END
GO

-- หัวใจกันปน: 1 (source, company, business_key) active ได้แถวเดียว
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UQ_non_sap_active'
               AND object_id = OBJECT_ID(N'[dbo].[non_sap_target_old7]'))
    CREATE UNIQUE INDEX UQ_non_sap_active
        ON [dbo].[non_sap_target_old7] (source_key, company_code, business_key)
        WHERE is_active = 1;
GO

-- scope merge (filter source_key + company ทุกครั้ง)
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_non_sap_scope'
               AND object_id = OBJECT_ID(N'[dbo].[non_sap_target_old7]'))
    CREATE INDEX IX_non_sap_scope
        ON [dbo].[non_sap_target_old7] (source_key, company_code, is_active)
        INCLUDE (business_key, row_state, row_hash);
GO

-- lookup ตาม batch (Flow 5 compensation ค้นด้วย load_batch_key)
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_non_sap_batch'
               AND object_id = OBJECT_ID(N'[dbo].[non_sap_target_old7]'))
    CREATE INDEX IX_non_sap_batch
        ON [dbo].[non_sap_target_old7] (load_batch_key)
        INCLUDE (source_key, company_code, is_active, row_state);
GO

PRINT 'dbo.non_sap_target_old7 ready (unified final table).';
GO
