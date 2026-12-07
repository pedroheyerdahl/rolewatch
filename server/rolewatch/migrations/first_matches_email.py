"""Track the email that tells a new user their first matches are ready."""


def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_control.workspaces ADD COLUMN locale text,
            ADD COLUMN first_matches_email_due_at timestamptz, ADD COLUMN first_matches_emailed_at timestamptz;
        -- Settling a run marks its own workspace due from the workspace role.
        GRANT SELECT (first_matches_email_due_at, first_matches_emailed_at), UPDATE (first_matches_email_due_at)
            ON rolewatch_control.workspaces TO rolewatch_workspace;
        CREATE INDEX workspaces_first_matches_email_due ON rolewatch_control.workspaces(first_matches_email_due_at)
            WHERE first_matches_email_due_at IS NOT NULL;
        -- Users who already finished a search have seen their first results.
        UPDATE rolewatch_control.workspaces w SET first_matches_emailed_at=now()
        WHERE EXISTS (SELECT FROM runs r WHERE r.workspace_id=w.id AND r.kind='search' AND r.state IN ('complete','partial'));
    """)
