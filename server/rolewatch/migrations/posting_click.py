"""Remember job post clicks independently of application decisions."""


def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE jobs ADD COLUMN posting_clicked_at timestamptz,
            ADD COLUMN application_prompt_dismissed boolean NOT NULL DEFAULT false
    """)


def remember_first_open(conn, _version):
    conn.execute("ALTER TABLE jobs ADD COLUMN posting_first_opened_at timestamptz")
    conn.execute("""UPDATE jobs SET posting_first_opened_at=posting_clicked_at
                    WHERE posting_clicked_at IS NOT NULL""")
