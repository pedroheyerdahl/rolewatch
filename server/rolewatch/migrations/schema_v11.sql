-- The previous worker saved grounded work-arrangement exclusions as assessments.
UPDATE assessments
SET result = jsonb_set(result, '{screening_stage}', '"eligibility"')
WHERE state = 'complete'
  AND result @> '{"screening_stage":"assessment","outcome":"excluded","location_scope":"excluded"}'
  AND result->>'reason' = 'The posting rules out your selected work arrangements.'
  AND result#>>'{evidence,0,source_url}' = input#>>'{posting,url}';
