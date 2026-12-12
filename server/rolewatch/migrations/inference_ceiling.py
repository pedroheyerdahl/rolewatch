"""Drop the per-account screening and recheck counters that the daily inference ceiling replaced."""


def migrate(conn, _version):
    conn.execute("""
        DROP TABLE screening_usage;
        ALTER TABLE runs DROP COLUMN recheck_usage_day, DROP COLUMN recheck_calls
    """)
