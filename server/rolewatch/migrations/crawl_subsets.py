"""Let a crawl run cover a chosen subset of sources, record how long each source's save took, and when the read a
source last saved began."""


def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.crawl_runs ADD COLUMN source_ids bigint[];
        COMMENT ON COLUMN rolewatch_index.crawl_runs.source_ids IS
            'The sources an on-demand run crawls. NULL for a scheduled crawl of every active source.';
        ALTER TABLE rolewatch_index.crawl_steps ADD COLUMN write_ms integer;
        ALTER TABLE rolewatch_index.sources ADD COLUMN read_started_at timestamptz;
        COMMENT ON COLUMN rolewatch_index.sources.read_started_at IS
            'When the read last saved for this board began. An older read, from an overlapping run, is not saved.';
    """)
