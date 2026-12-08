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
