/* =============================================================================
   migrate_drop_delete_threshold_pct.sql
   เอาคอลัมน์ approval.source_registry.delete_threshold_pct ออก
   เกณฑ์ลบใช้ค่ากลางจาก .env (SCAN_DELETE_PCT / SCAN_DELETE_MIN) ทุก source
   idempotent: รันซ้ำได้ ต้องรันหลังอัปเดต src/unified_load.py แล้วเท่านั้น
   ============================================================================= */
IF COL_LENGTH(N'[approval].[source_registry]', N'delete_threshold_pct') IS NOT NULL
    ALTER TABLE [approval].[source_registry] DROP COLUMN delete_threshold_pct;
GO
