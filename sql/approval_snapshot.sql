/* =============================================================================
   Snapshot ตอนส่งการ์ด (design_approval_snapshot.md ข้อ 3)
   -----------------------------------------------------------------------------
   เก็บ "ภาพเต็มของ (source, company) ณ เวลาส่งการ์ด" เพื่อให้ผู้อนุมัติเห็นชุดไหน
   merge ชุดนั้นเป๊ะ (ODS แก้หลังส่งไม่กระทบ).

   2 ตาราง:
   - approval.approval_snapshot_header : 1 แถวต่อ (cycle, source, company, card_version)
       เก็บ row_count (แยก "ว่างจริง row_count=0" ออกจาก "ไม่มีภาพ") + captured_at (anchor retention)
       + UQ กัน clone ซ้ำที่ชั้น DB
   - approval.approval_snapshot        : rows (7 canonical) FK -> header

   idempotent (IF OBJECT_ID / IF NOT EXISTS). ต่อจาก schema.sql + ops_freshness.sql.

   ⚠️ Prerequisite (design §9.1 / V8): clone ต้องรันใต้ SNAPSHOT isolation.
      ไฟล์นี้ "ไม่" ALTER DATABASE ให้อัตโนมัติ (เป็นงาน DBA + กระทบทั้ง DB).
      ท้ายไฟล์มี SELECT รายงานสถานะ RCSI/snapshot isolation ให้ตรวจก่อน deploy.
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- =============================================================================
-- 1) header — 1 แถวต่อ scope (cycle, source, company, card_version)
-- =============================================================================
IF OBJECT_ID(N'[approval].[approval_snapshot_header]', N'U') IS NULL
BEGIN
    CREATE TABLE [approval].[approval_snapshot_header] (
        snapshot_header_id BIGINT IDENTITY(1,1) NOT NULL,
        cycle_id        CHAR(7)        NOT NULL,     -- 'YYYY-MM'
        source_key      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        company_code    NVARCHAR(64)   COLLATE Latin1_General_100_CS_AS  NOT NULL,  -- = routing_value
        card_version    INT            NOT NULL,
        request_id      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        row_count       INT            NOT NULL,     -- จำนวนแถวในภาพ (0 = ว่างจริง ไม่ใช่ไม่มีภาพ)
        captured_at DATETIME2(3)   NOT NULL CONSTRAINT DF_snaph_captured DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())),
        CONSTRAINT PK_approval_snapshot_header PRIMARY KEY (snapshot_header_id),
        CONSTRAINT UQ_snaph_scope UNIQUE (cycle_id, source_key, company_code, card_version),
        CONSTRAINT CK_snaph_cycle CHECK (
            cycle_id LIKE '[0-9][0-9][0-9][0-9]-[01][0-9]'
            AND SUBSTRING(cycle_id, 6, 2) BETWEEN '01' AND '12'),
        CONSTRAINT CK_snaph_card_version CHECK (card_version >= 1),
        CONSTRAINT CK_snaph_row_count CHECK (row_count >= 0),
        -- กัน trailing space บน key (CS_AS pad space ตอนเทียบ — ใช้ DATALENGTH)
        CONSTRAINT CK_snaph_key_notrail CHECK (
            DATALENGTH(source_key) = DATALENGTH(RTRIM(source_key))
            AND DATALENGTH(company_code) = DATALENGTH(RTRIM(company_code))
            AND DATALENGTH(request_id) = DATALENGTH(RTRIM(request_id)))
    );
END
GO

-- =============================================================================
-- 2) rows — 7 canonical ต่อ business_key ในภาพ
-- =============================================================================
IF OBJECT_ID(N'[approval].[approval_snapshot]', N'U') IS NULL
BEGIN
    CREATE TABLE [approval].[approval_snapshot] (
        snapshot_id        BIGINT IDENTITY(1,1) NOT NULL,
        snapshot_header_id BIGINT      NOT NULL,     -- FK -> header
        -- key ของ scope (ซ้ำกับ header เพื่อให้ merge query seek ตรงโดยไม่ต้อง join)
        cycle_id        CHAR(7)        NOT NULL,
        source_key      NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        company_code    NVARCHAR(64)   COLLATE Latin1_General_100_CS_AS  NOT NULL,
        card_version    INT            NOT NULL,
        -- 7 canonical (ตรง contract design_unified_target ข้อ 2.1 — normalize แล้วตอน clone)
        business_key    NVARCHAR(128)  COLLATE Latin1_General_100_CS_AS  NOT NULL,
        record_name     NVARCHAR(256)  NULL,
        record_status   NVARCHAR(64)   NULL,
        effective_date  DATE           NULL,
        attributes_json NVARCHAR(MAX)  NULL,
        source_as_of DATETIME2(3)  NULL,
        CONSTRAINT PK_approval_snapshot PRIMARY KEY (snapshot_id),
        CONSTRAINT FK_snap_header FOREIGN KEY (snapshot_header_id)
            REFERENCES [approval].[approval_snapshot_header] (snapshot_header_id),
        CONSTRAINT CK_snap_attr_json CHECK (attributes_json IS NULL OR ISJSON(attributes_json)=1)
    );
END
GO

-- 1 business_key มีได้แถวเดียวต่อภาพ (DQ ซ้ำ key ที่ชั้น clone)
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UQ_snap_bk'
               AND object_id = OBJECT_ID(N'[approval].[approval_snapshot]'))
    CREATE UNIQUE INDEX UQ_snap_bk
        ON [approval].[approval_snapshot] (snapshot_header_id, business_key);
GO

-- merge หยิบทั้ง scope -> seek ด้วย key นำ (query ด้วย source/company/cycle/card_version)
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_snap_pick'
               AND object_id = OBJECT_ID(N'[approval].[approval_snapshot]'))
    CREATE INDEX IX_snap_pick
        ON [approval].[approval_snapshot] (source_key, company_code, cycle_id, card_version)
        INCLUDE (business_key);
GO

-- =============================================================================
-- 3) รายงานสถานะ snapshot isolation (ตรวจ V8 ก่อน deploy — ไม่ ALTER ให้อัตโนมัติ)
--    clone (snapshot_source.py) ต้องการ SNAPSHOT isolation หรือ RCSI เปิด
--    ถ้าทั้งคู่ OFF: ต้อง (DBA) ALTER DATABASE ... SET ALLOW_SNAPSHOT_ISOLATION ON; ก่อน
-- =============================================================================
SELECT
    DB_NAME() AS database_name,
    is_read_committed_snapshot_on AS rcsi_on,
    snapshot_isolation_state_desc AS snapshot_isolation_state
FROM sys.databases WHERE database_id = DB_ID();
GO

PRINT 'approval.approval_snapshot_header + approval.approval_snapshot ready (snapshot-on-send).';
GO
