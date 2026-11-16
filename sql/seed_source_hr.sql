/* =============================================================================
   Source ตัวอย่าง: dbo.hr_position + ข้อมูลพนักงาน (สำหรับ POC)
   -----------------------------------------------------------------------------
   - สร้างตาราง source จริงที่การ์ดจะนับ "เข้า/ออกกี่คน" จากตรงนี้ (ไม่ hardcode)
   - เพิ่มคอลัมน์ status_col ใน source_registry: บอกว่าคอลัมน์ไหน = employee_status
     -> ทำให้ ConfigStore รู้ว่าต้อง group by คอลัมน์ไหน (config-driven)
   รันทั้งไฟล์ได้ (idempotent)
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- 1) เพิ่ม status_col ใน source_registry (คอลัมน์ที่ใช้ group นับ Active/New/Resigned)
IF NOT EXISTS (SELECT 1 FROM sys.columns
               WHERE object_id = OBJECT_ID(N'[approval].[source_registry]')
                 AND name = N'status_col')
    ALTER TABLE [approval].[source_registry] ADD status_col NVARCHAR(128) NULL;
GO

-- 2) ตาราง source ตัวอย่าง (dbo.hr_position)
IF OBJECT_ID(N'[dbo].[hr_position]', N'U') IS NULL
BEGIN
    CREATE TABLE [dbo].[hr_position] (
        position_id      NVARCHAR(64)   NOT NULL,
        employee_name    NVARCHAR(256)  NOT NULL,
        company_code     NVARCHAR(64)   NOT NULL,
        employee_status  NVARCHAR(64)   NOT NULL,   -- Active / New Joiner / Resigned
        effective_date   DATE           NOT NULL,
        CONSTRAINT PK_hr_position PRIMARY KEY (position_id)
    );
END
GO

-- 3) seed ข้อมูลตัวอย่าง (idempotent: ลบของ company 1000 ก่อนแล้วใส่ใหม่)
DELETE FROM [dbo].[hr_position] WHERE company_code = N'1000';
GO
INSERT INTO [dbo].[hr_position]
    (position_id, employee_name, company_code, employee_status, effective_date)
VALUES
    (N'P1001', N'Somchai A.',   N'1000', N'Active',     '2024-01-15'),
    (N'P1002', N'Suda B.',      N'1000', N'Active',     '2024-03-01'),
    (N'P1003', N'Anan C.',      N'1000', N'Active',     '2023-11-20'),
    (N'P1004', N'Nadia D.',     N'1000', N'Active',     '2025-02-10'),
    (N'P1005', N'Krit E.',      N'1000', N'New Joiner', '2026-12-01'),
    (N'P1006', N'Ploy F.',      N'1000', N'New Joiner', '2026-12-05'),
    (N'P1007', N'Wichai G.',    N'1000', N'Resigned',   '2026-12-28');
GO

-- 4) ชี้ source_registry.HR_POSITION ให้รู้ชื่อ status_col + source_table ให้ตรง
UPDATE [approval].[source_registry]
SET source_table = N'dbo.hr_position',
    routing_col  = N'company_code',
    id_col       = N'position_id',
    status_col   = N'employee_status',
    updated_at = DATEADD(HOUR,7,SYSUTCDATETIME())
WHERE source_key = N'HR_POSITION';
GO

PRINT 'Source hr_position + status_col config ready.';
GO
