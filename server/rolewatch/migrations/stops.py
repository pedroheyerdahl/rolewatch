from psycopg import sql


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
    writable = sql.SQL(",").join(sql.Identifier(row["attname"]) for row in conn.execute("""
        SELECT attname FROM pg_attribute WHERE attrelid='runs'::regclass AND attnum>0 AND NOT attisdropped
    """))
    conn.execute("REVOKE INSERT, UPDATE ON runs FROM rolewatch_workspace")
    conn.execute(sql.SQL("GRANT INSERT ({0}), UPDATE ({0}) ON runs TO rolewatch_workspace").format(writable))
    conn.execute("""
        ALTER TABLE runs ADD COLUMN pending_ranking_stops jsonb NOT NULL DEFAULT '{}';
        CREATE INDEX runs_pending_ranking_stops ON runs (id) WHERE pending_ranking_stops <> '{}';
    """)
