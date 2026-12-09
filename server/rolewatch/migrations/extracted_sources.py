"""Keep each long-tail source's accepted extractor and regeneration queue entry."""


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE rolewatch_index.extractors (
            source_id bigint PRIMARY KEY REFERENCES rolewatch_index.sources(id),
            sample_urls text[] NOT NULL,
            spec jsonb,
            needs_generation boolean NOT NULL DEFAULT true,
            generate_after timestamptz NOT NULL DEFAULT now()
        );
    """)
