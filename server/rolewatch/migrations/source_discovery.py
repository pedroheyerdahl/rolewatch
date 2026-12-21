"""Daily dollar budgets for global work, and the searches and employer lookups of source discovery."""


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE rolewatch_control.daily_budgets (
            workspace_id uuid NOT NULL REFERENCES rolewatch_control.workspaces(id),
            day date NOT NULL,
            budget text NOT NULL,
            reserved_dollars numeric NOT NULL DEFAULT 0 CHECK (reserved_dollars >= 0),
            spent_dollars numeric NOT NULL DEFAULT 0,
            PRIMARY KEY (workspace_id, day, budget)
        );
        GRANT SELECT, INSERT, UPDATE ON rolewatch_control.daily_budgets TO rolewatch_workspace;
        ALTER TABLE rolewatch_control.daily_budgets ENABLE ROW LEVEL SECURITY;
        CREATE POLICY workspace_budget ON rolewatch_control.daily_budgets TO rolewatch_workspace
            USING (workspace_id = current_setting('rolewatch.workspace_id')::uuid)
            WITH CHECK (workspace_id = current_setting('rolewatch.workspace_id')::uuid);

        CREATE TABLE rolewatch_index.discovery_searches (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            query text NOT NULL,
            scope text NOT NULL CHECK (scope IN ('ats','web','employer')),
            results integer NOT NULL,
            candidates integer NOT NULL,
            new_sources integer NOT NULL,
            searched_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX discovery_searches_time ON rolewatch_index.discovery_searches (searched_at);

        CREATE TABLE rolewatch_index.discovery_employers (
            employer_key text PRIMARY KEY,
            employer text NOT NULL,
            evidence text NOT NULL,
            attempts integer NOT NULL DEFAULT 1,
            retry_at timestamptz NOT NULL
        );
    """)


def record_discovered_sources(conn, _version):
    conn.execute("""ALTER TABLE rolewatch_index.discovery_searches
                    ADD COLUMN IF NOT EXISTS source_ids bigint[],
                    ADD COLUMN IF NOT EXISTS crawl text,
                    ADD COLUMN IF NOT EXISTS pending_links jsonb,
                    DROP CONSTRAINT discovery_searches_scope_check,
                    ADD CHECK (scope IN ('ats','web','employer','demand'))""")


def discovery_cycles(conn, _version):
    conn.execute("""ALTER TABLE rolewatch_index.discovery_searches
                    ADD COLUMN IF NOT EXISTS demand jsonb,
                    ADD COLUMN IF NOT EXISTS result_urls text[],
                    ADD COLUMN IF NOT EXISTS agent_run_id text,
                    ADD COLUMN IF NOT EXISTS parent_search_id bigint REFERENCES rolewatch_index.discovery_searches(id),
                    ADD COLUMN IF NOT EXISTS verified_employers integer;
                    CREATE UNIQUE INDEX IF NOT EXISTS discovery_one_followup ON rolewatch_index.discovery_searches(parent_search_id)
                    WHERE parent_search_id IS NOT NULL;
                    CREATE TABLE IF NOT EXISTS rolewatch_index.discovery_exact_postings (
                        source_id bigint NOT NULL REFERENCES rolewatch_index.sources(id),
                        posting_key text NOT NULL,
                        search_id bigint NOT NULL REFERENCES rolewatch_index.discovery_searches(id),
                        checked_at timestamptz,
                        attempted_at timestamptz,
                        PRIMARY KEY (source_id, posting_key)
                    );
                    CREATE INDEX IF NOT EXISTS discovery_exact_search ON rolewatch_index.discovery_exact_postings(search_id)""")
