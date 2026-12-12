"""Dollars bound paid calls now: the daily inference ceiling and each account's monthly allowance. The daily screening
call counts per account and per run went with the call limits."""


def migrate(conn, _version):
    conn.execute("DROP TABLE screening_usage")
    conn.execute("ALTER TABLE runs DROP COLUMN recheck_usage_day, DROP COLUMN recheck_calls")
