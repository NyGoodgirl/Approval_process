SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- -----------------------------------------------------------------------------
-- approval_status: who really received the card, and a final load result for older cycles
--
-- 1) sent_to: roles that Power Automate accepted for the latest card ('OWNER,ADMIN', 'OWNER' or
--    'ADMIN'; NULL = not sent, e.g. send_card --dry-run / --no-send). A card can be PENDING when only
--    the admin got it, so the owner's name in `waiting` alone does not say who can see the card.
--    event_id is now the event of the first recipient that actually received the card.
-- 2) load_status 'SKIPPED_OLDER_CYCLE': an APPROVED card of an older cycle arrived after a newer
--    cycle was already loaded (merge result REJECTED_OLDER_CYCLE). It is final: the target already
--    holds newer data. It used to be stored as FAILED, which was retried on every run and blocked
--    the monthly snapshot of that cycle.
--
-- Idempotent. Rollback: drop the column; recreate the CHECK without 'SKIPPED_OLDER_CYCLE'
-- (first UPDATE ... SET load_status = 'FAILED' WHERE load_status = 'SKIPPED_OLDER_CYCLE').
-- -----------------------------------------------------------------------------
IF COL_LENGTH(N'approval.approval_status', N'sent_to') IS NULL
    ALTER TABLE [approval].[approval_status] ADD sent_to NVARCHAR(32) NULL;
GO
IF NOT EXISTS (SELECT 1 FROM sys.check_constraints
               WHERE name = N'CK_approval_status_sent_to'
                 AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status]
        ADD CONSTRAINT CK_approval_status_sent_to
            CHECK (sent_to IS NULL OR sent_to IN ('OWNER,ADMIN', 'OWNER', 'ADMIN'));
GO
IF EXISTS (SELECT 1 FROM sys.check_constraints
           WHERE name = N'CK_approval_status_load_status'
             AND parent_object_id = OBJECT_ID(N'[approval].[approval_status]'))
    ALTER TABLE [approval].[approval_status] DROP CONSTRAINT CK_approval_status_load_status;
GO
ALTER TABLE [approval].[approval_status]
    ADD CONSTRAINT CK_approval_status_load_status
        CHECK (load_status IS NULL OR load_status IN
               ('LOADED','FAILED','SKIPPED_EMPTY_SOURCE','SUPERSEDED','SKIPPED_OLDER_CYCLE'));
GO
