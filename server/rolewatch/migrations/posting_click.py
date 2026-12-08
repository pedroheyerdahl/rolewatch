"""Remember job post clicks independently of application decisions."""


def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE jobs ADD COLUMN posting_clicked_at timestamptz,
            ADD COLUMN application_prompt_dismissed boolean NOT NULL DEFAULT false
    """)
