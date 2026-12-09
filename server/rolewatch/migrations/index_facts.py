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
