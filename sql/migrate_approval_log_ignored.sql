SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- -----------------------------------------------------------------------------
-- approval_log.processing_status: add 'IGNORED'
--
-- A click that arrives after the card was already decided, expired, or replaced by a newer
-- version is answered with REJECTED_STAMP and changes nothing. It used to be logged as COMPLETED
-- with the clicked decision, so the log looked as if that person had approved or rejected.
-- Now it is logged as IGNORED and error_type holds the reason (NOT_PENDING / STALE_CARD / EXPIRED).
--
-- Rollback: UPDATE approval.approval_log SET processing_status='COMPLETED' WHERE processing_status='IGNORED';
--           then recreate the constraint without 'IGNORED'.
-- -----------------------------------------------------------------------------
IF EXISTS (SELECT 1 FROM sys.check_constraints
           WHERE name = N'CK_approval_log_proc_status'
             AND parent_object_id = OBJECT_ID(N'[approval].[approval_log]'))
    ALTER TABLE [approval].[approval_log] DROP CONSTRAINT CK_approval_log_proc_status;
GO
ALTER TABLE [approval].[approval_log]
    ADD CONSTRAINT CK_approval_log_proc_status CHECK (processing_status IN
        ('PROCESSING','COMPLETED','FAILED','IGNORED'));
GO
