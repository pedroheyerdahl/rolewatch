ALTER TABLE application_events ADD COLUMN closed_at_stage text;

WITH RECURSIVE history AS (
    SELECT id, job_id, status, lag(status) OVER events AS previous_status,
           lag(id, 2) OVER events AS before_skip_id
    FROM application_events
    WINDOW events AS (PARTITION BY job_id ORDER BY id)
), recovered AS (
    SELECT id, previous_status AS stage
    FROM history
    WHERE status = 'Rejected' AND previous_status IN ('Submitted', 'Interviewing', 'Offer')

    UNION ALL

    SELECT restored.id, recovered.stage
    FROM recovered
    JOIN history restored ON restored.before_skip_id = recovered.id
    WHERE restored.status = 'Rejected' AND restored.previous_status = 'Decided not to apply'
      AND EXISTS (
          SELECT 1 FROM decision_feedback undo
          WHERE undo.job_id = restored.job_id AND undo.event_id = restored.id
            AND undo.action = 'undo' AND undo.source = 'review'
      )
)
UPDATE application_events event
SET closed_at_stage = recovered.stage
FROM recovered
WHERE recovered.id = event.id;
