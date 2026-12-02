UPDATE profile
SET data = jsonb_set(data, '{search_schedule}', jsonb_build_object(
    'mode', 'daily', 'times', to_jsonb(profile)->'search_times', 'timezone', 'America/Sao_Paulo'
))
WHERE COALESCE(data->'search_schedule', 'null'::jsonb) = 'null'::jsonb
  AND to_jsonb(profile)->'search_times' NOT IN ('null'::jsonb, '[]'::jsonb);

UPDATE profile
SET data = jsonb_set(data, '{search_schedule}', jsonb_build_object(
    'mode', 'daily', 'times', '[]'::jsonb,
    'timezone', COALESCE(NULLIF(data#>>'{search_schedule,timezone}', ''), 'America/Sao_Paulo')
))
WHERE data ? 'search_schedule'
  AND (data#>>'{search_schedule,mode}' IS NULL OR data#>>'{search_schedule,mode}' NOT IN ('daily', 'weekly'));

UPDATE profile
SET data = jsonb_set(data, '{search_schedule,timezone}', '"America/Sao_Paulo"')
WHERE data ? 'search_schedule' AND NULLIF(data#>>'{search_schedule,timezone}', '') IS NULL;

CREATE OR REPLACE FUNCTION pg_temp.rolewatch_v5_criteria(settings jsonb)
RETURNS jsonb LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT CASE WHEN jsonb_typeof(settings) = 'object' THEN (
        settings - ARRAY['employer_location_mode', 'employer_preference', 'salary_reference', 'salary_preferred']
    ) || CASE
        WHEN settings->>'employer_location_mode' = 'exclude'
             OR settings->'employer_locations' ?| ARRAY['LATAM', 'EMEA', 'APAC', 'NORTH_AMERICA']
        THEN '{"employer_locations":[]}'::jsonb
        ELSE '{}'::jsonb
    END ELSE settings END;
$$;

UPDATE profile
SET data = jsonb_set(data, '{criteria}', pg_temp.rolewatch_v5_criteria(data->'criteria'))
WHERE data->'criteria' IS DISTINCT FROM pg_temp.rolewatch_v5_criteria(data->'criteria');

-- The v4 API can still be serving requests after Railway commits this migration.
ALTER TABLE profile ADD CONSTRAINT profile_current_employer_locations CHECK (
    NOT COALESCE(data#>'{criteria,employer_locations}' ?| ARRAY['LATAM', 'EMEA', 'APAC', 'NORTH_AMERICA'], false)
);

UPDATE jobs SET posting = jsonb_set(posting, '{location_scope}', '"eligible"')
WHERE posting->>'location_scope' = 'brazil';

UPDATE assessments SET result = jsonb_set(result, '{location_scope}', '"eligible"')
WHERE result->>'location_scope' = 'brazil';

UPDATE assessments
SET result = jsonb_set(
    CASE WHEN result->>'screening_stage' IS NULL
              AND result->>'reason' LIKE 'Independent assessment did not establish a shared fit.%'
         THEN result - 'evidence' ELSE result END,
    '{outcome}', '"needs_review"'
)
WHERE result->>'outcome' = 'deferred';

UPDATE jobs SET restore_override = jsonb_set(restore_override, '{outcome}', '"needs_review"')
WHERE restore_override->>'outcome' = 'deferred';

UPDATE decision_feedback SET evidence = jsonb_set(evidence, '{previous_override,outcome}', '"needs_review"')
WHERE evidence#>>'{previous_override,outcome}' = 'deferred';

UPDATE decision_feedback SET evidence = jsonb_set(evidence, '{outcome}', '"needs_review"')
WHERE source = 'screened' AND action = 'restore' AND evidence->>'outcome' = 'deferred';

UPDATE decision_feedback AS feedback SET reason = label
FROM (VALUES
    ('location', 'The location or office attendance didn''t work for me'),
    ('compensation', 'Compensation did not meet my needs'),
    ('skill-gap', 'Required experience I did not have'),
    ('prefer-not', 'Preferred not to apply'),
    ('eligibility-error', 'Incorrect location or eligibility'),
    ('office-required', 'Office attendance required'),
    ('hybrid-required', 'Hybrid role'),
    ('work-authorization', 'Missing work authorization'),
    ('pay-undisclosed', 'Pay undisclosed'),
    ('pay-error', 'Incorrect pay'),
    ('required-language', 'Missing required language'),
    ('job-title', 'Job title mismatch'),
    ('desired-duties', 'Desired work missing'),
    ('excluded-duties', 'Includes work I want to avoid'),
    ('years-required', 'Insufficient years of experience')
) AS retired(code, label)
WHERE feedback.reason = retired.code;

UPDATE runs SET sources = (
    SELECT jsonb_agg(
        CASE WHEN receipt->>'id' LIKE 'agent:step:%' AND receipt ? 'query' AND NOT (receipt ? 'searches')
        THEN (receipt - ARRAY['query', 'domains']) || jsonb_build_object(
            'searches', jsonb_build_array(receipt - ARRAY['id', 'name', 'state', 'inspected', 'stop', 'jobgether_lookups'])
        )
        ELSE receipt END
        ORDER BY ord
    )
    FROM jsonb_array_elements(sources) WITH ORDINALITY AS step(receipt, ord)
)
WHERE EXISTS (
    SELECT FROM jsonb_array_elements(sources) AS receipt
    WHERE receipt->>'id' LIKE 'agent:step:%' AND receipt ? 'query' AND NOT (receipt ? 'searches')
);

UPDATE runs SET sources = (
    SELECT jsonb_agg(
        CASE WHEN jsonb_typeof(receipt->'jobgether_lookups') = 'object'
        THEN jsonb_set(receipt, '{jobgether_lookups}', COALESCE((
            SELECT jsonb_object_agg(offer_id, CASE
                WHEN failure = '""'::jsonb THEN 'null'::jsonb
                WHEN jsonb_typeof(failure) = 'string' THEN jsonb_build_object('error', failure, 'category', 'failed')
                ELSE failure END)
            FROM jsonb_each(receipt->'jobgether_lookups') AS lookup(offer_id, failure)
        ), '{}'::jsonb))
        ELSE receipt END
        ORDER BY ord
    )
    FROM jsonb_array_elements(sources) WITH ORDINALITY AS step(receipt, ord)
)
WHERE state IN ('queued', 'running', 'screening') AND sources @? '$[*].jobgether_lookups.* ? (@.type() == "string")';
