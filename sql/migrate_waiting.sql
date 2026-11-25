/* =============================================================================
   Migration: waiting  (การ์ด PENDING "รอใคร")
   -----------------------------------------------------------------------------
   เพิ่มคอลัมน์ใน approval.approval_status:
     waiting      = UPN ที่การ์ดใบล่าสุดถูกส่งไปหา (snapshot ตอนส่ง/escalate)

   แยกจาก responded_by โดยเจตนา:
     responded_by = คนที่กดจริง (เขียนตอน callback เท่านั้น)
     waiting      = คนที่ "รอให้กด" (มีค่าเฉพาะตอน PENDING; ล้างเป็น NULL
                    เมื่อ APPROVED / REJECTED / EXPIRED)

   ค่าเป็น snapshot ตอนส่ง จึงไม่เปลี่ยนตาม routing_rule ที่แก้ทีหลัง
   แถว PENDING ที่ส่งก่อน migration จะ backfill จาก routing_rule ปัจจุบัน
   (escalate แล้ว = admin_upn, ยังไม่ escalate = approver_upn)

   idempotent: รันซ้ำได้
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF COL_LENGTH(N'[approval].[approval_status]', N'waiting') IS NULL
    ALTER TABLE [approval].[approval_status] ADD waiting NVARCHAR(256) NULL;
GO

-- ล้างแถวที่ไม่ใช่ PENDING (กันค่าค้างถ้ามี)
UPDATE [approval].[approval_status]
SET waiting = NULL
WHERE status <> 'PENDING' AND waiting IS NOT NULL;
GO

-- backfill แถว PENDING เก่าที่ยังไม่มีค่า (ใช้ config ปัจจุบัน ไม่ใช่ค่า ณ ตอนส่งจริง)
-- waiting = owner เสมอ (คอลัมน์ escalated_at ถูกลบแล้ว ดู migrate_drop_escalated_at.sql)
UPDATE s
SET waiting = r.approver_upn
FROM [approval].[approval_status] s
JOIN [approval].[routing_rule] r
  ON r.source_key = s.source_key AND r.routing_value = s.routing_value
WHERE s.status = 'PENDING' AND s.waiting IS NULL;
GO

PRINT 'waiting migration applied: approval_status(+waiting), PENDING rows backfilled.';
GO
