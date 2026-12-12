"""A signed-out visitor's preview answers and résumé profile, kept for a day so signing up can carry them over."""


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE rolewatch_control.guest_previews (
            id uuid PRIMARY KEY,
            profile jsonb NOT NULL,
            criteria jsonb,
            created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX guest_previews_created ON rolewatch_control.guest_previews (created_at)
    """)


def match_lease(conn, _version):
    conn.execute("ALTER TABLE rolewatch_control.guest_previews ADD COLUMN match_lease_expires_at timestamptz")
