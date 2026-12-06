CREATE SCHEMA IF NOT EXISTS rolewatch_control;

CREATE TABLE IF NOT EXISTS rolewatch_control.workspaces (
    id uuid NOT NULL,
    auth_subject text NOT NULL,
    email text,
    joined_at timestamptz DEFAULT now(),
    blocked_at timestamptz,
    last_activity_at timestamptz,
    invite_source text,
    CONSTRAINT workspaces_auth_subject_key UNIQUE (auth_subject),
    CONSTRAINT workspaces_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS rolewatch_control.schema_migrations (
    version integer NOT NULL,
    CONSTRAINT schema_migrations_pkey PRIMARY KEY (version)
);

CREATE TABLE IF NOT EXISTS rolewatch_control.invitations (
    email text NOT NULL,
    accepted_by text,
    email_sent_at timestamptz,
    approved_at timestamptz,
    CONSTRAINT invitations_pkey PRIMARY KEY (email),
    CONSTRAINT invitations_accepted_by_fkey FOREIGN KEY (accepted_by) REFERENCES rolewatch_control.workspaces(auth_subject)
);

CREATE TABLE IF NOT EXISTS rolewatch_control.invite_requests (
    email text NOT NULL,
    requested_at timestamptz DEFAULT now() NOT NULL,
    declined_at timestamptz,
    source text,
    notification_due_at timestamptz,
    CONSTRAINT invite_requests_pkey PRIMARY KEY (email)
);

CREATE TABLE IF NOT EXISTS rolewatch_control.provider_usage (
    workspace_id uuid NOT NULL,
    day date NOT NULL,
    provider text NOT NULL,
    calls bigint DEFAULT 0 NOT NULL,
    input_tokens bigint DEFAULT 0 NOT NULL,
    output_tokens bigint DEFAULT 0 NOT NULL,
    estimated_dollars numeric,
    reserved_dollars numeric DEFAULT 0 NOT NULL,
    unreported_dollars numeric DEFAULT 0 NOT NULL,
    CONSTRAINT provider_usage_reserved_dollars_check CHECK ((reserved_dollars >= (0)::numeric)),
    CONSTRAINT provider_usage_unreported_dollars_check CHECK ((unreported_dollars >= (0)::numeric)),
    CONSTRAINT provider_usage_pkey PRIMARY KEY (workspace_id, day, provider),
    CONSTRAINT provider_usage_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id)
);

CREATE TABLE IF NOT EXISTS rolewatch_control.workspace_admin_actions (
    id bigint GENERATED ALWAYS AS IDENTITY,
    workspace_id uuid NOT NULL,
    admin_subject text NOT NULL,
    blocked boolean NOT NULL,
    reason text NOT NULL,
    recorded_at timestamptz NOT NULL,
    CONSTRAINT workspace_admin_actions_pkey PRIMARY KEY (id),
    CONSTRAINT workspace_admin_actions_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id)
);

-- Keep workspace-first URL indexes small, including for multibyte URLs.
CREATE FUNCTION url_digest(url text) RETURNS bytea
    LANGUAGE SQL IMMUTABLE STRICT PARALLEL SAFE
    RETURN sha256(convert_to(url, 'UTF8'));

