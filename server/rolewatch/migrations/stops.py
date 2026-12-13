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
            workspace_id uuid REFERENCES rolewatch_control.workspaces(id) ON DELETE CASCADE,
            day date NOT NULL DEFAULT ((now() AT TIME ZONE 'UTC')::date),
            observed_at timestamptz NOT NULL DEFAULT now(),
            reason text NOT NULL,
            UNIQUE NULLS NOT DISTINCT (day, workspace_id, reason)
        );
    """)
