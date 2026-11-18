/* =============================================================================
   Migration: approval.source_registry.layout
   -----------------------------------------------------------------------------
   CANONICAL (default) = the old 7-column contract (src_view must expose company_code,
                         business_key, record_name, record_status, effective_date,
                         attributes_json, source_as_of).
   WIDE                = src_view mirrors an hr table. Rows are copied column by column
                         into approval_snapshot_<non_sap|sap> and merged into the wide
                         target. The business key is source_registry.id_col.

   Additive: existing rows get CANONICAL, so current sources behave as before.
   idempotent: safe to run twice.
   ============================================================================= */

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF COL_LENGTH(N'[approval].[source_registry]', N'layout') IS NULL
    ALTER TABLE [approval].[source_registry]
        ADD [layout] NVARCHAR(16) NOT NULL
            CONSTRAINT DF_reg_layout DEFAULT (N'CANONICAL');
GO

IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_reg_layout'
                 AND parent_object_id = OBJECT_ID(N'[approval].[source_registry]'))
    ALTER TABLE [approval].[source_registry]
        ADD CONSTRAINT CK_reg_layout CHECK ([layout] IN (N'CANONICAL', N'WIDE'));
GO
