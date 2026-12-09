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
        )
    """)
