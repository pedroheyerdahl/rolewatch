ALTER TABLE assessments ADD COLUMN had_terminal_failure boolean NOT NULL DEFAULT false;

UPDATE assessments SET had_terminal_failure=true WHERE state='error';

CREATE INDEX assessments_failed_job ON assessments (job_id) WHERE state='error' OR had_terminal_failure;
