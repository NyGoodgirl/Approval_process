-- One-off: cap expires_at of cards that are still PENDING at deploy time.
--
-- send_card now limits expires_at to the cycle cut-off (00:00 on the 1st of the month after
-- cycle_id). Cards sent BEFORE that code was deployed keep their old expires_at, so one that
-- expires after 00:00 on the 1st can still be approved after the monthly scan window.
-- Run this once if you deploy mid-cycle (or deploy before the 25th and skip it).
--
-- Only cards whose expires_at is later than the cut-off are touched, and only while PENDING.
-- Times are stored as Thai time (ICT), so the cut-off is built from cycle_id directly.
-- Preview first: run the SELECT, then the UPDATE.

-- preview
SELECT cycle_id, request_id, card_version, expires_at,
       DATEADD(MONTH, 1, CAST(cycle_id + '-01' AS DATETIME2(0))) AS new_expires_at
FROM approval.approval_status
WHERE status = 'PENDING'
  AND cycle_id LIKE '[0-9][0-9][0-9][0-9]-[0-1][0-9]'
  AND expires_at > DATEADD(MONTH, 1, CAST(cycle_id + '-01' AS DATETIME2(0)));

-- apply
UPDATE approval.approval_status
SET expires_at = DATEADD(MONTH, 1, CAST(cycle_id + '-01' AS DATETIME2(0))),
    updated_at = DATEADD(HOUR, 7, SYSUTCDATETIME())
WHERE status = 'PENDING'
  AND cycle_id LIKE '[0-9][0-9][0-9][0-9]-[0-1][0-9]'
  AND expires_at > DATEADD(MONTH, 1, CAST(cycle_id + '-01' AS DATETIME2(0)));
