CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS profile (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    data jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
    id text PRIMARY KEY,
    name text NOT NULL,
    kind text NOT NULL,
    url text NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS runs (
    id uuid PRIMARY KEY,
    kind text NOT NULL,
    state text NOT NULL DEFAULT 'queued',
    created_at timestamptz NOT NULL DEFAULT now(),
    collection_started_at timestamptz,
    finished_at timestamptz,
    error text,
    sources jsonb NOT NULL DEFAULT '[]',
    seen integer NOT NULL DEFAULT 0,
    new_versions integer NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS runs_recent ON runs ((kind='demo'), created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS runs_search_recent ON runs (created_at DESC, id DESC) WHERE kind='search';
CREATE TABLE IF NOT EXISTS jobs (
    id text PRIMARY KEY,
    title text NOT NULL,
    company text NOT NULL,
    url text NOT NULL,
    current_version text NOT NULL,
    posting jsonb NOT NULL,
    status text NOT NULL DEFAULT 'Not applied yet',
    next_action text
);
CREATE TABLE IF NOT EXISTS employer_exclusions (name text PRIMARY KEY);
CREATE TABLE IF NOT EXISTS known_jobs (id text PRIMARY KEY);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS identity_keys text[];
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS duplicate_of text REFERENCES jobs(id);
CREATE INDEX IF NOT EXISTS jobs_copy_content ON jobs (lower(company), lower(title), md5(posting->>'description'))
    WHERE duplicate_of IS NULL;
CREATE INDEX IF NOT EXISTS jobs_identity_keys ON jobs USING gin (identity_keys) WHERE duplicate_of IS NULL;
CREATE INDEX IF NOT EXISTS jobs_status ON jobs (status) WHERE duplicate_of IS NULL;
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
    hn_id bigint,
    PRIMARY KEY (run_id, url)
);
ALTER TABLE discovery_leads ADD COLUMN IF NOT EXISTS hn_id bigint;
CREATE TABLE IF NOT EXISTS assessment_profiles (
    id bytea PRIMARY KEY,
    data jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS assessments (
    version text PRIMARY KEY,
    job_id text NOT NULL REFERENCES jobs(id),
    run_id uuid REFERENCES runs(id),
    state text NOT NULL DEFAULT 'queued',
    input jsonb NOT NULL CONSTRAINT assessment_input_without_profile CHECK (NOT (input ? 'profile')),
    result jsonb,
    review jsonb,
    attempts integer NOT NULL DEFAULT 0,
    error text
);
ALTER TABLE assessments ADD COLUMN IF NOT EXISTS profile_snapshot_id bytea REFERENCES assessment_profiles(id);
CREATE OR REPLACE VIEW assessment_inputs AS
    SELECT a.version, COALESCE(jsonb_set(a.input, '{profile}', p.data), a.input) AS input
    FROM assessments a LEFT JOIN assessment_profiles p ON p.id=a.profile_snapshot_id;
CREATE TABLE IF NOT EXISTS baseline_ats_inputs (
    version text PRIMARY KEY REFERENCES assessments(version),
    raw jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS assessments_run ON assessments (run_id);
CREATE INDEX IF NOT EXISTS assessments_pending_run ON assessments (run_id) WHERE state IN ('queued','running');
CREATE INDEX IF NOT EXISTS assessments_job ON assessments (job_id);
CREATE TABLE IF NOT EXISTS run_postings (
    run_id uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    job_id text NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    disposition text NOT NULL CHECK (disposition IN ('new', 'updated', 'reused')),
    PRIMARY KEY (run_id, job_id)
);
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
CREATE INDEX IF NOT EXISTS application_events_job ON application_events (job_id, id) INCLUDE (status, recorded_at);
-- One embedded row per distinct fact text and embedding provider.
CREATE TABLE IF NOT EXISTS experience (
    provider text NOT NULL,
    fingerprint text NOT NULL,
    content text NOT NULL,
    search tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    embedding vector(256) NOT NULL,
    PRIMARY KEY (provider, fingerprint)
);

-- Upgrade a database created by the first release. Every statement is a no-op afterwards.
ALTER TABLE runs DROP CONSTRAINT IF EXISTS runs_kind_check;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS collection_started_at timestamptz;
CREATE INDEX IF NOT EXISTS runs_schedule ON runs (kind, (COALESCE(collection_started_at, created_at)));
ALTER TABLE runs DROP COLUMN IF EXISTS lease_until;
ALTER TABLE assessments DROP COLUMN IF EXISTS lease_until;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS next_action text;
ALTER TABLE jobs DROP COLUMN IF EXISTS follow_up_on;
ALTER TABLE jobs DROP COLUMN IF EXISTS updated_at;
ALTER TABLE sources DROP COLUMN IF EXISTS enabled;
DROP TABLE IF EXISTS experience_index, experience_vectors, posting_index;
UPDATE sources SET url=split_part(url,'?',1) WHERE url LIKE '%?%';
UPDATE profile SET data = (data - 'country' - 'salary_reference' - 'salary_preferred') || jsonb_build_object(
    'criteria', COALESCE(data->'criteria', '{}') || jsonb_build_object(
        'salary_reference', data->'salary_reference', 'salary_preferred', data->'salary_preferred'))
WHERE data ? 'salary_reference';
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS restore_override jsonb;

CREATE TABLE IF NOT EXISTS decision_feedback (
    id bigserial PRIMARY KEY,
    job_id text NOT NULL REFERENCES jobs(id),
    version text NOT NULL,
    action text NOT NULL,
    source text NOT NULL,
    reason text NOT NULL DEFAULT '',
    evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
    event_id bigint,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS decision_feedback_job ON decision_feedback (job_id, id);

ALTER TABLE profile ADD COLUMN IF NOT EXISTS search_times text[];
