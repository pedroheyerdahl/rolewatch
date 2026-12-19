"""Record Common Crawl harvests of the source registry and the boards they rejected."""


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE rolewatch_index.harvests (
            crawl text PRIMARY KEY,
            state text NOT NULL DEFAULT 'running' CHECK (state IN ('running','complete','failed')),
            started_at timestamptz NOT NULL DEFAULT now(),
            heartbeat_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz,
            report jsonb
        );

        CREATE TABLE rolewatch_index.harvest_rejections (
            url text PRIMARY KEY,
            kind text NOT NULL,
            reason text NOT NULL,
            crawl text NOT NULL,
            rejected_at timestamptz NOT NULL DEFAULT now()
        );
    """)


def resume_reads(conn, _version):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rolewatch_index.harvest_reads (
            crawl text NOT NULL,
            url text NOT NULL,
            outcome text NOT NULL,
            PRIMARY KEY (crawl, url)
        );
        COMMENT ON TABLE rolewatch_index.harvest_reads IS
            'Each candidate an unfinished harvest or discovery day already decided, so a restarted run resumes instead '
            'of reading every candidate again. A completed run deletes its rows.';
    """)
