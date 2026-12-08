"""Resume the Workday sources idx-1 registered paused until the crawl had a fixed egress IP."""


def migrate(conn, _version):
    # Sources a crawl paused after failures or for closure review keep their state.
    conn.execute("""
        UPDATE rolewatch_index.sources SET state='active', updated_at=now()
        WHERE kind='workday' AND state='paused' AND last_complete_read IS NULL AND consecutive_failures=0
    """)
