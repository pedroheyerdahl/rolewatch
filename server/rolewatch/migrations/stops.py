def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE rolewatch_control.stops (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            day date NOT NULL,
            kind text NOT NULL,
            reason text NOT NULL,
            workspace_id uuid REFERENCES rolewatch_control.workspaces(id) ON DELETE CASCADE,
            urgent boolean NOT NULL,
            first_at timestamptz NOT NULL DEFAULT now(),
            alerted_at timestamptz,
            digested_at timestamptz,
            UNIQUE NULLS NOT DISTINCT (day, kind, reason, workspace_id)
        );
        -- A send attempt schedules its retry here, so the due time keeps how long an email has waited.
        ALTER TABLE rolewatch_control.workspaces ADD COLUMN first_matches_email_retry_at timestamptz;
        ALTER TABLE rolewatch_control.invite_requests ADD COLUMN notification_retry_at timestamptz;
    """)


def pending_ranking_stops(conn, _version):
    conn.execute("""
        CREATE TABLE rolewatch_control.pending_ranking_stops (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
                REFERENCES rolewatch_control.workspaces(id) ON DELETE CASCADE,
            observed_at timestamptz NOT NULL DEFAULT now(),
            reason text NOT NULL
        );
        ALTER TABLE rolewatch_control.pending_ranking_stops ENABLE ROW LEVEL SECURITY;
        CREATE POLICY workspace_insert ON rolewatch_control.pending_ranking_stops FOR INSERT TO rolewatch_workspace
            WITH CHECK (workspace_id=current_setting('rolewatch.workspace_id')::uuid);
        GRANT INSERT ON rolewatch_control.pending_ranking_stops TO rolewatch_workspace;
    """)
