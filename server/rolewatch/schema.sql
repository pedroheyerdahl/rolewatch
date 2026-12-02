CREATE TABLE IF NOT EXISTS profile (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    data jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
    id text PRIMARY KEY,
    name text NOT NULL,
    kind text NOT NULL,
    url text NOT NULL UNIQUE,
    watched boolean NOT NULL DEFAULT true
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
CREATE INDEX IF NOT EXISTS runs_queued_created ON runs (created_at) WHERE state='queued';
CREATE TABLE IF NOT EXISTS jobs (
    id text PRIMARY KEY,
    title text NOT NULL,
    company text NOT NULL,
    url text NOT NULL,
    current_version text NOT NULL,
    posting jsonb NOT NULL,
    status text NOT NULL DEFAULT 'Not applied yet',
    next_action text,
    identity_keys text[],
    duplicate_of text REFERENCES jobs(id),
    restore_override jsonb
);
CREATE TABLE IF NOT EXISTS employer_exclusions (name text PRIMARY KEY);
CREATE TABLE IF NOT EXISTS known_jobs (id text PRIMARY KEY);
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
    failure_category text,
    PRIMARY KEY (run_id, url)
);
CREATE TABLE IF NOT EXISTS assessments (
    version text PRIMARY KEY,
    job_id text NOT NULL REFERENCES jobs(id),
    run_id uuid REFERENCES runs(id),
    state text NOT NULL DEFAULT 'queued',
    input jsonb NOT NULL,
    result jsonb,
    review jsonb,
    attempts integer NOT NULL DEFAULT 0,
    retry_at timestamptz,
    error text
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
CREATE INDEX IF NOT EXISTS runs_schedule ON runs (kind, (COALESCE(collection_started_at, created_at)));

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
