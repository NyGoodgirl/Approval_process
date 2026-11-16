-- =============================================================================
-- migrate: บังคับ "1 company = 1 การ์ด/รอบ" ที่ชั้น DB
--   unique index บน (cycle_id, source_key, routing_value) ใน approval.approval_status
--
-- เหตุผล: PK ของตารางคือ (cycle_id, request_id) ซึ่ง "ไม่มี" company (routing_value)
--   อยู่ใน key. request_id เป็น free-form string — ถ้าตั้งชื่อต่างกันสำหรับ
--   source+company เดียวกัน (เช่น 'DUP_TEST' กับ 'HR_POSITION:1000') จะได้หลายแถว
--   ต่อ company ในรอบเดียว. ดีไซน์จริงต้องการ 1 company <= 1 การ์ด/รอบ.
--
--   ชั้นแอปแก้แล้ว (send_card.build_request_id ประกอบ request_id = source:company
--   เสมอ) แต่ index นี้เป็นเกราะสุดท้าย: กัน insert ตรง ๆ / สคริปต์เทส / bug
--   ไม่ให้สร้างการ์ดซ้ำ company ได้เด็ดขาด.
--
-- filtered (WHERE ... IS NOT NULL): ครอบเฉพาะแถวที่ route ได้. แถวที่ยังไม่มี
--   source/company (ถ้ามีในอนาคต) ไม่ถูกบังคับ unique — กัน index สร้างไม่ผ่าน
--   เพราะ NULL หลายตัว.
--
-- ⚠️ ต้องไม่มีคู่ซ้ำอยู่ก่อน ไม่งั้น CREATE UNIQUE INDEX จะ fail.
--   (เช็กด้วย sandbox/_check_dup_before_index.py ก่อนรัน)
-- idempotent: สร้างเฉพาะถ้ายังไม่มี index ชื่อนี้.
-- =============================================================================
SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = N'UX_status_one_card_per_company'
      AND object_id = OBJECT_ID(N'[approval].[approval_status]')
)
BEGIN
    CREATE UNIQUE INDEX UX_status_one_card_per_company
        ON [approval].[approval_status] (cycle_id, source_key, routing_value)
        WHERE source_key IS NOT NULL AND routing_value IS NOT NULL;
    PRINT 'created unique index UX_status_one_card_per_company (1 company = 1 card/cycle)';
END
ELSE
    PRINT 'index UX_status_one_card_per_company already exists — nothing to do';
GO
