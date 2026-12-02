ALTER TABLE assessments ADD COLUMN IF NOT EXISTS retry_at timestamptz;
