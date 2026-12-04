ALTER TABLE jobs ADD COLUMN previous_assessment_version text;
ALTER TABLE runs ADD COLUMN cancelled_after_collection boolean NOT NULL DEFAULT false;

-- Older workspaces recorded when a result was produced, but not when it was reused.
UPDATE jobs j
SET previous_assessment_version = (
    SELECT previous.version FROM assessments previous LEFT JOIN runs r ON r.id=previous.run_id
    WHERE previous.job_id=j.id AND previous.version<>j.current_version AND previous.result IS NOT NULL
      AND (previous.state IN ('complete','review') OR previous.result->>'review_question' IS NOT NULL)
    ORDER BY r.created_at DESC NULLS LAST, previous.version LIMIT 1
)
FROM assessments current_assessment
WHERE current_assessment.version=j.current_version
  AND current_assessment.state IN ('queued','running','error','cancelled','superseded');
