/* =============================================================================
   Migration: admin escalation (owner ไม่ว่าง -> escalate ให้ admin ก่อนวันที่ 1)
   -----------------------------------------------------------------------------
   เพิ่มความสามารถ: ถ้า data owner ยังไม่กดใกล้ deadline (วันที่ 1) ระบบ escalate
   ส่งการ์ดให้ admin กดแทนได้ โดย owner **ยังกดได้** (escalate = เพิ่มผู้กด ไม่ตัดสิทธิ์).
   ใครกดก่อนได้ก่อน (optimistic lock เดิมใน mark_decision กัน race อยู่แล้ว).

   เปลี่ยนโครง 3 ตาราง:
     1) routing_rule   : + admin_upn, admin_object_id   (admin ต่อ (source, company))
     2) approval_status: + escalated_at, responder_role
     3) approval_log   : + responder_role, acted_on_behalf_of  (audit ว่าใครกดจริง/แทนใคร)

   audit design (ตอบ "ใครรับผิดชอบ"):
     - responded_by        = คนกดจริง (อีเมล) — เหมือนเดิม
     - responder_role      = OWNER / ADMIN  — กดในฐานะอะไร
     - acted_on_behalf_of  = ถ้า ADMIN กด เก็บ UPN ของ owner ที่ถูกกดแทน (null ถ้า OWNER กดเอง)

   idempotent: เช็ค COL_LENGTH / constraint ก่อนทุกขั้น. รันซ้ำได้.
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- =============================================================================
-- 1) routing_rule — เพิ่ม admin ต่อ (source_key, routing_value)
--    null ได้: คู่ที่ไม่มี admin -> escalate ไม่ได้ (job จะข้าม)
-- =============================================================================
IF COL_LENGTH(N'[approval].[routing_rule]', N'admin_upn') IS NULL
    ALTER TABLE [approval].[routing_rule] ADD admin_upn NVARCHAR(256) NULL;
GO
IF COL_LENGTH(N'[approval].[routing_rule]', N'admin_object_id') IS NULL
    ALTER TABLE [approval].[routing_rule] ADD admin_object_id NVARCHAR(64) NULL;
GO

-- =============================================================================
-- 2) approval_status — ติดตามสถานะ escalation + ใครกดจริง
-- =============================================================================
IF COL_LENGTH(N'[approval].[approval_status]', N'escalated_at') IS NULL
    ALTER TABLE [approval].[approval_status] ADD escalated_at DATETIME2(3) NULL;
GO
IF COL_LENGTH(N'[approval].[approval_status]', N'responder_role') IS NULL
    ALTER TABLE [approval].[approval_status] ADD responder_role NVARCHAR(16) NULL;
GO
-- CHECK: responder_role ต้องเป็น OWNER/ADMIN (null ได้ ตอนยังไม่มีใครกด)
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_responder_role'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_responder_role
            CHECK (responder_role IS NULL OR responder_role IN ('OWNER','ADMIN'));
GO

-- =============================================================================
-- 3) approval_log — audit role ของแต่ละ event + กดแทนใคร
-- =============================================================================
IF COL_LENGTH(N'[approval].[approval_log]', N'responder_role') IS NULL
    ALTER TABLE [approval].[approval_log] ADD responder_role NVARCHAR(16) NULL;
GO
IF COL_LENGTH(N'[approval].[approval_log]', N'acted_on_behalf_of') IS NULL
    ALTER TABLE [approval].[approval_log] ADD acted_on_behalf_of NVARCHAR(256) NULL;
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_log_responder_role'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    ALTER TABLE [approval].[approval_log]
        ADD CONSTRAINT CK_approval_log_responder_role
            CHECK (responder_role IS NULL OR responder_role IN ('OWNER','ADMIN'));
GO

PRINT 'admin escalation migration applied: routing_rule(+admin_upn,admin_object_id), approval_status(+escalated_at,responder_role), approval_log(+responder_role,acted_on_behalf_of).';
GO
