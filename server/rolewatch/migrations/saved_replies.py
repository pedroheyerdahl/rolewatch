"""Each workspace saves the replies of its screening steps that read the profile, by step digest and exact input, so a
re-screen whose input did not change reuses the reply instead of paying for it again. The lifetime provider budget
became a monthly one, so runs that stopped on it show the monthly label."""


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE screening_replies (
            workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
                REFERENCES rolewatch_control.workspaces(id) ON DELETE CASCADE,
            step_digest text NOT NULL,
            input_digest text NOT NULL,
            reply jsonb NOT NULL,
            used_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, step_digest, input_digest)
        );
        CREATE INDEX screening_replies_used ON screening_replies (used_at);
        ALTER TABLE screening_replies ENABLE ROW LEVEL SECURITY;
        CREATE POLICY workspace_rows ON screening_replies TO rolewatch_workspace
            USING (workspace_id = current_setting('rolewatch.workspace_id')::uuid);
        GRANT SELECT, INSERT, UPDATE, DELETE ON screening_replies TO rolewatch_workspace;
        UPDATE run_steps SET category='account_monthly' WHERE category='account_lifetime';
        UPDATE run_steps SET triage_issue='account_monthly' WHERE triage_issue='account_lifetime';
    """)
