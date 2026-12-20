def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.crawl_runs ADD COLUMN summary jsonb;

        CREATE TABLE rolewatch_index.description_facts_lease (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            claim_id uuid NOT NULL,
            expires_at timestamptz NOT NULL
        );

        CREATE TABLE rolewatch_index.description_batches (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            input_file_id text NOT NULL,
            batch_id text,
            attempted_at timestamptz,
            hold_day date NOT NULL,
            hold_dollars numeric NOT NULL CHECK (hold_dollars > 0),
            step_digest text NOT NULL,
            crawl_id bigint,
            items jsonb NOT NULL
        );
    """)


def read_on_schedule(conn, _version):
    # Reads start on the worker's own schedule and coverage goes to the latest crawl, so a batch no longer names one.
    conn.execute("ALTER TABLE rolewatch_index.description_batches DROP COLUMN crawl_id")


def batch_endpoint(conn, _version):
    conn.execute("""ALTER TABLE rolewatch_index.description_batches
                    ADD COLUMN endpoint text NOT NULL DEFAULT '/v1/chat/completions'""")


def read_digests(conn, _version):
    # A version's text never changes, so its read key is stored once instead of rehashing every open posting each
    # time reads are selected. The SQL matches description_facts.read_key, the key's owner from here on. Counted
    # input tokens are kept per read, so a restarted submit reuses the provider counts it already paid time for.
    conn.execute("""
        SET LOCAL statement_timeout = '30min';
        ALTER TABLE rolewatch_index.posting_versions ADD COLUMN read_digest text;
        UPDATE rolewatch_index.posting_versions SET read_digest=encode(sha256(convert_to(
            json_build_array(posting->>'title',posting->>'description')::text,'UTF8')),'hex');
        ALTER TABLE rolewatch_index.posting_versions ALTER COLUMN read_digest SET NOT NULL;
        CREATE TABLE rolewatch_index.read_input_tokens (
            step_digest text NOT NULL,
            read_digest text NOT NULL,
            input_tokens integer,  -- NULL when the provider rejected the request
            PRIMARY KEY (step_digest,read_digest)
        );
        SET LOCAL statement_timeout = '60s';
    """)


def parallel_batches(conn, _version):
    # Several location batches run at once, so a batch is a row of its own instead of the table's one row.
    conn.execute("""ALTER TABLE rolewatch_index.description_batches DROP COLUMN singleton,
                    ADD COLUMN id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY""")


def batch_provider(conn, _version):
    # A batch lives at the provider that accepted it, so each is collected there. The fallback may start one at the gateway.
    conn.execute("ALTER TABLE IF EXISTS rolewatch_index.description_batches ADD COLUMN IF NOT EXISTS provider text NOT NULL DEFAULT 'openai'")


def location_digest(conn, _version):
    # The normal board refresh fills the key alongside the evidence that determines it.
    conn.execute("""
        ALTER TABLE rolewatch_index.version_board_facts ADD COLUMN IF NOT EXISTS location_digest text;
        CREATE TABLE IF NOT EXISTS rolewatch_index.workday_details (
            version text PRIMARY KEY,
            due_at timestamptz DEFAULT now(),
            failures integer NOT NULL DEFAULT 0,
            page jsonb,
            expires_at timestamptz NOT NULL DEFAULT now() + interval '15 days'
        );
        CREATE INDEX IF NOT EXISTS workday_details_due ON rolewatch_index.workday_details(due_at) WHERE due_at IS NOT NULL;
    """)


def workday_page_rechecks(conn, _version):
    # A result screened before its Workday page arrived is checked again once the page lands. Each account finds its
    # own such results, and the page state that settles them, without a scan of every assessment.
    conn.execute("""
        CREATE INDEX IF NOT EXISTS assessments_detail_pending ON assessments(workspace_id)
            WHERE state='complete' AND result ? 'detail_pending';
        GRANT SELECT (version, page, due_at, expires_at) ON rolewatch_index.workday_details TO rolewatch_workspace;
    """)


def index_workday_holds(conn, _version):
    from ..queues import WORKDAY_HOLD_RESULT

    conn.execute(f"""
        CREATE INDEX IF NOT EXISTS assessments_workday_hold ON assessments(workspace_id)
            WHERE state='complete' AND {WORKDAY_HOLD_RESULT.format(row="")};
        DROP INDEX IF EXISTS assessments_detail_pending;
    """)


def read_on_first_need(conn, _version):
    # A paid location read now happens only when a screening first reaches the posting, so the index submits no
    # batches and matching no longer queues location reads. Code checks every version instead and marks the ones it
    # cannot settle. A hold a batch still had only counted against its own UTC day.
    conn.execute("""
        DROP TABLE IF EXISTS rolewatch_index.description_batches, rolewatch_index.description_facts_lease,
            rolewatch_index.read_input_tokens;
        ALTER TABLE rolewatch_index.version_board_facts ADD COLUMN IF NOT EXISTS location_checked text;
        COMMENT ON COLUMN rolewatch_index.version_board_facts.location_checked IS
            'The location step digest at which code checked this version and could not settle its location.';
        DO $$ BEGIN
            IF EXISTS (SELECT FROM information_schema.columns WHERE (table_schema,table_name,column_name)=
                       ('rolewatch_index','read_demand','detail_due')) THEN
                DELETE FROM rolewatch_index.read_demand WHERE NOT detail_due;
                ALTER TABLE rolewatch_index.read_demand DROP COLUMN detail_due;
            END IF;
        END $$;
        CREATE INDEX IF NOT EXISTS read_demand_detail ON rolewatch_index.read_demand
            (detail_selected_at NULLS FIRST, opening_id, version);
    """)
