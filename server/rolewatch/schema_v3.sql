ALTER TABLE sources ADD COLUMN IF NOT EXISTS watched boolean NOT NULL DEFAULT true;
ALTER TABLE discovery_leads ADD COLUMN IF NOT EXISTS failure_category text;

-- Preserve link labels for tracker rows that only had a saved application form.
UPDATE jobs SET posting = posting || jsonb_build_object('application_url', url)
WHERE posting->>'tracker_import'='true' AND posting->>'application_url' IS NULL
  AND url ~* '/(apply|application|job/apply/[0-9]+)/?([?#].*)?$';
