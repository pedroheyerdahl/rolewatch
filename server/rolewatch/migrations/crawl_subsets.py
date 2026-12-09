"""Let a crawl run cover a chosen subset of sources, and record how long each source's save took."""


def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.crawl_runs ADD COLUMN source_ids bigint[];
        COMMENT ON COLUMN rolewatch_index.crawl_runs.source_ids IS
            'The sources an on-demand run crawls. NULL for a scheduled crawl of every active source.';
        ALTER TABLE rolewatch_index.crawl_steps ADD COLUMN write_ms integer;
    """)
