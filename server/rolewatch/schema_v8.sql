ALTER TABLE application_events ADD COLUMN closed_at_stage text;

WITH history AS (
    SELECT id, status, lag(status) OVER (PARTITION BY job_id ORDER BY id) AS previous_status
    FROM application_events
)
UPDATE application_events event
SET closed_at_stage = history.previous_status
FROM history
WHERE history.id = event.id AND history.status = 'Rejected'
  AND history.previous_status IN ('Submitted', 'Interviewing', 'Offer');
