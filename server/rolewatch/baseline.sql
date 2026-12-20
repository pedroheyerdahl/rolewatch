-- The schema at version 78, which replaced the migrations before it (store.BASELINE).
-- Generated from a database migrated to 78 with `pg_dump --schema-only --no-owner`, without its SET lines and
-- comments, and checked equal to production's. Never edit it: append a migration to store.MIGRATIONS instead.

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

CREATE SCHEMA rolewatch_control;

CREATE SCHEMA rolewatch_index;

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

CREATE FUNCTION rolewatch_index.stamp_saved_xid() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            NEW.saved_xid := pg_current_xact_id();
            RETURN NEW;
        END $$;

CREATE TABLE public.application_events (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    id bigint NOT NULL,
    job_id text NOT NULL,
    status text NOT NULL,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL,
    closed_at_stage text
);

ALTER TABLE public.application_events ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.application_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.application_skill_analysis (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    job_id text NOT NULL,
    fingerprint text NOT NULL,
    skills jsonb NOT NULL
);

CREATE TABLE public.assessments (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    version text NOT NULL,
    job_id text NOT NULL,
    run_id uuid,
    state text DEFAULT 'queued'::text NOT NULL,
    input jsonb,
    result jsonb,
    review jsonb,
    attempts integer DEFAULT 0 NOT NULL,
    retry_at timestamp with time zone,
    error text,
    budget_deferred boolean DEFAULT false NOT NULL,
    worker_id uuid,
    claim_id uuid,
    lease_expires_at timestamp with time zone,
    description_digest bytea,
    priority_requested boolean DEFAULT false NOT NULL,
    CONSTRAINT assessments_description_is_a_text CHECK ((NOT COALESCE(((input -> 'posting'::text) ? 'description'::text), false))),
    CONSTRAINT assessments_input_required CHECK (((input IS NOT NULL) OR ((state = ANY (ARRAY['cancelled'::text, 'superseded'::text])) AND (review IS NULL)))),
    CONSTRAINT assessments_review_recorded CHECK (((review IS NULL) OR (state <> ALL (ARRAY['queued'::text, 'running'::text]))))
);

