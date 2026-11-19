/* =============================================================================
   Target + migrate status + source multi-company (scan/load วันที่ 1)
   -----------------------------------------------------------------------------
   รันทั้งไฟล์ (idempotent). ต่อจาก schema.sql + seed_source_hr.sql
   - dbo.hr_position_target : ปลายทาง (versioned + track การลบ, ไม่เรียก SCD2)
   - migrate approval_status: เพิ่ม loaded_at / load_status
   - แก้ source dbo.hr_position: PK (company_code, position_id) + seed company 2000
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- =============================================================================
-- 1) migrate approval_status — เพิ่ม loaded_at / load_status
-- =============================================================================
IF COL_LENGTH(N'[approval].[approval_status]', N'loaded_at') IS NULL
    ALTER TABLE [approval].[approval_status] ADD loaded_at DATETIME2(3) NULL;
GO
IF COL_LENGTH(N'[approval].[approval_status]', N'load_status') IS NULL
    ALTER TABLE [approval].[approval_status] ADD load_status NVARCHAR(32) NULL;
GO
-- CHECK ค่า load_status (idempotent)
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_load_status'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_load_status
            CHECK (load_status IS NULL OR load_status IN
                   ('LOADED','FAILED','SKIPPED_EMPTY_SOURCE','SUPERSEDED','SKIPPED_OLDER_CYCLE'));
GO

-- =============================================================================
-- 2) แก้ source dbo.hr_position: PK -> (company_code, position_id)
--    (เดิม PK = position_id เดี่ยว) — ต้อง drop PK เก่า + สร้างใหม่
-- =============================================================================
IF EXISTS (SELECT 1 FROM sys.key_constraints
           WHERE name = N'PK_hr_position'
             AND parent_object_id = OBJECT_ID(N'[dbo].[hr_position]'))
    ALTER TABLE [dbo].[hr_position] DROP CONSTRAINT PK_hr_position;
GO
-- company_code เป็นส่วนของ PK ต้อง NOT NULL (เป็นอยู่แล้ว) + สร้าง PK composite
IF NOT EXISTS (SELECT 1 FROM sys.key_constraints
               WHERE name = N'PK_hr_position'
                 AND parent_object_id = OBJECT_ID(N'[dbo].[hr_position]'))
    ALTER TABLE [dbo].[hr_position]
        ADD CONSTRAINT PK_hr_position PRIMARY KEY (company_code, position_id);
GO
-- index ช่วย scan filter company
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_hr_position_company'
               AND object_id = OBJECT_ID(N'[dbo].[hr_position]'))
    CREATE INDEX IX_hr_position_company ON [dbo].[hr_position] (company_code);
GO

-- seed company 2000 (มี position_id ซ้ำกับ 1000 บางตัว -> เทส cross-company)
DELETE FROM [dbo].[hr_position] WHERE company_code = N'2000';
GO
INSERT INTO [dbo].[hr_position]
    (position_id, employee_name, company_code, employee_status, effective_date)
VALUES
    (N'P1001', N'Other-Co Person X', N'2000', N'Active',     '2025-05-01'),  -- position_id ซ้ำกับ 1000
    (N'P2001', N'Manee H.',          N'2000', N'Active',     '2024-06-10'),
    (N'P2002', N'Chai I.',           N'2000', N'New Joiner', '2027-01-02');
GO

-- =============================================================================
-- 3) target table dbo.hr_position_target (versioned + track การลบ)
-- =============================================================================
IF OBJECT_ID(N'[dbo].[hr_position_target]', N'U') IS NULL
BEGIN
    CREATE TABLE [dbo].[hr_position_target] (
        row_sk            BIGINT         IDENTITY(1,1) NOT NULL,
        company_code      NVARCHAR(64)   COLLATE Latin1_General_100_CS_AS  NOT NULL,
        position_id       NVARCHAR(64)   COLLATE Latin1_General_100_CS_AS  NOT NULL,
        employee_name     NVARCHAR(256)  NULL,
        employee_status   NVARCHAR(64)   NULL,
        effective_date    DATE           NULL,   -- วันธุรกิจจาก source
        row_hash          VARBINARY(32)  NOT NULL,
        valid_from        DATE           NOT NULL,   -- วันของรอบโหลด (cycle-01)
        valid_to          DATE           NULL,
        is_active         BIT            NOT NULL,
        row_state         NVARCHAR(16)   NOT NULL,   -- ACTIVE / DELETED
        cycle_id          NVARCHAR(64)   NOT NULL,
        request_id        NVARCHAR(128)  NOT NULL,
        load_batch_key    NVARCHAR(256)  NOT NULL,
        loaded_at     DATETIME2(3)   NOT NULL CONSTRAINT DF_tgt_loaded_at DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())),
        deleted_at    DATETIME2(3)   NULL,
        CONSTRAINT PK_hr_position_target PRIMARY KEY (row_sk),
        CONSTRAINT CK_tgt_row_state CHECK (row_state IN ('ACTIVE','DELETED'))
    );
END
GO

-- unique filtered index: 1 (company, position) มีแถว is_active=1 ได้แถวเดียว
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UQ_target_active'
               AND object_id = OBJECT_ID(N'[dbo].[hr_position_target]'))
    CREATE UNIQUE INDEX UQ_target_active
        ON [dbo].[hr_position_target] (company_code, position_id)
        WHERE is_active = 1;
GO

-- index ช่วย lookup active ต่อ company (scan ใช้)
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_target_company_active'
               AND object_id = OBJECT_ID(N'[dbo].[hr_position_target]'))
    CREATE INDEX IX_target_company_active
        ON [dbo].[hr_position_target] (company_code, is_active)
        INCLUDE (position_id, row_state, row_hash);
GO

-- =============================================================================
-- 5) scan_load_log — audit การ scan/load (merge) วันที่ 1 (idempotent)
--    1 แถว = 1 company ที่ scan_load ประมวลผล 1 รอบ
--    บันทึก: โหลดอะไร (insert/update/delete/nochange), ผลเป็นอะไร, เวลา, error
--    run_id = uuid ต่อการเรียก scan_load() 1 ครั้ง -> group ทุก company ในรอบเดียว
-- =============================================================================
IF OBJECT_ID(N'[approval].[scan_load_log]', N'U') IS NULL
BEGIN
    CREATE TABLE [approval].[scan_load_log] (
        log_id          BIGINT         IDENTITY(1,1) NOT NULL,
        run_id          NVARCHAR(64)    NOT NULL,   -- uuid ต่อ 1 รอบ scan_load()
        cycle_id        NVARCHAR(64)    NOT NULL,
        request_id      NVARCHAR(128)   NOT NULL,
        company_code    NVARCHAR(64)    NULL,
        result          NVARCHAR(32)    NOT NULL,   -- LOADED / SKIPPED_EMPTY_SOURCE / FAILED_* / NO_CONFIG / BAD_CONFIG / DRY_RUN (unified เพิ่ม REJECTED_OLDER_CYCLE/FAILED_DQ/CLOSED ผ่าน migrate)
        source_count    INT             NULL,       -- จำนวนแถวใน source (company นี้)
        active_before   INT             NULL,       -- active ใน target ก่อนโหลด
        inserted_count  INT             NOT NULL CONSTRAINT DF_sll_ins DEFAULT (0),
        updated_count   INT             NOT NULL CONSTRAINT DF_sll_upd DEFAULT (0),
        deleted_count   INT             NOT NULL CONSTRAINT DF_sll_del DEFAULT (0),
        nochange_count  INT             NOT NULL CONSTRAINT DF_sll_noc DEFAULT (0),
        dry_run         BIT             NOT NULL CONSTRAINT DF_sll_dry DEFAULT (0),
        error_message   NVARCHAR(2000)  NULL,
        started_at  DATETIME2(3)    NOT NULL,
        finished_at DATETIME2(3)    NOT NULL CONSTRAINT DF_sll_fin DEFAULT (DATEADD(HOUR,7,SYSUTCDATETIME())),
        CONSTRAINT PK_scan_load_log PRIMARY KEY (log_id)
    );
END
GO
-- index: ค้น log ตามรอบ (cycle) หรือตาม batch
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_scan_load_log_cycle'
               AND object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    CREATE INDEX IX_scan_load_log_cycle
        ON [approval].[scan_load_log] (cycle_id, finished_at)
        INCLUDE (request_id, company_code, result,
                 inserted_count, updated_count, deleted_count);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_scan_load_log_run'
               AND object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    CREATE INDEX IX_scan_load_log_run
        ON [approval].[scan_load_log] (run_id);
GO

-- CHECK ค่า result ของ scan_load_log (idempotent)
--  - FAILED_* เขียนเป็น 'FAILED[_]%' เพราะ '_' ใน LIKE เป็น wildcard ต้อง escape ด้วย [_]
--  - SNAPSHOT* = ผลของ snapshot.py (SNAPSHOT / SNAPSHOT_SKIPPED / SNAPSHOT_BLOCKED / SNAPSHOT_FAILED)
--  ⚠️ ADD CONSTRAINT จะ validate แถวเดิมทั้งหมด — ก่อนรันจริงบน DB ที่มีข้อมูล
--     ให้เช็ก: SELECT DISTINCT result FROM approval.scan_load_log;
--     ว่าไม่มีค่าหลุดจากรายการด้านล่าง (ถ้ามี ต้องแก้/ลบก่อน ไม่งั้น ADD จะ fail)
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_scan_load_log_result'
                 AND parent_object_id = OBJECT_ID(N'[approval].[scan_load_log]'))
    ALTER TABLE [approval].[scan_load_log]
        ADD CONSTRAINT CK_scan_load_log_result CHECK (
            result IN ('LOADED','SKIPPED_EMPTY_SOURCE','NO_CONFIG',
                       'BAD_CONFIG','DRY_RUN',
                       'SNAPSHOT','SNAPSHOT_SKIPPED','SNAPSHOT_BLOCKED','SNAPSHOT_FAILED')
            OR result LIKE 'FAILED[_]%'
        );
GO

PRINT 'target + migrate status + source multi-company + scan_load_log + result CHECK ready.';
GO
