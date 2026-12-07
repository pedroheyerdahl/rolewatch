def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE rolewatch_control.product_feedback (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            submission_id uuid NOT NULL UNIQUE,
            message text NOT NULL CHECK (char_length(message) BETWEEN 1 AND 2000),
            received_at timestamptz NOT NULL DEFAULT now()
        )
    """)
