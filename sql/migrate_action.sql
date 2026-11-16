/* =============================================================================
   Migration: action  (เหตุการณ์ล่าสุดของการ์ด สำหรับ Power BI)
   -----------------------------------------------------------------------------
   เพิ่มคอลัมน์ใน approval.approval_status:

     STATUS               ACTION      เกิดตอนไหน
     -------------------  ----------  ------------------------------------------
     PENDING              SENT        ส่งการ์ดครั้งแรก (register_send INSERT)
     PENDING              RESEND      ส่งซ้ำ: resend หลังหมดอายุ, manual resend,
                                      resubmit, escalate ให้ admin
     EXPIRED              EXPIRED     หมดอายุ (mark_expired)
     APPROVED / REJECTED  RESPONDED   มีคนกด (mark_decision)

   escalate นับเป็น RESEND (ตัดสินใจแล้ว) — ถ้าต้องแยก ใช้ escalated_at IS NOT NULL

   backfill แถวเดิมจาก status + resend_count
   idempotent: รันซ้ำได้
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF COL_LENGTH(N'[approval].[approval_status]', N'action') IS NULL
    ALTER TABLE [approval].[approval_status] ADD action NVARCHAR(16) NULL;
GO

-- backfill แถวที่ยังไม่มีค่า
UPDATE [approval].[approval_status]
SET action = CASE
        WHEN status IN ('APPROVED', 'REJECTED')         THEN 'RESPONDED'
        WHEN status = 'EXPIRED'                         THEN 'EXPIRED'
        WHEN status = 'PENDING' AND resend_count > 0    THEN 'RESEND'
        WHEN status = 'PENDING'                         THEN 'SENT'
    END
WHERE action IS NULL;
GO

IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_action'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_action
            CHECK (action IS NULL OR action IN ('SENT', 'RESEND', 'EXPIRED', 'RESPONDED'));
GO

PRINT 'action migration applied: approval_status(+action), backfilled.';
GO
