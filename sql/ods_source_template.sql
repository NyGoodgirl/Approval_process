/* =============================================================================
   TEMPLATE (LEGACY, แบบ CANONICAL 7 คอลัมน์): เพิ่ม source ใหม่เข้า unified (dbo.non_sap_target_old7)
   source ที่ใช้งานจริงตอนนี้เป็นแบบ WIDE — ใช้ scripts/register_wide_source.py (ดู docs/wide_layout.md)
   -----------------------------------------------------------------------------
   บริบท: ทุก source เป็นข้อมูลโครงเดียวกัน (canonical) อยู่ใน ODS แล้ว — คนละตาราง
   แต่หน้าตาเหมือนกันเป๊ะ. ดังนั้น "ไม่ต้องสร้าง view" — แค่ชี้ src_view ไปที่ตาราง ODS ตรง ๆ.

   การเพิ่ม source จริงใน prod = 2 ขั้น (ไม่แตะโค้ด Python):
     1) มีตาราง ODS canonical ของ source นั้น (ปกติทีม ODS ทำให้แล้ว — โครงตามด้านล่าง)
     2) ลงทะเบียน source_registry (src_view ชี้ตาราง ODS) + routing_rule (ต่อ company)

   ★ ตาราง ODS ต้องมี canonical 7 คอลัมน์ (ชื่อ+ชนิดตรงเป๊ะ — unified ทำ contract check):
     company_code      NVARCHAR(64)    -- routing (รหัสบริษัท) = จับคู่ routing_rule
     business_key      NVARCHAR(128)   -- รหัส record จริง (unique ต่อ company)
     record_name       NVARCHAR(256)   -- ชื่อ/คำอธิบายหลัก
     record_status     NVARCHAR(64)    -- สถานะค่าดิบ
     effective_date    DATE            -- วันที่มีผล
     attributes_json   NVARCHAR(MAX)   -- field พิเศษเป็น JSON (ISJSON) — ไม่มีก็ใส่ NULL
     source_as_of  DATETIME2(3)    -- ข้อมูล source สด ณ เวลาไหน (NULL ได้)

   ถ้าตาราง ODS จริงมีคอลัมน์ "เกิน" 7 ตัวนี้ = ผ่าน (contract check เตือนเป็น warning
   ให้ยกคอลัมน์เกินเข้า attributes_json ถ้าอยากเก็บ). ถ้า "ขาด" หรือชนิดไม่ตรง = BAD_CONFIG.

   idempotent
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

/* -----------------------------------------------------------------------------
   (ถ้ายังไม่มีตาราง ODS) สร้างตาราง canonical ของ source ใหม่ — แทน SOURCE_X
   prod: ข้ามขั้นนี้ถ้าทีม ODS มีตารางให้แล้ว ชี้ src_view ไปที่ตารางนั้นได้เลย
----------------------------------------------------------------------------- */
-- IF OBJECT_ID(N'[dbo].[ods_source_x]', N'U') IS NULL
-- CREATE TABLE [dbo].[ods_source_x] (
--     company_code     NVARCHAR(64)   NOT NULL,
--     business_key     NVARCHAR(128)  NOT NULL,
--     record_name      NVARCHAR(256)  NULL,
--     record_status    NVARCHAR(64)   NULL,
--     effective_date   DATE           NULL,
--     attributes_json  NVARCHAR(MAX)  NULL,
--     source_as_of DATETIME2(3)   NULL,
--     CONSTRAINT PK_ods_source_x PRIMARY KEY (company_code, business_key),
--     CONSTRAINT CK_ods_source_x_json CHECK (attributes_json IS NULL OR ISJSON(attributes_json)=1)
-- );
-- GO

/* -----------------------------------------------------------------------------
   ลงทะเบียน source ใหม่ (แทน SOURCE_X + company จริง)
   src_view = ชื่อตาราง ODS ตรง ๆ (schema.table) — ไม่ใช่ view
----------------------------------------------------------------------------- */
-- IF NOT EXISTS (SELECT 1 FROM approval.source_registry WHERE source_key = 'SOURCE_X')
-- INSERT INTO approval.source_registry
--   (source_key, source_system, source_table, routing_col, id_col, approval_type,
--    active, src_view, expected_refresh_days, grace_days, delete_threshold_pct)
-- VALUES
--   ('SOURCE_X', 'NON_SAP', 'dbo.ods_source_x', 'company_code', 'business_key', 'HR',
--    1, 'dbo.ods_source_x', 30, 0, 20.00);
--
-- IF NOT EXISTS (SELECT 1 FROM approval.routing_rule
--                WHERE source_key = 'SOURCE_X' AND routing_value = '1000')
-- INSERT INTO approval.routing_rule
--   (source_key, routing_value, approver_upn, target_table, active)
-- VALUES
--   ('SOURCE_X', '1000', 'approver@contoso.com', 'dbo.non_sap_target', 1);
-- GO

/* -----------------------------------------------------------------------------
   ตรวจว่าผ่าน contract (คอลัมน์ครบ 7 + ชนิดตรง) ก่อน merge:
     SELECT name, system_type_name
     FROM sys.dm_exec_describe_first_result_set('SELECT * FROM dbo.ods_source_x', NULL, 0);
   merge ได้เลย:
     py src/unified_load.py --source-key SOURCE_X --company 1000 --cycle 2027-01
   หรือรอ scan_unified (วันที่ 1) scan APPROVED แล้ว route เข้า non_sap_target เอง
----------------------------------------------------------------------------- */
