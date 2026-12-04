CREATE TABLE application_skill_analysis (
    job_id text PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    fingerprint text NOT NULL,
    skills jsonb NOT NULL
);
