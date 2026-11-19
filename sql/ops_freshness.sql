/* =============================================================================
   ops schema + freshness/SLA (design_unified_target.md ข้อ 5) + migrate config
   -----------------------------------------------------------------------------
   idempotent:
   - ops schema
   - ops.source_load_status (PK (source_key, company_code), CS_AS, CK cycle)
   - approval.source_registry เพิ่ม src_view, expected_refresh_days, grace_days, delete_threshold_pct
   - approval.routing_rule เพิ่ม closed_from_cycle + CK format
   - seed src_view ให้ HR_POSITION = 'src.v_HR_POSITION'
   - ops.v_source_freshness (ปัจจุบัน + SLA flag: NEVER_LOADED/CLOSED/FAILING/STALE/OK)
   - ops.v_source_sla_history (ย้อนหลังรายรอบจาก scan_load_log)
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- schema ops
IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = N'ops')
    EXEC(N'CREATE SCHEMA [ops]');
GO

-- -----------------------------------------------------------------------------
-- ops.source_load_status (สถานะล่าสุดต่อ (source, company))
-- -----------------------------------------------------------------------------
IF OBJECT_ID(N'[ops].[source_load_status]', N'U') IS NULL
BEGIN
    CREATE TABLE [ops].[source_load_status] (
        source_key   NVARCHAR(128) COLLATE Latin1_General_100_CS_AS NOT NULL,
        company_code NVARCHAR(64)  COLLATE Latin1_General_100_CS_AS NOT NULL,
        last_cycle_id       CHAR(7)      NULL,
        last_result         NVARCHAR(32) NULL,
        last_loaded_at  DATETIME2(3) NULL,
        last_attempt_at DATETIME2(3) NULL,
        source_as_of    DATETIME2(3) NULL,
        active_rows  INT NULL,
        CONSTRAINT PK_source_load_status PRIMARY KEY (source_key, company_code),
        CONSTRAINT CK_sls_cycle CHECK (last_cycle_id IS NULL OR
            (last_cycle_id LIKE '[0-9][0-9][0-9][0-9]-[01][0-9]'
             AND SUBSTRING(last_cycle_id, 6, 2) BETWEEN '01' AND '12'))
    );
END
GO

-- -----------------------------------------------------------------------------
-- migrate approval.source_registry — เพิ่มคอลัมน์ unified
-- -----------------------------------------------------------------------------
IF COL_LENGTH(N'[approval].[source_registry]', N'src_view') IS NULL
    ALTER TABLE [approval].[source_registry] ADD src_view NVARCHAR(256) NULL;
GO
IF COL_LENGTH(N'[approval].[source_registry]', N'expected_refresh_days') IS NULL
    ALTER TABLE [approval].[source_registry]
        ADD expected_refresh_days INT NOT NULL CONSTRAINT DF_reg_exp_days DEFAULT (30);
GO
IF COL_LENGTH(N'[approval].[source_registry]', N'grace_days') IS NULL
    ALTER TABLE [approval].[source_registry]
        ADD grace_days INT NOT NULL CONSTRAINT DF_reg_grace_days DEFAULT (0);
GO
IF COL_LENGTH(N'[approval].[source_registry]', N'delete_threshold_pct') IS NULL
    ALTER TABLE [approval].[source_registry] ADD delete_threshold_pct DECIMAL(5,2) NULL;
GO

-- -----------------------------------------------------------------------------
-- migrate approval.routing_rule — closed_from_cycle
-- -----------------------------------------------------------------------------
IF COL_LENGTH(N'[approval].[routing_rule]', N'closed_from_cycle') IS NULL
    ALTER TABLE [approval].[routing_rule] ADD closed_from_cycle CHAR(7) NULL;
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_routing_rule_closed_cycle'
                 AND parent_object_id = OBJECT_ID(N'[approval].[routing_rule]'))
    ALTER TABLE [approval].[routing_rule]
        ADD CONSTRAINT CK_routing_rule_closed_cycle CHECK (
            closed_from_cycle IS NULL OR
            (closed_from_cycle LIKE '[0-9][0-9][0-9][0-9]-[01][0-9]'
             AND SUBSTRING(closed_from_cycle, 6, 2) BETWEEN '01' AND '12'));
GO

-- seed src_view ให้ HR_POSITION (source เดิม) ชี้ view ใหม่
UPDATE [approval].[source_registry]
   SET src_view = 'src.v_HR_POSITION'
 WHERE source_key = 'HR_POSITION' AND (src_view IS NULL OR src_view = '');
GO

-- -----------------------------------------------------------------------------
-- ops.v_source_freshness — ปัจจุบัน + SLA flag
-- -----------------------------------------------------------------------------
-- ครอบคลุมทั้ง SAP และ NON_SAP (เดิมกรอง NON_SAP อย่างเดียว; ดู sql/migrate_freshness_all_systems.sql)
CREATE OR ALTER VIEW [ops].[v_source_freshness] AS
SELECT
    r.source_key, r.routing_value AS company_code,
    COALESCE(r.source_system, reg.source_system) AS source_system,
    reg.expected_refresh_days, reg.grace_days,
    s.last_cycle_id, s.last_result, s.last_loaded_at, s.source_as_of, s.active_rows,
    DATEDIFF(DAY, COALESCE(s.source_as_of, s.last_loaded_at), DATEADD(HOUR,7,SYSUTCDATETIME()))
        AS days_since_fresh,
    CASE
      WHEN s.source_key IS NULL THEN 'NEVER_LOADED'
      WHEN s.last_result = 'CLOSED' THEN 'CLOSED'
      WHEN s.last_result IS NOT NULL
           AND s.last_result NOT IN ('LOADED','SKIPPED_EMPTY_SOURCE','CLOSED') THEN 'FAILING'
      WHEN DATEDIFF(DAY, COALESCE(s.source_as_of, s.last_loaded_at), DATEADD(HOUR,7,SYSUTCDATETIME()))
           > reg.expected_refresh_days + reg.grace_days THEN 'STALE'
      ELSE 'OK'
    END AS freshness_flag
FROM [approval].[routing_rule] r
JOIN [approval].[source_registry] reg ON reg.source_key = r.source_key
LEFT JOIN [ops].[source_load_status] s
       ON s.source_key = r.source_key AND s.company_code = r.routing_value
WHERE r.active = 1 AND reg.active = 1;
GO

-- -----------------------------------------------------------------------------
-- ops.v_source_sla_history — ย้อนหลังรายรอบจาก scan_load_log
--   เอาเฉพาะผลของ scan (ไม่เอา SNAPSHOT*) · ช้ากว่ากำหนด = วันจาก cycle-01 ถึงโหลดเสร็จ
-- -----------------------------------------------------------------------------
CREATE OR ALTER VIEW [ops].[v_source_sla_history] AS
SELECT
    l.source_key, l.company_code, l.cycle_id, l.result,
    l.source_as_of, l.finished_at,
    reg.expected_refresh_days,
    -- ช้ากว่ากำหนดกี่วัน: จากวันแรกของ cycle ถึงวันที่โหลดเสร็จ ลบ expected_refresh_days
    DATEDIFF(DAY,
             CONVERT(date, l.cycle_id + '-01'),
             l.finished_at) - reg.expected_refresh_days AS days_over_sla
FROM [approval].[scan_load_log] l
LEFT JOIN [approval].[source_registry] reg ON reg.source_key = l.source_key
WHERE l.result NOT LIKE 'SNAPSHOT%'
  AND l.dry_run = 0
  AND l.source_key IS NOT NULL;
GO

PRINT 'ops schema + source_load_status + v_source_freshness + v_source_sla_history + config migrate ready.';
GO
