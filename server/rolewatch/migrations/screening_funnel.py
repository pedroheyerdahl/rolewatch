"""Screening decides location from posting facts, so the posting no longer carries a location scope."""


def migrate(conn, _version):
    conn.execute("ALTER TABLE jobs DROP COLUMN posting_location_scope")
