ALTER TABLE assessments ADD COLUMN budget_deferred boolean NOT NULL DEFAULT false;

-- Older workers blocked these rows while the current UTC day's usage was at the cap.
UPDATE assessments
SET retry_at = date_trunc('day', now(), 'UTC') + interval '24 hours', budget_deferred = true
WHERE state = 'queued'
  AND error = 'Daily screening limit reached. Screening resumes at 00:00 UTC.'
  AND EXISTS (
      SELECT FROM screening_usage WHERE day = (now() AT TIME ZONE 'UTC')::date AND used >= 2000
  );

UPDATE assessments
SET budget_deferred = true
WHERE state = 'queued' AND retry_at IS NOT NULL
  AND error IN (
      'Rolewatch reached its daily openai call limit. Try again after midnight UTC.',
      'This workspace reached its daily openai call limit. Try again after midnight UTC.'
  );
