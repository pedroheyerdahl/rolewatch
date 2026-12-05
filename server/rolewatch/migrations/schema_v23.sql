ALTER TABLE runs ADD COLUMN start_deadline timestamptz;

CREATE INDEX IF NOT EXISTS runs_queued_start_deadline ON runs (start_deadline)
    WHERE state='queued' AND collection_started_at IS NULL AND start_deadline IS NOT NULL;
