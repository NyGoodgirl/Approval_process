/* =============================================================================
   ops_dashboard.sql — view สำหรับ dashboard (read-only, ไม่กระทบ loader)

   v_approved_latest_per_company
       เฉพาะ status = APPROVED -> หา max cycle ของแต่ละ (source_key, company)
       -> ในรอบนั้นเอาแถวที่ updated_at ล่าสุด
   v_approved_latest_per_company_cycle
       เฉพาะ status = APPROVED -> แต่ละ (source_key, company, cycle)
       เอาแถวที่ updated_at ล่าสุด (ดูประวัติทุก cycle)

   หมายเหตุ: คอลัมน์ชื่อ updated_at (ถูก rename จาก updated_at_utc แล้ว)
   ค่าเวลาเก็บเป็นเวลาไทย (UTC+7) ตาม DEFAULT ของตาราง
   ใช้ request_id เป็นตัวตัดสินสุดท้าย กันกรณี updated_at เท่ากันเป๊ะ
   ============================================================================= */

IF SCHEMA_ID(N'ops') IS NULL EXEC (N'CREATE SCHEMA [ops]');
GO

CREATE OR ALTER VIEW [ops].[v_approved_latest_per_company_cycle] AS
SELECT cycle_id, source_key, routing_value AS company_code, request_id,
       status, card_version, responded_by, responded_at, load_status,
       loaded_at, updated_at
FROM (
    SELECT s.*,
           ROW_NUMBER() OVER (
               PARTITION BY s.source_key, s.routing_value, s.cycle_id
               ORDER BY s.updated_at DESC, s.request_id DESC) AS rn
    FROM [approval].[approval_status] s
    WHERE s.status = 'APPROVED'
) x
WHERE rn = 1;
GO

CREATE OR ALTER VIEW [ops].[v_approved_latest_per_company] AS
SELECT cycle_id, source_key, routing_value AS company_code, request_id,
       status, card_version, responded_by, responded_at, load_status,
       loaded_at, updated_at
FROM (
    SELECT s.*,
           ROW_NUMBER() OVER (
               PARTITION BY s.source_key, s.routing_value
               ORDER BY s.cycle_id DESC, s.updated_at DESC, s.request_id DESC) AS rn
    FROM [approval].[approval_status] s
    WHERE s.status = 'APPROVED'
) x
WHERE rn = 1;
GO
