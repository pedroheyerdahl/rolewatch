"""Store short-lived previews outside workspace data until they are claimed."""


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE rolewatch_control.onboarding_searches (
            id uuid PRIMARY KEY,
            created_at timestamptz NOT NULL DEFAULT now(),
            criteria jsonb NOT NULL,
            postings jsonb NOT NULL,
            profile_draft jsonb,
            claimed_by uuid REFERENCES rolewatch_control.workspaces(id) ON DELETE CASCADE,
            opening_id text
        );
        CREATE INDEX onboarding_searches_expiry ON rolewatch_control.onboarding_searches(created_at);

        ALTER TABLE rolewatch_control.onboarding_searches ENABLE ROW LEVEL SECURITY;
        GRANT SELECT, UPDATE (claimed_by, opening_id, postings, profile_draft)
            ON rolewatch_control.onboarding_searches TO rolewatch_workspace;
        CREATE POLICY matching_preview ON rolewatch_control.onboarding_searches TO rolewatch_workspace
            USING (
                id = nullif(current_setting('rolewatch.preview_id', true), '')::uuid
                AND (claimed_by IS NULL OR claimed_by = current_setting('rolewatch.workspace_id')::uuid)
            )
            WITH CHECK (
                id = nullif(current_setting('rolewatch.preview_id', true), '')::uuid
                AND claimed_by = current_setting('rolewatch.workspace_id')::uuid
            );

        CREATE TABLE rolewatch_control.onboarding_model_usage (
            day date NOT NULL,
            operation text NOT NULL,
            calls integer NOT NULL,
            PRIMARY KEY (day, operation)
        );
        GRANT SELECT ON rolewatch_control.onboarding_model_usage TO rolewatch_workspace;

        CREATE TABLE rolewatch_control.onboarding_attempts (
            window_start timestamptz NOT NULL,
            operation text NOT NULL,
            client_key text NOT NULL,
            attempts integer NOT NULL,
            PRIMARY KEY (window_start, operation, client_key)
        );
    """)