CREATE TABLE jobs (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    id text NOT NULL,
    title text NOT NULL,
    company text NOT NULL,
    url text NOT NULL,
    url_key bytea GENERATED ALWAYS AS (url_digest(url)) STORED,
    current_version text NOT NULL,
    posting jsonb NOT NULL,
    status text DEFAULT 'Not applied yet' NOT NULL,
    next_action text,
    identity_keys text[],
    duplicate_of text,
    restore_override jsonb,
    previous_assessment_version text,
    posting_location_scope text GENERATED ALWAYS AS ((posting->>'location_scope')) STORED,
    posting_published text GENERATED ALWAYS AS (COALESCE(posting #>> '{raw,publishedAt}', posting #>> '{raw,first_published}')) STORED,
    review_fingerprint text,
    CONSTRAINT jobs_pkey PRIMARY KEY (workspace_id, id),
    CONSTRAINT jobs_duplicate_of_fkey FOREIGN KEY (workspace_id, duplicate_of) REFERENCES jobs(workspace_id, id)
);

CREATE TABLE runs (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    id uuid NOT NULL,
    kind text NOT NULL,
    state text DEFAULT 'queued' NOT NULL,
    created_at timestamptz DEFAULT now() NOT NULL,
    collection_started_at timestamptz,
    finished_at timestamptz,
    error text,
    sources jsonb DEFAULT '[]' NOT NULL,
    seen integer DEFAULT 0 NOT NULL,
    new_versions integer DEFAULT 0 NOT NULL,
    cancelled_after_collection boolean DEFAULT false NOT NULL,
    greenhouse_pay_reads integer DEFAULT 0 NOT NULL,
    start_deadline timestamptz,
    recheck_usage_day date,
    recheck_calls integer DEFAULT 0 NOT NULL,
    CONSTRAINT runs_pkey PRIMARY KEY (workspace_id, id)
);

CREATE TABLE application_events (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    id bigint GENERATED ALWAYS AS IDENTITY,
    job_id text NOT NULL,
    status text NOT NULL,
    recorded_at timestamptz DEFAULT now() NOT NULL,
    closed_at_stage text,
    CONSTRAINT application_events_pkey PRIMARY KEY (workspace_id, id),
    CONSTRAINT application_events_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES jobs(workspace_id, id)
);

CREATE TABLE application_skill_analysis (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    job_id text NOT NULL,
    fingerprint text NOT NULL,
    skills jsonb NOT NULL,
    CONSTRAINT application_skill_analysis_pkey PRIMARY KEY (workspace_id, job_id),
    CONSTRAINT application_skill_analysis_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES jobs(workspace_id, id) ON DELETE CASCADE
);

CREATE TABLE assessments (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    version text NOT NULL,
    job_id text NOT NULL,
    run_id uuid,
    state text DEFAULT 'queued' NOT NULL,
    input jsonb,
    result jsonb,
    review jsonb,
    attempts integer DEFAULT 0 NOT NULL,
    retry_at timestamptz,
    error text,
    had_terminal_failure boolean DEFAULT false NOT NULL,
    budget_deferred boolean DEFAULT false NOT NULL,
    CONSTRAINT assessment_current_employer_locations CHECK (
        NOT COALESCE(input #> '{profile,criteria,employer_locations}'
            ?| ARRAY['LATAM', 'EMEA', 'APAC', 'NORTH_AMERICA'], false)),
    CONSTRAINT assessments_review_recorded CHECK (review IS NULL OR state NOT IN ('queued','running')),
    CONSTRAINT assessments_input_required CHECK (input IS NOT NULL OR (state IN ('cancelled','superseded') AND review IS NULL)),
    CONSTRAINT assessments_pkey PRIMARY KEY (workspace_id, version),
    CONSTRAINT assessments_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES jobs(workspace_id, id),
    CONSTRAINT assessments_run_id_fkey FOREIGN KEY (workspace_id, run_id) REFERENCES runs(workspace_id, id)
);

CREATE TABLE decision_feedback (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    id bigint GENERATED ALWAYS AS IDENTITY,
    job_id text NOT NULL,
    version text NOT NULL,
    action text NOT NULL,
    source text NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    evidence jsonb DEFAULT '{}' NOT NULL,
    event_id bigint,
    created_at timestamptz DEFAULT now() NOT NULL,
    CONSTRAINT decision_feedback_pkey PRIMARY KEY (workspace_id, id),
    CONSTRAINT decision_feedback_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES jobs(workspace_id, id)
);

CREATE TABLE discovery_leads (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    run_id uuid NOT NULL,
    url text NOT NULL,
    url_key bytea GENERATED ALWAYS AS (url_digest(url)) STORED,
    title text NOT NULL,
    highlight text NOT NULL,
    query text NOT NULL,
    board jsonb,
    requisition text,
    state text NOT NULL,
    job_id text,
    error text,
    hn_id bigint,
    failure_category text,
    CONSTRAINT discovery_leads_pkey PRIMARY KEY (workspace_id, run_id, url_key),
    CONSTRAINT discovery_leads_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES jobs(workspace_id, id),
    CONSTRAINT discovery_leads_run_id_fkey FOREIGN KEY (workspace_id, run_id) REFERENCES runs(workspace_id, id) ON DELETE CASCADE
);

CREATE TABLE employer_exclusions (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    name text NOT NULL,
    CONSTRAINT employer_exclusions_pkey PRIMARY KEY (workspace_id, name)
);

CREATE TABLE inbox_revision (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    singleton boolean DEFAULT true NOT NULL,
    revision bigint DEFAULT 0 NOT NULL,
    CONSTRAINT inbox_revision_singleton_check CHECK (singleton),
    CONSTRAINT inbox_revision_pkey PRIMARY KEY (workspace_id, singleton)
);

CREATE TABLE job_sources (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    job_id text NOT NULL,
    source_id text NOT NULL,
    last_seen_at timestamptz DEFAULT now() NOT NULL,
    on_board boolean DEFAULT true NOT NULL,
    last_check_present boolean,
    CONSTRAINT job_sources_pkey PRIMARY KEY (workspace_id, job_id, source_id),
    CONSTRAINT job_sources_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES jobs(workspace_id, id)
);

CREATE TABLE profile (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    singleton boolean DEFAULT true NOT NULL,
    data jsonb NOT NULL,
    CONSTRAINT profile_current_employer_locations CHECK (
        NOT COALESCE(data #> '{criteria,employer_locations}'
            ?| ARRAY['LATAM', 'EMEA', 'APAC', 'NORTH_AMERICA'], false)),
    CONSTRAINT profile_singleton_check CHECK (singleton),
    CONSTRAINT profile_pkey PRIMARY KEY (workspace_id, singleton)
);

CREATE TABLE run_postings (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    run_id uuid NOT NULL,
    job_id text NOT NULL,
    disposition text NOT NULL,
    CONSTRAINT run_postings_disposition_check CHECK (disposition IN ('new','updated','reused')),
    CONSTRAINT run_postings_pkey PRIMARY KEY (workspace_id, run_id, job_id),
    CONSTRAINT run_postings_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES jobs(workspace_id, id) ON DELETE CASCADE,
    CONSTRAINT run_postings_run_id_fkey FOREIGN KEY (workspace_id, run_id) REFERENCES runs(workspace_id, id) ON DELETE CASCADE
);

CREATE TABLE screening_usage (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    day date NOT NULL,
    used integer NOT NULL,
    preferred_attempts integer DEFAULT 0 NOT NULL,
    CONSTRAINT screening_usage_pkey PRIMARY KEY (workspace_id, day)
);

CREATE TABLE sources (
    workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
        REFERENCES rolewatch_control.workspaces(id),
    id text NOT NULL,
    name text NOT NULL,
    kind text NOT NULL,
    url text NOT NULL,
    watched boolean DEFAULT true NOT NULL,
    title_triage jsonb,
    CONSTRAINT sources_pkey PRIMARY KEY (workspace_id, id),
    CONSTRAINT sources_url_key UNIQUE (workspace_id, url)
);

CREATE INDEX IF NOT EXISTS provider_usage_day_provider ON rolewatch_control.provider_usage (day, provider);
CREATE INDEX IF NOT EXISTS workspace_admin_actions_latest ON rolewatch_control.workspace_admin_actions (workspace_id, id DESC);
CREATE INDEX application_events_job ON application_events (workspace_id, job_id, id) INCLUDE (status, recorded_at);
CREATE INDEX assessments_failed_job ON assessments (workspace_id, job_id)
    WHERE state='error' OR had_terminal_failure;
CREATE INDEX assessments_job ON assessments (workspace_id, job_id);
CREATE INDEX assessments_matching_runs ON assessments (workspace_id, run_id)
    WHERE state='complete' AND result->>'outcome' IN ('strong','plausible');
CREATE INDEX assessments_pending_run ON assessments (workspace_id, run_id)
    WHERE state IN ('queued','running');
CREATE INDEX assessments_retirable_input ON assessments (workspace_id, version)
    WHERE input IS NOT NULL AND state IN ('cancelled','superseded') AND review IS NULL;
CREATE INDEX assessments_run ON assessments (workspace_id, run_id);
CREATE INDEX decision_feedback_job ON decision_feedback (workspace_id, job_id, id);
CREATE INDEX discovery_leads_url ON discovery_leads (workspace_id, url_key);
CREATE INDEX job_sources_board ON job_sources (workspace_id, source_id);
CREATE INDEX jobs_copy_content ON jobs (workspace_id, lower(company), lower(title), md5((posting ->> 'description')))
    WHERE duplicate_of IS NULL;
CREATE INDEX jobs_review_fingerprint ON jobs (workspace_id, split_part(review_fingerprint, ':', 1))
    WHERE review_fingerprint IS NOT NULL;
CREATE INDEX jobs_status ON jobs (workspace_id, status)
    WHERE duplicate_of IS NULL;
CREATE INDEX jobs_url ON jobs (workspace_id, url_key)
    WHERE duplicate_of IS NULL;
CREATE INDEX runs_queued_created ON runs (workspace_id, created_at)
    WHERE state='queued';
CREATE INDEX runs_queued_start_deadline ON runs (workspace_id, start_deadline)
    WHERE state='queued' AND collection_started_at IS NULL AND start_deadline IS NOT NULL;
CREATE INDEX runs_recent ON runs (workspace_id, created_at DESC, id DESC)
    WHERE kind IN ('search','live','rescreen');
CREATE INDEX runs_schedule ON runs (workspace_id, kind, COALESCE(collection_started_at, created_at));
CREATE INDEX runs_search_recent ON runs (workspace_id, created_at DESC, id DESC)
    WHERE kind='search';

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='rolewatch_workspace') THEN
        CREATE ROLE rolewatch_workspace NOLOGIN;
    END IF;
    IF EXISTS (
        SELECT FROM pg_roles WHERE rolname='rolewatch_workspace'
        AND (rolsuper OR rolbypassrls OR rolcanlogin OR rolcreaterole OR rolcreatedb OR rolreplication)
    ) OR EXISTS (
        SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member
        WHERE r.rolname='rolewatch_workspace'
    ) THEN
        RAISE EXCEPTION 'rolewatch_workspace must be a restricted role without role memberships';
    END IF;
END
$$;

GRANT rolewatch_workspace TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;
GRANT USAGE ON SCHEMA public, rolewatch_control TO rolewatch_workspace;
GRANT USAGE ON SEQUENCE application_events_id_seq, decision_feedback_id_seq TO rolewatch_workspace;

DO $$
DECLARE
    name text;
BEGIN
    FOREACH name IN ARRAY ARRAY[
        'jobs', 'runs', 'application_events', 'application_skill_analysis', 'assessments',
        'decision_feedback', 'discovery_leads', 'employer_exclusions', 'inbox_revision',
        'job_sources', 'profile', 'run_postings', 'screening_usage', 'sources'
    ]
    LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', name);
        EXECUTE format(
            'CREATE POLICY workspace_rows ON public.%I TO rolewatch_workspace
                 USING (workspace_id = current_setting(''rolewatch.workspace_id'')::uuid)', name);
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON public.%I TO rolewatch_workspace', name);
    END LOOP;
END
$$;

-- Reservation decisions need shared totals and must lock their workspace against blocking.
GRANT SELECT (id, auth_subject, blocked_at, email), UPDATE (last_activity_at, email)
    ON rolewatch_control.workspaces TO rolewatch_workspace;
ALTER TABLE rolewatch_control.workspaces ENABLE ROW LEVEL SECURITY;
CREATE POLICY workspace_registry_read ON rolewatch_control.workspaces
    FOR SELECT TO rolewatch_workspace USING (true);
CREATE POLICY workspace_activity ON rolewatch_control.workspaces
    FOR UPDATE TO rolewatch_workspace USING (id = current_setting('rolewatch.workspace_id')::uuid);

GRANT SELECT, INSERT, UPDATE ON rolewatch_control.provider_usage TO rolewatch_workspace;
ALTER TABLE rolewatch_control.provider_usage ENABLE ROW LEVEL SECURITY;
CREATE POLICY shared_provider_usage ON rolewatch_control.provider_usage
    FOR SELECT TO rolewatch_workspace USING (true);
CREATE POLICY workspace_reserve ON rolewatch_control.provider_usage
    FOR INSERT TO rolewatch_workspace WITH CHECK (workspace_id = current_setting('rolewatch.workspace_id')::uuid);
CREATE POLICY workspace_settle ON rolewatch_control.provider_usage
    FOR UPDATE TO rolewatch_workspace USING (workspace_id = current_setting('rolewatch.workspace_id')::uuid);
