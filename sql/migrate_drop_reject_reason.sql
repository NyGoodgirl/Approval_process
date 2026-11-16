/* =============================================================================
   Migration: ลบคอลัมน์ reject_reason ออกจาก approval_status
   -----------------------------------------------------------------------------
   เหตุผล: การ์ด Teams มีช่องกรอกเดียว (id='comment') -> reject_reason ไม่เคยถูกป้อน
   จากการ์ด. ยุบเหลือ comment อย่างเดียว (comment เก็บได้ทั้ง approve note และ
   reject reason). โค้ด (approval_store/audit_store/callback_app) เอา reject_reason
   ออกหมดแล้ว — ไฟล์นี้ sync ตารางที่สร้างไปก่อนหน้าให้ตรงกับ schema ใหม่.

   idempotent: ลบเฉพาะถ้าคอลัมน์ยังมีอยู่. รันซ้ำได้.
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF COL_LENGTH(N'[approval].[approval_status]', N'reject_reason') IS NOT NULL
    ALTER TABLE [approval].[approval_status] DROP COLUMN reject_reason;
GO

PRINT 'reject_reason dropped from approval_status (if existed).';
GO
