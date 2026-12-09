def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.crawl_runs ADD COLUMN summary jsonb;

        CREATE TABLE rolewatch_index.description_facts_lease (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            claim_id uuid NOT NULL,
            expires_at timestamptz NOT NULL
        );

        CREATE TABLE rolewatch_control.provider_step_usage (
            workspace_id uuid NOT NULL REFERENCES rolewatch_control.workspaces(id),
            day date NOT NULL,
            provider text NOT NULL,
            step text NOT NULL,
            spent_dollars numeric NOT NULL DEFAULT 0 CHECK (spent_dollars >= 0),
            held_dollars numeric NOT NULL DEFAULT 0 CHECK (held_dollars >= 0),
            PRIMARY KEY (workspace_id, day, provider, step)
        );
        GRANT SELECT, INSERT, UPDATE ON rolewatch_control.provider_step_usage TO rolewatch_workspace;
        ALTER TABLE rolewatch_control.provider_step_usage ENABLE ROW LEVEL SECURITY;
        CREATE POLICY workspace_step_usage ON rolewatch_control.provider_step_usage TO rolewatch_workspace
            USING (workspace_id = current_setting('rolewatch.workspace_id')::uuid);
    """)
