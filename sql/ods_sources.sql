/* =============================================================================
   ODS sources (canonical) — แทน src.v_* view (design ปรับ: ทุก source โครงเหมือนกัน)
   -----------------------------------------------------------------------------
   บริบทจริง: source ทุกตัวเป็นข้อมูล HR จากหลายที่ (หลายระบบต้นทาง) แต่ถูกรวม/
   standardize ไว้ใน ODS แล้ว — "คนละตาราง แต่โครงเหมือนกันทุกตาราง" (canonical).
   ดังนั้นไม่ต้องมี view แปลง: unified_load ชี้ src_view ไปที่ตาราง ODS ตรง ๆ ได้เลย
   (sys.dm_exec_describe_first_result_set + SELECT * FROM <table> ใช้กับ table ได้
    เหมือน view — contract check ยังทำงาน เช็กว่าตารางมี canonical 7 คอลัมน์).

   canonical 7 คอลัมน์ (ชื่อ+ชนิดตรงกับ non_sap_target / contract check):
     company_code NVARCHAR(64), business_key NVARCHAR(128), record_name NVARCHAR(256),
     record_status NVARCHAR(64), effective_date DATE, attributes_json NVARCHAR(MAX),
     source_as_of DATETIME2(3)

   POC มี source ตัวอย่าง 3 ตาราง (โครงเดียวกันเป๊ะ):
     dbo.ods_hr_position  -> source_key HR_POSITION (ย้ายจาก src.v_HR_POSITION)
     dbo.ods_source_b     -> ใช้ในเทสต์ (แทน source_b_raw + v_SOURCE_B)
     dbo.ods_source_c     -> ใช้ในเทสต์ (แทน source_c_raw + v_SOURCE_C)

   idempotent. ลบ src.v_* + schema src ท้ายไฟล์ (เลิกใช้แล้ว)
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- -----------------------------------------------------------------------------
-- template ตาราง ODS canonical — ทุก source หน้าตาเหมือนกันเป๊ะ
--   PK (company_code, business_key) = 1 record ต่อ (บริษัท, business key)
-- -----------------------------------------------------------------------------
IF OBJECT_ID(N'[dbo].[ods_hr_position]', N'U') IS NULL
BEGIN
    CREATE TABLE [dbo].[ods_hr_position] (
        company_code     NVARCHAR(64)   NOT NULL,
        business_key     NVARCHAR(128)  NOT NULL,
        record_name      NVARCHAR(256)  NULL,
        record_status    NVARCHAR(64)   NULL,
        effective_date   DATE           NULL,
        attributes_json  NVARCHAR(MAX)  NULL,
        source_as_of DATETIME2(3)   NULL,
        CONSTRAINT PK_ods_hr_position PRIMARY KEY (company_code, business_key)
    );
END
GO
IF OBJECT_ID(N'[dbo].[ods_source_b]', N'U') IS NULL
BEGIN
    CREATE TABLE [dbo].[ods_source_b] (
        company_code     NVARCHAR(64)   NOT NULL,
        business_key     NVARCHAR(128)  NOT NULL,
        record_name      NVARCHAR(256)  NULL,
        record_status    NVARCHAR(64)   NULL,
        effective_date   DATE           NULL,
        attributes_json  NVARCHAR(MAX)  NULL,
        source_as_of DATETIME2(3)   NULL,
        CONSTRAINT PK_ods_source_b PRIMARY KEY (company_code, business_key)
    );
END
GO
IF OBJECT_ID(N'[dbo].[ods_source_c]', N'U') IS NULL
BEGIN
    CREATE TABLE [dbo].[ods_source_c] (
        company_code     NVARCHAR(64)   NOT NULL,
        business_key     NVARCHAR(128)  NOT NULL,
        record_name      NVARCHAR(256)  NULL,
        record_status    NVARCHAR(64)   NULL,
        effective_date   DATE           NULL,
        attributes_json  NVARCHAR(MAX)  NULL,
        source_as_of DATETIME2(3)   NULL,
        CONSTRAINT PK_ods_source_c PRIMARY KEY (company_code, business_key)
    );
END
GO

-- attributes_json ต้องเป็น JSON valid (กันข้อมูลเสีย) — CHECK ต่อตาราง
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_ods_hr_position_json')
    ALTER TABLE [dbo].[ods_hr_position] ADD CONSTRAINT CK_ods_hr_position_json
        CHECK (attributes_json IS NULL OR ISJSON(attributes_json) = 1);
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_ods_source_b_json')
    ALTER TABLE [dbo].[ods_source_b] ADD CONSTRAINT CK_ods_source_b_json
        CHECK (attributes_json IS NULL OR ISJSON(attributes_json) = 1);
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_ods_source_c_json')
    ALTER TABLE [dbo].[ods_source_c] ADD CONSTRAINT CK_ods_source_c_json
        CHECK (attributes_json IS NULL OR ISJSON(attributes_json) = 1);
GO

-- -----------------------------------------------------------------------------
-- repoint HR_POSITION: src_view -> dbo.ods_hr_position (เลิกใช้ src.v_HR_POSITION)
--   + backfill ข้อมูล HR จาก dbo.hr_position (ถ้ามี) ให้เป็น canonical
-- -----------------------------------------------------------------------------
UPDATE [approval].[source_registry]
   SET src_view = 'dbo.ods_hr_position'
 WHERE source_key = 'HR_POSITION';
GO
-- backfill จาก hr_position เดิม (POC demo data) -> ods_hr_position canonical
IF OBJECT_ID(N'[dbo].[hr_position]', N'U') IS NOT NULL
BEGIN
    MERGE [dbo].[ods_hr_position] AS t
    USING (
        SELECT
            CAST(company_code AS NVARCHAR(64))                   AS company_code,
            CAST(position_id  AS NVARCHAR(128))                  AS business_key,
            CAST(LTRIM(RTRIM(employee_name))   AS NVARCHAR(256)) AS record_name,
            CAST(LTRIM(RTRIM(employee_status)) AS NVARCHAR(64))  AS record_status,
            CAST(effective_date AS DATE)                         AS effective_date,
            CAST(NULL AS NVARCHAR(MAX))                          AS attributes_json,
            CAST(NULL AS DATETIME2(3))                           AS source_as_of
        FROM [dbo].[hr_position]
    ) AS s
    ON t.company_code = s.company_code AND t.business_key = s.business_key
    WHEN MATCHED THEN UPDATE SET
        t.record_name = s.record_name, t.record_status = s.record_status,
        t.effective_date = s.effective_date
    WHEN NOT MATCHED THEN INSERT
        (company_code, business_key, record_name, record_status, effective_date,
         attributes_json, source_as_of)
        VALUES (s.company_code, s.business_key, s.record_name, s.record_status,
                s.effective_date, s.attributes_json, s.source_as_of);
END
GO

-- -----------------------------------------------------------------------------
-- ลบ src.v_* views + schema src (เลิกใช้ — ไม่มี view แปลงแล้ว)
--   รวมถึงตารางดิบ demo เดิม source_b_raw / source_c_raw (แทนด้วย ods_source_b/c)
-- -----------------------------------------------------------------------------
IF OBJECT_ID(N'[src].[v_HR_POSITION]', N'V') IS NOT NULL DROP VIEW [src].[v_HR_POSITION];
GO
IF OBJECT_ID(N'[src].[v_SOURCE_B]', N'V') IS NOT NULL DROP VIEW [src].[v_SOURCE_B];
GO
IF OBJECT_ID(N'[src].[v_SOURCE_C]', N'V') IS NOT NULL DROP VIEW [src].[v_SOURCE_C];
GO
IF EXISTS (SELECT 1 FROM sys.schemas WHERE name = N'src')
    EXEC(N'DROP SCHEMA [src]');
GO
IF OBJECT_ID(N'[dbo].[source_b_raw]', N'U') IS NOT NULL DROP TABLE [dbo].[source_b_raw];
GO
IF OBJECT_ID(N'[dbo].[source_c_raw]', N'U') IS NOT NULL DROP TABLE [dbo].[source_c_raw];
GO

PRINT 'ODS canonical sources ready (ods_hr_position / ods_source_b / ods_source_c); src.v_* dropped.';
GO
