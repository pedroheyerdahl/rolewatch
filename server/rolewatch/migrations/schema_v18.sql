-- Preferences saves and screening producers lock the profile before reading
-- saved postings. Wait for them to finish before checking the queue.
SELECT 1 FROM profile FOR UPDATE;

-- Undo takes a job lock even when that job is already skipped.
LOCK TABLE jobs IN EXCLUSIVE MODE;

-- Assessment inputs are hashed and may already be checkpointed. Finish any
-- screening that still needs the old pay fields with the previous worker.
DO $$
BEGIN
    IF EXISTS (
        SELECT FROM assessments a
        JOIN jobs j ON j.id = a.job_id AND j.current_version = a.version
        WHERE a.state IN ('queued', 'running') AND a.review IS NULL
          AND (
              (jsonb_typeof(a.input#>'{posting,salary_usd_max}') = 'number'
               AND COALESCE(a.input#>'{posting,salary_cap}', 'null') IN ('null', '{}')
               AND a.input#>>'{profile,criteria,pay_currency}' = 'USD')
              OR
              (NOT (a.input#>'{profile,criteria}' ? 'pay_currency')
               AND (a.input#>>'{profile,criteria,salary_minimum}' NOT IN ('0', '')
                    OR a.input#>>'{profile,criteria,salary_target}' NOT IN ('0', '')))
          )
    ) THEN
        RAISE EXCEPTION 'Finish legacy pay assessments with the previous worker before upgrading workspace %', current_schema();
    END IF;
END $$;

UPDATE jobs
SET posting = jsonb_set(posting - 'salary_usd_max', '{salary_cap}',
    CASE WHEN COALESCE(posting->'salary_cap', 'null') NOT IN ('null', '{}') THEN posting->'salary_cap'
         WHEN jsonb_typeof(posting->'salary_usd_max') = 'number'
         THEN jsonb_build_object('currency', 'USD', 'annual_maximum', posting->'salary_usd_max')
         ELSE 'null'::jsonb
    END)
WHERE posting ? 'salary_usd_max';

UPDATE profile
SET data = jsonb_set(data, '{criteria,pay_currency}', '"USD"')
WHERE NOT (data->'criteria' ? 'pay_currency')
  AND (data#>>'{criteria,salary_minimum}' NOT IN ('0', '')
       OR data#>>'{criteria,salary_target}' NOT IN ('0', ''));

-- Keep imported applications visible while preserving uncertainty about their stage.
UPDATE jobs SET status = 'Stage unknown' WHERE status IN ('Incomplete', 'Unknown');
UPDATE application_events SET status = 'Stage unknown' WHERE status IN ('Incomplete', 'Unknown');
UPDATE decision_feedback
SET evidence = jsonb_set(evidence, '{previous_status}', '"Stage unknown"')
WHERE action = 'skip' AND evidence->>'previous_status' IN ('Incomplete', 'Unknown');
