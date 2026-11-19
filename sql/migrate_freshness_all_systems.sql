SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- -----------------------------------------------------------------------------
-- ops.v_source_freshness: cover SAP companies too
--
-- The view used to end with  AND reg.source_system = 'NON_SAP',  so SAP companies never got a
-- freshness flag even though ops.source_load_status holds their results. Now every active
-- (source, company) is listed, with its effective system (routing_rule.source_system, falling
-- back to source_registry.source_system, the same rule merge uses) in a new column source_system.
-- Flags are unchanged: NEVER_LOADED / CLOSED / FAILING / STALE / OK.
--
-- Idempotent (CREATE OR ALTER). Rollback: re-run the view in sql/ops_freshness.sql from git history.
-- -----------------------------------------------------------------------------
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