CREATE TABLE public.covered_companies (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    key text NOT NULL,
    name text NOT NULL,
    added_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.decision_feedback (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    id bigint NOT NULL,
    job_id text NOT NULL,
    version text NOT NULL,
    action text NOT NULL,
    source text NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    evidence jsonb DEFAULT '{}'::jsonb NOT NULL,
    event_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

ALTER TABLE public.decision_feedback ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.decision_feedback_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE public.employer_exclusions (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    key text NOT NULL,
    label text NOT NULL
);

CREATE TABLE public.inbox_revision (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    singleton boolean DEFAULT true NOT NULL,
    revision bigint DEFAULT 0 NOT NULL,
    CONSTRAINT inbox_revision_singleton_check CHECK (singleton)
);

CREATE TABLE public.index_job_openings (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    job_id text NOT NULL,
    opening_id bigint NOT NULL,
    ranked boolean DEFAULT true NOT NULL
);

CREATE TABLE public.index_match_title_triage (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    cache jsonb
);

CREATE TABLE public.job_sources (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    job_id text NOT NULL,
    source_id text NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    on_board boolean DEFAULT true NOT NULL,
    last_check_present boolean
);

CREATE TABLE public.jobs (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    id text NOT NULL,
    title text NOT NULL,
    company text NOT NULL,
    url text NOT NULL,
    current_version text NOT NULL,
    posting jsonb NOT NULL,
    status text DEFAULT 'Not applied yet'::text NOT NULL,
    next_action text,
    identity_keys text[],
    duplicate_of text,
    restore_override jsonb,
    previous_assessment_version text,
    posting_published text,
    review_fingerprint text,
    posting_clicked_at timestamp with time zone,
    application_prompt_dismissed boolean DEFAULT false NOT NULL,
    posting_first_opened_at timestamp with time zone,
    surfaced_at timestamp with time zone,
    employer_key text,
    description_digest bytea,
    CONSTRAINT jobs_description_is_a_text CHECK ((NOT (posting ? 'description'::text)))
);

CREATE TABLE public.profile (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    singleton boolean DEFAULT true NOT NULL,
    data jsonb NOT NULL,
    CONSTRAINT profile_singleton_check CHECK (singleton)
);

CREATE TABLE public.run_postings (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    run_id uuid NOT NULL,
    job_id text NOT NULL,
    disposition text NOT NULL,
    CONSTRAINT run_postings_disposition_check CHECK ((disposition = ANY (ARRAY['new'::text, 'updated'::text, 'reused'::text])))
);

CREATE TABLE public.run_steps (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    run_id uuid NOT NULL,
    step_id text NOT NULL,
    "position" bigint NOT NULL,
    name text NOT NULL,
    state text NOT NULL,
    stage text,
    seen integer DEFAULT 0 NOT NULL,
    error text,
    category text
);

CREATE TABLE public.runs (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    id uuid NOT NULL,
    kind text NOT NULL,
    state text DEFAULT 'queued'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    collection_started_at timestamp with time zone,
    finished_at timestamp with time zone,
    error text,
    seen integer DEFAULT 0 NOT NULL,
    new_versions integer DEFAULT 0 NOT NULL,
    cancelled_after_collection boolean DEFAULT false NOT NULL,
    scheduled_for timestamp with time zone,
    worker_id uuid,
    claim_id uuid,
    lease_expires_at timestamp with time zone,
    pending_ranking_stops jsonb DEFAULT '{}'::jsonb NOT NULL
);

CREATE TABLE public.screening_profiles (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    digest text NOT NULL,
    profile jsonb NOT NULL
);

CREATE TABLE public.screening_replies (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    step_digest text NOT NULL,
    input_digest text NOT NULL,
    reply jsonb NOT NULL,
    used_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.sources (
    workspace_id uuid DEFAULT (current_setting('rolewatch.workspace_id'::text))::uuid NOT NULL,
    id text NOT NULL,
    name text NOT NULL,
    kind text NOT NULL,
    url text NOT NULL,
    watched boolean DEFAULT true NOT NULL
);

CREATE TABLE rolewatch_control.daily_budgets (
    workspace_id uuid NOT NULL,
    day date NOT NULL,
    budget text NOT NULL,
    reserved_dollars numeric DEFAULT 0 NOT NULL,
    spent_dollars numeric DEFAULT 0 NOT NULL,
    CONSTRAINT daily_budgets_reserved_dollars_check CHECK ((reserved_dollars >= (0)::numeric))
);

CREATE TABLE rolewatch_control.guest_previews (
    id uuid NOT NULL,
    profile jsonb NOT NULL,
    criteria jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    match_lease_expires_at timestamp with time zone
);

CREATE TABLE rolewatch_control.invitations (
    email text NOT NULL,
    accepted_by text,
    email_sent_at timestamp with time zone,
    approved_at timestamp with time zone
);

CREATE TABLE rolewatch_control.invite_requests (
    email text NOT NULL,
    requested_at timestamp with time zone DEFAULT now() NOT NULL,
    declined_at timestamp with time zone,
    source text,
    notification_due_at timestamp with time zone,
    notification_retry_at timestamp with time zone
);

CREATE TABLE rolewatch_control.product_feedback (
    id bigint NOT NULL,
    submission_id uuid NOT NULL,
    message text NOT NULL,
    received_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT product_feedback_message_check CHECK (((char_length(message) >= 1) AND (char_length(message) <= 2000)))
);

ALTER TABLE rolewatch_control.product_feedback ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME rolewatch_control.product_feedback_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE rolewatch_control.provider_usage (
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
    CONSTRAINT provider_usage_unreported_dollars_check CHECK ((unreported_dollars >= (0)::numeric))
);

CREATE TABLE rolewatch_control.schema_migrations (
    version integer NOT NULL
);

CREATE TABLE rolewatch_control.stops (
    id bigint NOT NULL,
    day date NOT NULL,
    kind text NOT NULL,
    reason text NOT NULL,
    workspace_id uuid,
    urgent boolean NOT NULL,
    first_at timestamp with time zone DEFAULT now() NOT NULL,
    alerted_at timestamp with time zone,
    digested_at timestamp with time zone
);

ALTER TABLE rolewatch_control.stops ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME rolewatch_control.stops_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE rolewatch_control.workspace_admin_actions (
    id bigint NOT NULL,
    workspace_id uuid NOT NULL,
    admin_subject text NOT NULL,
    blocked boolean NOT NULL,
    reason text NOT NULL,
    recorded_at timestamp with time zone NOT NULL
);

ALTER TABLE rolewatch_control.workspace_admin_actions ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME rolewatch_control.workspace_admin_actions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE rolewatch_control.workspaces (
    id uuid NOT NULL,
    auth_subject text NOT NULL,
    email text,
    joined_at timestamp with time zone DEFAULT now(),
    blocked_at timestamp with time zone,
    last_activity_at timestamp with time zone,
    invite_source text,
    last_worker_heartbeat_at timestamp with time zone,
    last_assessment_claim_at timestamp with time zone,
    locale text,
    first_matches_email_due_at timestamp with time zone,
    first_matches_emailed_at timestamp with time zone,
    product_feedback_seen_id bigint DEFAULT 0 NOT NULL,
    first_matches_email_retry_at timestamp with time zone,
    inbox_visited_at timestamp with time zone,
    previous_inbox_visit_at timestamp with time zone
);

CREATE TABLE rolewatch_index.board_facts_reader (
    singleton boolean DEFAULT true NOT NULL,
    revision text NOT NULL,
    CONSTRAINT board_facts_reader_singleton_check CHECK (singleton)
);

CREATE TABLE rolewatch_index.coverage_scorecards (
    id bigint NOT NULL,
    sample text NOT NULL,
    crawl_run_id bigint,
    scorecard jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

ALTER TABLE rolewatch_index.coverage_scorecards ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME rolewatch_index.coverage_scorecards_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE rolewatch_index.crawl_runs (
    id bigint NOT NULL,
    slot timestamp with time zone NOT NULL,
    state text DEFAULT 'queued'::text NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    worker_id uuid,
    claim_id uuid,
    lease_expires_at timestamp with time zone,
    source_ids bigint[],
    summary jsonb,
    scope text DEFAULT 'boards'::text NOT NULL,
    CONSTRAINT crawl_runs_scope_check CHECK ((scope = ANY (ARRAY['boards'::text, 'slow'::text, 'workday'::text]))),
    CONSTRAINT crawl_runs_state_check CHECK ((state = ANY (ARRAY['queued'::text, 'running'::text, 'complete'::text, 'failed'::text])))
);

COMMENT ON COLUMN rolewatch_index.crawl_runs.source_ids IS 'The sources an on-demand run crawls. NULL for a scheduled crawl of every active source.';

COMMENT ON COLUMN rolewatch_index.crawl_runs.scope IS 'What a scheduled run reads: the boards, the slow sites (index_store.SLOW_KINDS) or Workday. A slow sites or Workday run reads the least recently read sites first and hands over to the next slot''s run when that slot comes.';

ALTER TABLE rolewatch_index.crawl_runs ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME rolewatch_index.crawl_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE rolewatch_index.crawl_steps (
    run_id bigint NOT NULL,
    source_id bigint NOT NULL,
    state text NOT NULL,
    seen integer DEFAULT 0 NOT NULL,
    new_openings integer DEFAULT 0 NOT NULL,
    new_versions integer DEFAULT 0 NOT NULL,
    closed integer DEFAULT 0 NOT NULL,
    error text,
    duration_ms integer,
    finished_at timestamp with time zone DEFAULT now() NOT NULL,
    write_ms integer,
    CONSTRAINT crawl_steps_state_check CHECK ((state = ANY (ARRAY['complete'::text, 'partial'::text, 'error'::text])))
);

CREATE TABLE rolewatch_index.dedup_decisions (
    opening_id bigint NOT NULL,
    other_id bigint NOT NULL,
    verdict text NOT NULL,
    method text NOT NULL,
    evidence jsonb NOT NULL,
    decided_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT dedup_decisions_verdict_check CHECK ((verdict = ANY (ARRAY['same'::text, 'different'::text, 'unclear'::text])))
);

CREATE TABLE rolewatch_index.discovery_employers (
    employer_key text NOT NULL,
    employer text NOT NULL,
    evidence text NOT NULL,
    attempts integer DEFAULT 1 NOT NULL,
    retry_at timestamp with time zone NOT NULL
);

CREATE TABLE rolewatch_index.discovery_searches (
    id bigint NOT NULL,
    query text NOT NULL,
    scope text NOT NULL,
    results integer NOT NULL,
    candidates integer NOT NULL,
    new_sources integer NOT NULL,
    searched_at timestamp with time zone DEFAULT now() NOT NULL,
    source_ids bigint[],
    crawl text,
    pending_links jsonb,
    CONSTRAINT discovery_searches_scope_check CHECK ((scope = ANY (ARRAY['ats'::text, 'web'::text, 'employer'::text, 'demand'::text])))
);

ALTER TABLE rolewatch_index.discovery_searches ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME rolewatch_index.discovery_searches_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE rolewatch_index.embeddings (
    text_digest text NOT NULL,
    model text NOT NULL,
    embedding public.halfvec NOT NULL
);

CREATE TABLE rolewatch_index.employer_pages (
    page_key text NOT NULL,
    pages jsonb NOT NULL,
    saved_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE rolewatch_index.employers (
    key text NOT NULL,
    name text NOT NULL,
    quality smallint NOT NULL
);

CREATE TABLE rolewatch_index.extractors (
    source_id bigint NOT NULL,
    sample_urls text[] NOT NULL,
    spec jsonb,
    needs_generation boolean DEFAULT true NOT NULL,
    generate_after timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE rolewatch_index.feed_files (
    id bigint NOT NULL,
    dataset text NOT NULL,
    published date NOT NULL,
    url text NOT NULL,
    sha256 text NOT NULL,
    snapshot_at timestamp with time zone,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    summary jsonb,
    saved_groups integer DEFAULT 0 NOT NULL
);

COMMENT ON TABLE rolewatch_index.feed_files IS 'Each daily dataset file the index imported, pinned by its hash, with what it added and left out.';

COMMENT ON COLUMN rolewatch_index.feed_files.saved_groups IS 'Row groups of the file saved so far, in file order; an import resumes after them.';

ALTER TABLE rolewatch_index.feed_files ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME rolewatch_index.feed_files_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE rolewatch_index.harvest_reads (
    crawl text NOT NULL,
    url text NOT NULL,
    outcome text NOT NULL
);

COMMENT ON TABLE rolewatch_index.harvest_reads IS 'Each candidate an unfinished harvest or discovery day already decided, so a restarted run resumes instead of reading every candidate again. A completed run deletes its rows.';

CREATE TABLE rolewatch_index.harvest_rejections (
    url text NOT NULL,
    kind text NOT NULL,
    reason text NOT NULL,
    crawl text NOT NULL,
    rejected_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE rolewatch_index.harvests (
    crawl text NOT NULL,
    state text DEFAULT 'running'::text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    heartbeat_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    report jsonb,
    CONSTRAINT harvests_state_check CHECK ((state = ANY (ARRAY['running'::text, 'complete'::text, 'failed'::text])))
);

CREATE TABLE rolewatch_index.leads (
    source_id bigint NOT NULL,
    key text NOT NULL,
    url text NOT NULL,
    employer text NOT NULL,
    title text NOT NULL,
    application_url text,
    first_seen timestamp with time zone DEFAULT now() NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL,
    detail_read_at timestamp with time zone DEFAULT now() NOT NULL,
    valid_through text
);

COMMENT ON COLUMN rolewatch_index.leads.detail_read_at IS 'When a crawl last fetched this ad''s page. An aggregator rereads it once it is 5 days old.';

CREATE TABLE rolewatch_index.location_keys (
    opening_id bigint NOT NULL,
    version text NOT NULL,
    revision text NOT NULL,
    read_digests text[] NOT NULL,
    reads_saved timestamp with time zone[] NOT NULL,
    keys text[],
    confirmed text[] DEFAULT '{}'::text[] NOT NULL,
    snapshot_xmin xid8 DEFAULT '0'::xid8 NOT NULL
);

CREATE TABLE rolewatch_index.location_keys_scan (
    id boolean DEFAULT true NOT NULL,
    scan_id uuid NOT NULL,
    snapshot_xmin xid8 NOT NULL,
    CONSTRAINT location_keys_scan_id_check CHECK (id)
);

CREATE TABLE rolewatch_index.opening_merges (
    id bigint NOT NULL,
    opening_id bigint NOT NULL,
    into_id bigint NOT NULL,
    method text NOT NULL,
    evidence jsonb NOT NULL,
    keys_added text[] NOT NULL,
    posting_keys text[] NOT NULL,
    merged_at timestamp with time zone DEFAULT now() NOT NULL,
    reversed_at timestamp with time zone,
    CONSTRAINT opening_merges_method_check CHECK ((method = ANY (ARRAY['identity_key'::text, 'similarity'::text, 'model'::text])))
);

ALTER TABLE rolewatch_index.opening_merges ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME rolewatch_index.opening_merges_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE rolewatch_index.openings (
    id bigint NOT NULL,
    identity_keys text[] NOT NULL,
    title text NOT NULL,
    current_version text NOT NULL,
    state text DEFAULT 'open'::text NOT NULL,
    first_seen timestamp with time zone DEFAULT now() NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL,
    closed_at timestamp with time zone,
    published_at timestamp with time zone,
    merged_into bigint,
    dedup_checked_at timestamp with time zone,
    employer_key text,
    role_key text,
    signed_version text,
    city_keys text[] DEFAULT '{}'::text[] NOT NULL,
    country_keys text[] DEFAULT '{}'::text[] NOT NULL,
    CONSTRAINT openings_state_check CHECK ((state = ANY (ARRAY['open'::text, 'closed'::text, 'merged'::text])))
);

ALTER TABLE rolewatch_index.openings ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME rolewatch_index.openings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE rolewatch_index.pages_without_posting (
    source_id bigint NOT NULL,
    key text NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL,
    retry boolean DEFAULT false NOT NULL
);

COMMENT ON COLUMN rolewatch_index.pages_without_posting.retry IS 'The page''s last read failed in passing (network, 5xx, 429, a cut reply), so the next crawl retries it from a bounded share of the read''s new-page budget instead of waiting like a page without a posting.';

CREATE TABLE rolewatch_index.posting_presence (
    source_id bigint NOT NULL,
    posting_key text NOT NULL,
    opening_id bigint NOT NULL,
    version text NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL,
    present boolean DEFAULT true NOT NULL,
    detail_read_at timestamp with time zone DEFAULT now() NOT NULL,
    feed_missing_since timestamp with time zone,
    check_due_at timestamp with time zone,
    feed_first_seen timestamp with time zone,
    read_first_seen timestamp with time zone,
    feed_owned boolean DEFAULT false NOT NULL,
    feed_misses smallint DEFAULT 0 NOT NULL,
    exact_checked_at timestamp with time zone
);

COMMENT ON COLUMN rolewatch_index.posting_presence.detail_read_at IS 'When a crawl last fetched this posting''s details. A detail board rereads them once they are 5 days old.';

COMMENT ON COLUMN rolewatch_index.posting_presence.feed_missing_since IS 'The snapshot of the first daily dataset file in a row whose rows for this site left the posting out. A present posting is a closure candidate; one the third such file closed reopens when a file lists it.';

COMMENT ON COLUMN rolewatch_index.posting_presence.check_due_at IS 'When a closure candidate became due an on-demand check, because it passed a workspace cut or sits in an inbox. The Workday run checks these first.';

COMMENT ON COLUMN rolewatch_index.posting_presence.feed_first_seen IS 'When a daily dataset file first saw the posting, so coverage can tell the file''s share from our reads''.';

COMMENT ON COLUMN rolewatch_index.posting_presence.read_first_seen IS 'When a read of our own first saw the posting after this column existed.';

COMMENT ON COLUMN rolewatch_index.posting_presence.feed_owned IS 'A daily dataset file saved the posting and no read of ours has saved it since, so the file may update its text. Postings saved before this column came from our reads.';

COMMENT ON COLUMN rolewatch_index.posting_presence.feed_misses IS 'Daily dataset files in a row that read the site and left the posting out; the third closes it.';

COMMENT ON COLUMN rolewatch_index.posting_presence.exact_checked_at IS 'When the last authoritative Workday closure check began, whether it found the posting live or gone.';

CREATE TABLE rolewatch_index.posting_versions (
    opening_id bigint NOT NULL,
    version text NOT NULL,
    posting jsonb NOT NULL,
    source_id bigint NOT NULL,
    seen_at timestamp with time zone DEFAULT now() NOT NULL,
    embedding_key text NOT NULL,
    read_digest text NOT NULL,
    description_digest bytea
);

CREATE TABLE rolewatch_index.read_demand (
    opening_id bigint NOT NULL,
    version text NOT NULL,
    demanded_at timestamp with time zone DEFAULT now() NOT NULL,
    free_checked_at timestamp with time zone,
    detail_selected_at timestamp with time zone
);

CREATE TABLE rolewatch_index.saved_facts (
    step_digest text NOT NULL,
    read_digest text NOT NULL,
    facts jsonb NOT NULL,
    saved_at timestamp with time zone DEFAULT now() NOT NULL,
    saved_xid xid8 DEFAULT pg_current_xact_id() NOT NULL,
    reading_digest text,
    reading jsonb
);

COMMENT ON COLUMN rolewatch_index.saved_facts.reading IS 'The model''s reply the facts were grounded from, under the step''s digest without its grounding refs (ai_steps.reading_digests). Passages the description holds are kept as {"$at": [start, end]} spans (description_facts.kept_reading). Null on reads saved before 2026-12-11 and on steps that keep none.';

CREATE TABLE rolewatch_index.sources (
    id bigint NOT NULL,
    kind text NOT NULL,
    url text NOT NULL,
    employer text NOT NULL,
    origin text NOT NULL,
    state text DEFAULT 'active'::text NOT NULL,
    consecutive_failures integer DEFAULT 0 NOT NULL,
    last_complete_read timestamp with time zone,
    last_yield integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    aggregator boolean DEFAULT false NOT NULL,
    read_started_at timestamp with time zone,
    feed_read_at timestamp with time zone,
    pending_closure text,
    last_watched_read timestamp with time zone,
    last_read_complete boolean,
    CONSTRAINT sources_origin_check CHECK ((origin = ANY (ARRAY['workspace'::text, 'harvest'::text, 'discovery'::text, 'feed'::text, 'workday_feed'::text]))),
    CONSTRAINT sources_state_check CHECK ((state = ANY (ARRAY['active'::text, 'paused'::text, 'retired'::text])))
);

COMMENT ON COLUMN rolewatch_index.sources.read_started_at IS 'When the read last saved for this board began. An older read, from an overlapping run, is not saved.';

COMMENT ON COLUMN rolewatch_index.sources.feed_read_at IS 'The snapshot of the latest daily dataset file that read this site. Our own reads go to the sites it does not cover first.';

ALTER TABLE rolewatch_index.sources ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME rolewatch_index.sources_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE rolewatch_index.text_dictionaries (
    id bigint NOT NULL,
    body bytea NOT NULL,
    trained_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE rolewatch_index.texts (
    digest bytea NOT NULL,
    body bytea NOT NULL
);
ALTER TABLE ONLY rolewatch_index.texts ALTER COLUMN body SET STORAGE EXTERNAL;

CREATE TABLE rolewatch_index.version_board_facts (
    version text NOT NULL,
    opening_id bigint NOT NULL,
    revision text NOT NULL,
    facts jsonb NOT NULL,
    location_digest text,
    location_checked text
);

COMMENT ON COLUMN rolewatch_index.version_board_facts.location_checked IS 'The location step digest at which code checked this version and could not settle its location.';

CREATE TABLE rolewatch_index.workday_details (
    version text NOT NULL,
    due_at timestamp with time zone DEFAULT now(),
    failures integer DEFAULT 0 NOT NULL,
    page jsonb,
    expires_at timestamp with time zone DEFAULT (now() + '15 days'::interval) NOT NULL
);

ALTER TABLE ONLY public.application_events
    ADD CONSTRAINT application_events_pkey PRIMARY KEY (workspace_id, id);

ALTER TABLE ONLY public.application_skill_analysis
    ADD CONSTRAINT application_skill_analysis_pkey PRIMARY KEY (workspace_id, job_id);

ALTER TABLE ONLY public.assessments
    ADD CONSTRAINT assessments_pkey PRIMARY KEY (workspace_id, version);

ALTER TABLE ONLY public.covered_companies
    ADD CONSTRAINT covered_companies_pkey PRIMARY KEY (workspace_id, key);

ALTER TABLE ONLY public.decision_feedback
    ADD CONSTRAINT decision_feedback_pkey PRIMARY KEY (workspace_id, id);

ALTER TABLE ONLY public.employer_exclusions
    ADD CONSTRAINT employer_exclusions_pkey PRIMARY KEY (workspace_id, key);

ALTER TABLE ONLY public.inbox_revision
    ADD CONSTRAINT inbox_revision_pkey PRIMARY KEY (workspace_id, singleton);

ALTER TABLE ONLY public.index_job_openings
    ADD CONSTRAINT index_job_openings_pkey PRIMARY KEY (workspace_id, job_id, opening_id);

ALTER TABLE ONLY public.index_match_title_triage
    ADD CONSTRAINT index_match_title_triage_pkey PRIMARY KEY (workspace_id);

ALTER TABLE ONLY public.job_sources
    ADD CONSTRAINT job_sources_pkey PRIMARY KEY (workspace_id, job_id, source_id);

ALTER TABLE ONLY public.jobs
    ADD CONSTRAINT jobs_pkey PRIMARY KEY (workspace_id, id);

ALTER TABLE ONLY public.profile
    ADD CONSTRAINT profile_pkey PRIMARY KEY (workspace_id, singleton);

ALTER TABLE ONLY public.run_postings
    ADD CONSTRAINT run_postings_pkey PRIMARY KEY (workspace_id, run_id, job_id);

ALTER TABLE ONLY public.run_steps
    ADD CONSTRAINT run_steps_pkey PRIMARY KEY (workspace_id, run_id, step_id);

ALTER TABLE ONLY public.run_steps
    ADD CONSTRAINT run_steps_workspace_id_run_id_position_key UNIQUE (workspace_id, run_id, "position");

ALTER TABLE ONLY public.runs
    ADD CONSTRAINT runs_pkey PRIMARY KEY (workspace_id, id);

ALTER TABLE ONLY public.screening_profiles
    ADD CONSTRAINT screening_profiles_pkey PRIMARY KEY (workspace_id, digest);

ALTER TABLE ONLY public.screening_replies
    ADD CONSTRAINT screening_replies_pkey PRIMARY KEY (workspace_id, step_digest, input_digest);

ALTER TABLE ONLY public.sources
    ADD CONSTRAINT sources_pkey PRIMARY KEY (workspace_id, id);

ALTER TABLE ONLY public.sources
    ADD CONSTRAINT sources_url_key UNIQUE (workspace_id, url);

ALTER TABLE ONLY rolewatch_control.daily_budgets
    ADD CONSTRAINT daily_budgets_pkey PRIMARY KEY (workspace_id, day, budget);

ALTER TABLE ONLY rolewatch_control.guest_previews
    ADD CONSTRAINT guest_previews_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_control.invitations
    ADD CONSTRAINT invitations_pkey PRIMARY KEY (email);

ALTER TABLE ONLY rolewatch_control.invite_requests
    ADD CONSTRAINT invite_requests_pkey PRIMARY KEY (email);

ALTER TABLE ONLY rolewatch_control.product_feedback
    ADD CONSTRAINT product_feedback_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_control.product_feedback
    ADD CONSTRAINT product_feedback_submission_id_key UNIQUE (submission_id);

ALTER TABLE ONLY rolewatch_control.provider_usage
    ADD CONSTRAINT provider_usage_pkey PRIMARY KEY (workspace_id, day, provider);

ALTER TABLE ONLY rolewatch_control.schema_migrations
    ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (version);

ALTER TABLE ONLY rolewatch_control.stops
    ADD CONSTRAINT stops_day_kind_reason_workspace_id_key UNIQUE NULLS NOT DISTINCT (day, kind, reason, workspace_id);

ALTER TABLE ONLY rolewatch_control.stops
    ADD CONSTRAINT stops_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_control.workspace_admin_actions
    ADD CONSTRAINT workspace_admin_actions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_control.workspaces
    ADD CONSTRAINT workspaces_auth_subject_key UNIQUE (auth_subject);

ALTER TABLE ONLY rolewatch_control.workspaces
    ADD CONSTRAINT workspaces_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_index.board_facts_reader
    ADD CONSTRAINT board_facts_reader_pkey PRIMARY KEY (singleton);

ALTER TABLE ONLY rolewatch_index.coverage_scorecards
    ADD CONSTRAINT coverage_scorecards_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_index.crawl_runs
    ADD CONSTRAINT crawl_runs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_index.crawl_runs
    ADD CONSTRAINT crawl_runs_slot_scope_key UNIQUE (slot, scope);

ALTER TABLE ONLY rolewatch_index.crawl_steps
    ADD CONSTRAINT crawl_steps_pkey PRIMARY KEY (run_id, source_id);

ALTER TABLE ONLY rolewatch_index.dedup_decisions
    ADD CONSTRAINT dedup_decisions_pkey PRIMARY KEY (opening_id, other_id);

ALTER TABLE ONLY rolewatch_index.discovery_employers
    ADD CONSTRAINT discovery_employers_pkey PRIMARY KEY (employer_key);

ALTER TABLE ONLY rolewatch_index.discovery_searches
    ADD CONSTRAINT discovery_searches_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_index.embeddings
    ADD CONSTRAINT embeddings_pkey1 PRIMARY KEY (text_digest, model);

ALTER TABLE ONLY rolewatch_index.employer_pages
    ADD CONSTRAINT employer_pages_pkey PRIMARY KEY (page_key);

ALTER TABLE ONLY rolewatch_index.employers
    ADD CONSTRAINT employers_pkey PRIMARY KEY (key);

ALTER TABLE ONLY rolewatch_index.extractors
    ADD CONSTRAINT extractors_pkey PRIMARY KEY (source_id);

ALTER TABLE ONLY rolewatch_index.feed_files
    ADD CONSTRAINT feed_files_dataset_sha256_key UNIQUE (dataset, sha256);

ALTER TABLE ONLY rolewatch_index.feed_files
    ADD CONSTRAINT feed_files_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_index.harvest_reads
    ADD CONSTRAINT harvest_reads_pkey PRIMARY KEY (crawl, url);

ALTER TABLE ONLY rolewatch_index.harvest_rejections
    ADD CONSTRAINT harvest_rejections_pkey PRIMARY KEY (url);

ALTER TABLE ONLY rolewatch_index.harvests
    ADD CONSTRAINT harvests_pkey PRIMARY KEY (crawl);

ALTER TABLE ONLY rolewatch_index.leads
    ADD CONSTRAINT leads_pkey PRIMARY KEY (source_id, key);

ALTER TABLE ONLY rolewatch_index.location_keys
    ADD CONSTRAINT location_keys_pkey PRIMARY KEY (opening_id, version);

ALTER TABLE ONLY rolewatch_index.location_keys_scan
    ADD CONSTRAINT location_keys_scan_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_index.opening_merges
    ADD CONSTRAINT opening_merges_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_index.openings
    ADD CONSTRAINT openings_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_index.pages_without_posting
    ADD CONSTRAINT pages_without_posting_pkey PRIMARY KEY (source_id, key);

ALTER TABLE ONLY rolewatch_index.posting_presence
    ADD CONSTRAINT posting_presence_pkey PRIMARY KEY (source_id, posting_key);

ALTER TABLE ONLY rolewatch_index.posting_versions
    ADD CONSTRAINT posting_versions_pkey PRIMARY KEY (opening_id, version);

ALTER TABLE ONLY rolewatch_index.read_demand
    ADD CONSTRAINT read_demand_pkey PRIMARY KEY (opening_id, version);

ALTER TABLE ONLY rolewatch_index.saved_facts
    ADD CONSTRAINT saved_facts_pkey PRIMARY KEY (step_digest, read_digest);

ALTER TABLE ONLY rolewatch_index.sources
    ADD CONSTRAINT sources_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_index.sources
    ADD CONSTRAINT sources_url_key UNIQUE (url);

ALTER TABLE ONLY rolewatch_index.text_dictionaries
    ADD CONSTRAINT text_dictionaries_pkey PRIMARY KEY (id);

ALTER TABLE ONLY rolewatch_index.texts
    ADD CONSTRAINT texts_pkey PRIMARY KEY (digest);

ALTER TABLE ONLY rolewatch_index.version_board_facts
    ADD CONSTRAINT version_board_facts_pkey PRIMARY KEY (version, opening_id);

ALTER TABLE ONLY rolewatch_index.workday_details
    ADD CONSTRAINT workday_details_pkey PRIMARY KEY (version);

CREATE INDEX application_events_job ON public.application_events USING btree (workspace_id, job_id, id) INCLUDE (status, recorded_at);

CREATE INDEX assessments_description_digest ON public.assessments USING btree (description_digest);

CREATE INDEX assessments_expiring_lease ON public.assessments USING btree (lease_expires_at) WHERE (state = 'running'::text);

CREATE INDEX assessments_failed_job ON public.assessments USING btree (workspace_id, job_id) WHERE (state = 'error'::text);

CREATE INDEX assessments_job ON public.assessments USING btree (workspace_id, job_id);

CREATE INDEX assessments_matching_runs ON public.assessments USING btree (workspace_id, run_id) WHERE ((state = 'complete'::text) AND ((result ->> 'outcome'::text) = ANY (ARRAY['strong'::text, 'plausible'::text])));

CREATE INDEX assessments_pending_run ON public.assessments USING btree (workspace_id, run_id) WHERE (state = ANY (ARRAY['queued'::text, 'running'::text]));

CREATE INDEX assessments_ready_by_workspace ON public.assessments USING btree (workspace_id, run_id, version) WHERE (state = 'queued'::text);

CREATE INDEX assessments_retirable_input ON public.assessments USING btree (workspace_id, version) WHERE ((input IS NOT NULL) AND (state = ANY (ARRAY['cancelled'::text, 'superseded'::text])) AND (review IS NULL));

CREATE INDEX assessments_run ON public.assessments USING btree (workspace_id, run_id);

CREATE INDEX assessments_workday_hold ON public.assessments USING btree (workspace_id) WHERE ((state = 'complete'::text) AND ((result ? 'detail_pending'::text) OR ((result -> 'uncertainties'::text) ? 'We couldn’t verify the employer’s posting. Confirm the job is still open and accepts your location.'::text)));

CREATE INDEX decision_feedback_job ON public.decision_feedback USING btree (workspace_id, job_id, id);

CREATE INDEX job_sources_board ON public.job_sources USING btree (workspace_id, source_id);

CREATE INDEX jobs_description_digest ON public.jobs USING btree (description_digest);

CREATE INDEX jobs_status ON public.jobs USING btree (workspace_id, status) WHERE (duplicate_of IS NULL);

CREATE INDEX jobs_with_review_fingerprint ON public.jobs USING btree (workspace_id) WHERE ((duplicate_of IS NULL) AND (review_fingerprint IS NOT NULL));

CREATE UNIQUE INDEX one_collecting_run_per_workspace ON public.runs USING btree (workspace_id) WHERE (state = 'running'::text);

CREATE INDEX runs_expiring_lease ON public.runs USING btree (lease_expires_at) WHERE (state = 'running'::text);

CREATE INDEX runs_pending_ranking_stops ON public.runs USING btree (id) WHERE (pending_ranking_stops <> '{}'::jsonb);

CREATE INDEX runs_queued_created ON public.runs USING btree (workspace_id, created_at) WHERE (state = 'queued'::text);

CREATE INDEX runs_recent ON public.runs USING btree (workspace_id, created_at DESC, id DESC) WHERE (kind = ANY (ARRAY['search'::text, 'live'::text, 'rescreen'::text]));

CREATE INDEX runs_schedule ON public.runs USING btree (workspace_id, kind, COALESCE(collection_started_at, created_at));

CREATE UNIQUE INDEX runs_scheduled_slot ON public.runs USING btree (workspace_id, scheduled_for) WHERE (scheduled_for IS NOT NULL);

CREATE INDEX runs_search_recent ON public.runs USING btree (workspace_id, created_at DESC, id DESC) WHERE (kind = 'search'::text);

CREATE INDEX screening_replies_used ON public.screening_replies USING btree (used_at);

CREATE INDEX guest_previews_created ON rolewatch_control.guest_previews USING btree (created_at);

CREATE INDEX provider_usage_day_provider ON rolewatch_control.provider_usage USING btree (day, provider);

CREATE INDEX workspace_admin_actions_latest ON rolewatch_control.workspace_admin_actions USING btree (workspace_id, id DESC);

CREATE INDEX workspaces_first_matches_email_due ON rolewatch_control.workspaces USING btree (first_matches_email_due_at) WHERE (first_matches_email_due_at IS NOT NULL);

CREATE INDEX coverage_scorecards_sample ON rolewatch_index.coverage_scorecards USING btree (sample, created_at);

CREATE INDEX discovery_searches_time ON rolewatch_index.discovery_searches USING btree (searched_at);

CREATE INDEX location_keys_confirmed ON rolewatch_index.location_keys USING gin (confirmed);

CREATE INDEX location_keys_read_digests ON rolewatch_index.location_keys USING gin (read_digests);

CREATE UNIQUE INDEX opening_merges_active ON rolewatch_index.opening_merges USING btree (opening_id) WHERE (reversed_at IS NULL);

CREATE INDEX openings_dedup_pending ON rolewatch_index.openings USING btree (id) WHERE ((dedup_checked_at IS NULL) AND (state <> 'merged'::text));

CREATE INDEX openings_identity_keys ON rolewatch_index.openings USING gin (identity_keys) WITH (fastupdate=off);

CREATE INDEX openings_merged_into ON rolewatch_index.openings USING btree (merged_into) WHERE (merged_into IS NOT NULL);

CREATE INDEX openings_open ON rolewatch_index.openings USING btree (id) WHERE (state = 'open'::text);

CREATE INDEX posting_presence_feed_candidates ON rolewatch_index.posting_presence USING btree (source_id) WHERE (present AND (feed_missing_since IS NOT NULL));

CREATE INDEX posting_presence_key ON rolewatch_index.posting_presence USING btree (posting_key);

CREATE INDEX posting_presence_opening ON rolewatch_index.posting_presence USING btree (opening_id, source_id);

CREATE INDEX posting_versions_description_digest ON rolewatch_index.posting_versions USING btree (description_digest);

CREATE INDEX read_demand_detail ON rolewatch_index.read_demand USING btree (detail_selected_at NULLS FIRST, opening_id, version);

CREATE INDEX read_demand_free ON rolewatch_index.read_demand USING btree (free_checked_at NULLS FIRST, opening_id, version);

CREATE INDEX saved_facts_reading ON rolewatch_index.saved_facts USING btree (reading_digest, read_digest) WHERE (reading_digest IS NOT NULL);

CREATE INDEX saved_facts_saved_xid ON rolewatch_index.saved_facts USING btree (saved_xid);

CREATE UNIQUE INDEX sources_board_key ON rolewatch_index.sources USING btree (lower(url)) WHERE ((kind = ANY (ARRAY['ashby'::text, 'greenhouse'::text, 'smartrecruiters'::text, 'workday'::text])) AND (state <> 'retired'::text));

CREATE INDEX version_board_facts_revision ON rolewatch_index.version_board_facts USING btree (revision);

CREATE INDEX workday_details_due ON rolewatch_index.workday_details USING btree (due_at) WHERE (due_at IS NOT NULL);

CREATE TRIGGER saved_facts_saved_xid BEFORE UPDATE ON rolewatch_index.saved_facts FOR EACH ROW EXECUTE FUNCTION rolewatch_index.stamp_saved_xid();

ALTER TABLE ONLY public.application_events
    ADD CONSTRAINT application_events_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES public.jobs(workspace_id, id);

ALTER TABLE ONLY public.application_events
    ADD CONSTRAINT application_events_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY public.application_skill_analysis
    ADD CONSTRAINT application_skill_analysis_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES public.jobs(workspace_id, id) ON DELETE CASCADE;

ALTER TABLE ONLY public.application_skill_analysis
    ADD CONSTRAINT application_skill_analysis_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY public.assessments
    ADD CONSTRAINT assessments_description_text FOREIGN KEY (description_digest) REFERENCES rolewatch_index.texts(digest);

ALTER TABLE ONLY public.assessments
    ADD CONSTRAINT assessments_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES public.jobs(workspace_id, id);

ALTER TABLE ONLY public.assessments
    ADD CONSTRAINT assessments_run_id_fkey FOREIGN KEY (workspace_id, run_id) REFERENCES public.runs(workspace_id, id);

ALTER TABLE ONLY public.assessments
    ADD CONSTRAINT assessments_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY public.covered_companies
    ADD CONSTRAINT covered_companies_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.decision_feedback
    ADD CONSTRAINT decision_feedback_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES public.jobs(workspace_id, id);

ALTER TABLE ONLY public.decision_feedback
    ADD CONSTRAINT decision_feedback_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY public.employer_exclusions
    ADD CONSTRAINT employer_exclusions_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY public.inbox_revision
    ADD CONSTRAINT inbox_revision_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY public.index_job_openings
    ADD CONSTRAINT index_job_openings_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES rolewatch_index.openings(id);

ALTER TABLE ONLY public.index_job_openings
    ADD CONSTRAINT index_job_openings_workspace_id_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES public.jobs(workspace_id, id) ON DELETE CASCADE;

ALTER TABLE ONLY public.index_match_title_triage
    ADD CONSTRAINT index_match_title_triage_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.job_sources
    ADD CONSTRAINT job_sources_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES public.jobs(workspace_id, id);

ALTER TABLE ONLY public.job_sources
    ADD CONSTRAINT job_sources_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY public.jobs
    ADD CONSTRAINT jobs_description_text FOREIGN KEY (description_digest) REFERENCES rolewatch_index.texts(digest);

ALTER TABLE ONLY public.jobs
    ADD CONSTRAINT jobs_duplicate_of_fkey FOREIGN KEY (workspace_id, duplicate_of) REFERENCES public.jobs(workspace_id, id);

ALTER TABLE ONLY public.jobs
    ADD CONSTRAINT jobs_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY public.profile
    ADD CONSTRAINT profile_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY public.run_postings
    ADD CONSTRAINT run_postings_job_id_fkey FOREIGN KEY (workspace_id, job_id) REFERENCES public.jobs(workspace_id, id) ON DELETE CASCADE;

ALTER TABLE ONLY public.run_postings
    ADD CONSTRAINT run_postings_run_id_fkey FOREIGN KEY (workspace_id, run_id) REFERENCES public.runs(workspace_id, id) ON DELETE CASCADE;

ALTER TABLE ONLY public.run_postings
    ADD CONSTRAINT run_postings_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY public.run_steps
    ADD CONSTRAINT run_steps_workspace_id_run_id_fkey FOREIGN KEY (workspace_id, run_id) REFERENCES public.runs(workspace_id, id) ON DELETE CASCADE;

ALTER TABLE ONLY public.runs
    ADD CONSTRAINT runs_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY public.screening_profiles
    ADD CONSTRAINT screening_profiles_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY public.screening_replies
    ADD CONSTRAINT screening_replies_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.sources
    ADD CONSTRAINT sources_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY rolewatch_control.daily_budgets
    ADD CONSTRAINT daily_budgets_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY rolewatch_control.invitations
    ADD CONSTRAINT invitations_accepted_by_fkey FOREIGN KEY (accepted_by) REFERENCES rolewatch_control.workspaces(auth_subject);

ALTER TABLE ONLY rolewatch_control.provider_usage
    ADD CONSTRAINT provider_usage_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY rolewatch_control.stops
    ADD CONSTRAINT stops_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id) ON DELETE CASCADE;

ALTER TABLE ONLY rolewatch_control.workspace_admin_actions
    ADD CONSTRAINT workspace_admin_actions_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES rolewatch_control.workspaces(id);

ALTER TABLE ONLY rolewatch_index.coverage_scorecards
    ADD CONSTRAINT coverage_scorecards_crawl_run_id_fkey FOREIGN KEY (crawl_run_id) REFERENCES rolewatch_index.crawl_runs(id);

ALTER TABLE ONLY rolewatch_index.crawl_steps
    ADD CONSTRAINT crawl_steps_run_id_fkey FOREIGN KEY (run_id) REFERENCES rolewatch_index.crawl_runs(id);

ALTER TABLE ONLY rolewatch_index.crawl_steps
    ADD CONSTRAINT crawl_steps_source_id_fkey FOREIGN KEY (source_id) REFERENCES rolewatch_index.sources(id);

ALTER TABLE ONLY rolewatch_index.dedup_decisions
    ADD CONSTRAINT dedup_decisions_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES rolewatch_index.openings(id);

ALTER TABLE ONLY rolewatch_index.dedup_decisions
    ADD CONSTRAINT dedup_decisions_other_id_fkey FOREIGN KEY (other_id) REFERENCES rolewatch_index.openings(id);

ALTER TABLE ONLY rolewatch_index.extractors
    ADD CONSTRAINT extractors_source_id_fkey FOREIGN KEY (source_id) REFERENCES rolewatch_index.sources(id);

ALTER TABLE ONLY rolewatch_index.leads
    ADD CONSTRAINT leads_source_id_fkey FOREIGN KEY (source_id) REFERENCES rolewatch_index.sources(id);

ALTER TABLE ONLY rolewatch_index.opening_merges
    ADD CONSTRAINT opening_merges_into_id_fkey FOREIGN KEY (into_id) REFERENCES rolewatch_index.openings(id);

ALTER TABLE ONLY rolewatch_index.opening_merges
    ADD CONSTRAINT opening_merges_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES rolewatch_index.openings(id);

ALTER TABLE ONLY rolewatch_index.openings
    ADD CONSTRAINT openings_merged_into_fkey FOREIGN KEY (merged_into) REFERENCES rolewatch_index.openings(id);

ALTER TABLE ONLY rolewatch_index.pages_without_posting
    ADD CONSTRAINT pages_without_posting_source_id_fkey FOREIGN KEY (source_id) REFERENCES rolewatch_index.sources(id);

ALTER TABLE ONLY rolewatch_index.posting_presence
    ADD CONSTRAINT posting_presence_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES rolewatch_index.openings(id);

ALTER TABLE ONLY rolewatch_index.posting_presence
    ADD CONSTRAINT posting_presence_source_id_fkey FOREIGN KEY (source_id) REFERENCES rolewatch_index.sources(id);

ALTER TABLE ONLY rolewatch_index.posting_versions
    ADD CONSTRAINT posting_versions_description_digest_fkey FOREIGN KEY (description_digest) REFERENCES rolewatch_index.texts(digest);

ALTER TABLE ONLY rolewatch_index.posting_versions
    ADD CONSTRAINT posting_versions_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES rolewatch_index.openings(id);

ALTER TABLE ONLY rolewatch_index.posting_versions
    ADD CONSTRAINT posting_versions_source_id_fkey FOREIGN KEY (source_id) REFERENCES rolewatch_index.sources(id);

ALTER TABLE ONLY rolewatch_index.version_board_facts
    ADD CONSTRAINT version_board_facts_opening_id_version_fkey FOREIGN KEY (opening_id, version) REFERENCES rolewatch_index.posting_versions(opening_id, version) ON UPDATE CASCADE ON DELETE CASCADE;

ALTER TABLE public.application_events ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.application_skill_analysis ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.assessments ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.covered_companies ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.decision_feedback ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.employer_exclusions ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.inbox_revision ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.index_job_openings ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.index_match_title_triage ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.job_sources ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.jobs ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.profile ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.run_postings ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.run_steps ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.runs ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.screening_profiles ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.screening_replies ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.sources ENABLE ROW LEVEL SECURITY;

CREATE POLICY workspace_rows ON public.application_events TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.application_skill_analysis TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.assessments TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.covered_companies TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.decision_feedback TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.employer_exclusions TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.inbox_revision TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.index_job_openings TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.index_match_title_triage TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.job_sources TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.jobs TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.profile TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.run_postings TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.run_steps TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.runs TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.screening_profiles TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.screening_replies TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_rows ON public.sources TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

ALTER TABLE rolewatch_control.daily_budgets ENABLE ROW LEVEL SECURITY;

ALTER TABLE rolewatch_control.provider_usage ENABLE ROW LEVEL SECURITY;

CREATE POLICY shared_provider_usage ON rolewatch_control.provider_usage FOR SELECT TO rolewatch_workspace USING (true);

CREATE POLICY workspace_budget ON rolewatch_control.daily_budgets TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid)) WITH CHECK ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_registry_read ON rolewatch_control.workspaces FOR SELECT TO rolewatch_workspace USING (true);

CREATE POLICY workspace_reservation_lock ON rolewatch_control.workspaces FOR UPDATE TO rolewatch_workspace USING ((id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_reserve ON rolewatch_control.provider_usage FOR INSERT TO rolewatch_workspace WITH CHECK ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

CREATE POLICY workspace_settle ON rolewatch_control.provider_usage FOR UPDATE TO rolewatch_workspace USING ((workspace_id = (current_setting('rolewatch.workspace_id'::text))::uuid));

ALTER TABLE rolewatch_control.workspaces ENABLE ROW LEVEL SECURITY;

GRANT USAGE ON SCHEMA public TO rolewatch_workspace;

GRANT USAGE ON SCHEMA rolewatch_control TO rolewatch_workspace;

GRANT USAGE ON SCHEMA rolewatch_index TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.application_events TO rolewatch_workspace;

GRANT USAGE ON SEQUENCE public.application_events_id_seq TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.application_skill_analysis TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.assessments TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.covered_companies TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.decision_feedback TO rolewatch_workspace;

GRANT USAGE ON SEQUENCE public.decision_feedback_id_seq TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.employer_exclusions TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.inbox_revision TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.index_job_openings TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.index_match_title_triage TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.job_sources TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.jobs TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.profile TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.run_postings TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.run_steps TO rolewatch_workspace;

GRANT SELECT,DELETE ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(workspace_id),UPDATE(workspace_id) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(id),UPDATE(id) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(kind),UPDATE(kind) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(state),UPDATE(state) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(created_at),UPDATE(created_at) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(collection_started_at),UPDATE(collection_started_at) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(finished_at),UPDATE(finished_at) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(error),UPDATE(error) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(seen),UPDATE(seen) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(new_versions),UPDATE(new_versions) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(cancelled_after_collection),UPDATE(cancelled_after_collection) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(scheduled_for),UPDATE(scheduled_for) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(worker_id),UPDATE(worker_id) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(claim_id),UPDATE(claim_id) ON TABLE public.runs TO rolewatch_workspace;

GRANT INSERT(lease_expires_at),UPDATE(lease_expires_at) ON TABLE public.runs TO rolewatch_workspace;

GRANT SELECT,INSERT ON TABLE public.screening_profiles TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.screening_replies TO rolewatch_workspace;

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.sources TO rolewatch_workspace;

GRANT SELECT,INSERT,UPDATE ON TABLE rolewatch_control.daily_budgets TO rolewatch_workspace;

GRANT SELECT,INSERT,UPDATE ON TABLE rolewatch_control.provider_usage TO rolewatch_workspace;

GRANT SELECT(id) ON TABLE rolewatch_control.workspaces TO rolewatch_workspace;

GRANT SELECT(auth_subject) ON TABLE rolewatch_control.workspaces TO rolewatch_workspace;

GRANT SELECT(blocked_at) ON TABLE rolewatch_control.workspaces TO rolewatch_workspace;

GRANT UPDATE(last_activity_at) ON TABLE rolewatch_control.workspaces TO rolewatch_workspace;

GRANT SELECT(first_matches_email_due_at),UPDATE(first_matches_email_due_at) ON TABLE rolewatch_control.workspaces TO rolewatch_workspace;

GRANT SELECT(first_matches_emailed_at) ON TABLE rolewatch_control.workspaces TO rolewatch_workspace;

GRANT SELECT(inbox_visited_at),UPDATE(inbox_visited_at) ON TABLE rolewatch_control.workspaces TO rolewatch_workspace;

GRANT SELECT(previous_inbox_visit_at),UPDATE(previous_inbox_visit_at) ON TABLE rolewatch_control.workspaces TO rolewatch_workspace;

GRANT SELECT ON TABLE rolewatch_index.crawl_runs TO rolewatch_workspace;

GRANT SELECT ON TABLE rolewatch_index.crawl_steps TO rolewatch_workspace;

GRANT SELECT(employer_key) ON TABLE rolewatch_index.discovery_employers TO rolewatch_workspace;

GRANT SELECT ON TABLE rolewatch_index.embeddings TO rolewatch_workspace;

GRANT SELECT ON TABLE rolewatch_index.employers TO rolewatch_workspace;

GRANT SELECT ON TABLE rolewatch_index.location_keys TO rolewatch_workspace;

GRANT SELECT ON TABLE rolewatch_index.location_keys_scan TO rolewatch_workspace;

GRANT SELECT ON TABLE rolewatch_index.openings TO rolewatch_workspace;

GRANT SELECT(source_id) ON TABLE rolewatch_index.posting_presence TO rolewatch_workspace;

GRANT SELECT(posting_key) ON TABLE rolewatch_index.posting_presence TO rolewatch_workspace;

GRANT SELECT(opening_id) ON TABLE rolewatch_index.posting_presence TO rolewatch_workspace;

GRANT SELECT(version) ON TABLE rolewatch_index.posting_presence TO rolewatch_workspace;

GRANT SELECT(present) ON TABLE rolewatch_index.posting_presence TO rolewatch_workspace;

GRANT SELECT(feed_missing_since) ON TABLE rolewatch_index.posting_presence TO rolewatch_workspace;

GRANT SELECT ON TABLE rolewatch_index.posting_versions TO rolewatch_workspace;

GRANT SELECT(version) ON TABLE rolewatch_index.posting_versions TO rolewatch_workspace;

GRANT SELECT ON TABLE rolewatch_index.sources TO rolewatch_workspace;

GRANT SELECT ON TABLE rolewatch_index.text_dictionaries TO rolewatch_workspace;

GRANT SELECT,INSERT ON TABLE rolewatch_index.texts TO rolewatch_workspace;

GRANT UPDATE(digest) ON TABLE rolewatch_index.texts TO rolewatch_workspace;

GRANT SELECT ON TABLE rolewatch_index.version_board_facts TO rolewatch_workspace;

GRANT SELECT(version) ON TABLE rolewatch_index.workday_details TO rolewatch_workspace;

GRANT SELECT(due_at) ON TABLE rolewatch_index.workday_details TO rolewatch_workspace;

GRANT SELECT(page) ON TABLE rolewatch_index.workday_details TO rolewatch_workspace;

GRANT SELECT(expires_at) ON TABLE rolewatch_index.workday_details TO rolewatch_workspace;


INSERT INTO rolewatch_control.workspaces (id, auth_subject) VALUES ('00000000-0000-0000-0000-000000000002', 'rolewatch:index');
