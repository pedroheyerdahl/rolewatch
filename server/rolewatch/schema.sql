CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS profile (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    data jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
    id text PRIMARY KEY,
    name text NOT NULL,
    kind text NOT NULL,
    url text NOT NULL UNIQUE,
    enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS runs (
    id uuid PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('demo', 'live', 'discovery', 'search')),
    state text NOT NULL DEFAULT 'queued',
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    lease_until timestamptz,
    error text,
    sources jsonb NOT NULL DEFAULT '[]',
    seen integer NOT NULL DEFAULT 0,
    new_versions integer NOT NULL DEFAULT 0
);
-- Upgrade existing local volumes without changing prior runs.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='runs'::regclass
                   AND conname='runs_kind_check' AND pg_get_constraintdef(oid) LIKE '%search%') THEN
        ALTER TABLE runs DROP CONSTRAINT IF EXISTS runs_kind_check;
        ALTER TABLE runs ADD CONSTRAINT runs_kind_check CHECK (kind IN ('demo', 'live', 'discovery', 'search'));
    END IF;
END $$;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS search_plan jsonb;
CREATE TABLE IF NOT EXISTS jobs (
    id text PRIMARY KEY,
    title text NOT NULL,
    company text NOT NULL,
    url text NOT NULL,
    current_version text NOT NULL,
    posting jsonb NOT NULL,
    status text NOT NULL DEFAULT 'Not applied yet',
    updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS next_action text;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS follow_up_on date;
CREATE TABLE IF NOT EXISTS employer_exclusions (name text PRIMARY KEY);
CREATE TABLE IF NOT EXISTS known_jobs (id text PRIMARY KEY);
CREATE TABLE IF NOT EXISTS discovery_leads (
    run_id uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    url text NOT NULL,
    title text NOT NULL,
    highlight text NOT NULL,
    query text NOT NULL,
    board jsonb,
    requisition text,
    state text NOT NULL,
    job_id text REFERENCES jobs(id),
    error text,
    PRIMARY KEY (run_id, url)
);
CREATE TABLE IF NOT EXISTS assessments (
    version text PRIMARY KEY,
    job_id text NOT NULL REFERENCES jobs(id),
    run_id uuid REFERENCES runs(id),
    state text NOT NULL DEFAULT 'queued',
    lease_until timestamptz,
    input jsonb NOT NULL,
    result jsonb,
    review jsonb,
    attempts integer NOT NULL DEFAULT 0,
    error text
);
CREATE INDEX IF NOT EXISTS assessments_queue ON assessments (state, lease_until);
CREATE INDEX IF NOT EXISTS assessments_run ON assessments (run_id);
CREATE INDEX IF NOT EXISTS assessments_job ON assessments (job_id);
CREATE TABLE IF NOT EXISTS job_sources (
    job_id text NOT NULL REFERENCES jobs(id),
    source_id text NOT NULL,
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    on_board boolean NOT NULL DEFAULT true,
    PRIMARY KEY (job_id, source_id)
);
CREATE INDEX IF NOT EXISTS job_sources_board ON job_sources (source_id);
CREATE TABLE IF NOT EXISTS application_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id text NOT NULL REFERENCES jobs(id),
    status text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS experience_index (
    namespace text NOT NULL,
    fact_id text NOT NULL,
    content text NOT NULL,
    search tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    embedding vector(256) NOT NULL,
    PRIMARY KEY (namespace, fact_id)
);
CREATE INDEX IF NOT EXISTS experience_search ON experience_index USING gin(search);
CREATE TABLE IF NOT EXISTS experience_vectors (
    provider text NOT NULL,
    fingerprint text NOT NULL,
    embedding vector(256) NOT NULL,
    PRIMARY KEY (provider, fingerprint)
);
