/* =============================================================================
   Migration: ถอน context_json และ error_message ออกจาก approval.approval_log
   -----------------------------------------------------------------------------
   เหตุผล: ไม่มีโค้ดอ่านสองคอลัมน์นี้ไปใช้ต่อ (มีแต่เขียน)
     - context_json  : payload ดิบของการ์ด — ข้อมูลที่สำคัญแยกเป็นคอลัมน์แล้ว
                       (source_key, routing_value, request_id, ...)
     - error_message : ข้อความ error อิสระ — เก็บแค่ error_type (ชื่อ exception) พอ
   คงไว้: error_type, acted_on_behalf_of, responder_role, retry_count

   ⚠️ ข้อมูลในสองคอลัมน์นี้จะหายถาวร (DROP COLUMN) — ย้อนกลับไม่ได้
   ⚠️ ไม่เกี่ยวกับ approval.scan_load_log.error_message (คนละตาราง — คงไว้)
   ⚠️ deploy โค้ด (audit_store.py / callback_app.py) พร้อมกัน: โค้ดเก่าที่ยังเขียนสองคอลัมน์นี้จะ error
   idempotent: เช็กก่อนทุกขั้น รันซ้ำได้
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- CHECK ISJSON ต้องถอนก่อน drop คอลัมน์
IF EXISTS (SELECT 1 FROM sys.check_constraints
           WHERE name = N'CK_approval_log_context_json'
             AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    ALTER TABLE [approval].[approval_log] DROP CONSTRAINT CK_approval_log_context_json;
GO

IF COL_LENGTH(N'[approval].[approval_log]', N'context_json') IS NOT NULL
    ALTER TABLE [approval].[approval_log] DROP COLUMN context_json;
GO

IF COL_LENGTH(N'[approval].[approval_log]', N'error_message') IS NOT NULL
    ALTER TABLE [approval].[approval_log] DROP COLUMN error_message;
GO

PRINT 'Dropped approval_log.context_json + approval_log.error_message.';
GO
