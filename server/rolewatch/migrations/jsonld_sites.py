"""Mark aggregator sources and keep their ads as leads to employer postings, apart from openings.

Also remember the listed pages a read found no posting on, so later crawls do not fetch them every time."""


def migrate(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.sources ADD COLUMN aggregator boolean NOT NULL DEFAULT false;

        CREATE TABLE rolewatch_index.leads (
            source_id bigint NOT NULL REFERENCES rolewatch_index.sources(id),
            key text NOT NULL,
            url text NOT NULL,
            employer text NOT NULL,
            title text NOT NULL,
            posting jsonb NOT NULL,
            first_seen timestamptz NOT NULL DEFAULT now(),
            last_seen timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (source_id, key)
        );

        CREATE TABLE rolewatch_index.pages_without_posting (
            source_id bigint NOT NULL REFERENCES rolewatch_index.sources(id),
            key text NOT NULL,
            checked_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (source_id, key)
        );
    """)


def retry_pages(conn, _version):
    conn.execute("""
        ALTER TABLE rolewatch_index.pages_without_posting ADD COLUMN retry boolean NOT NULL DEFAULT false;
        COMMENT ON COLUMN rolewatch_index.pages_without_posting.retry IS
            'The page''s last read failed in passing (network, 5xx, 429, a cut reply), so the next crawl retries it '
            'from a bounded share of the read''s new-page budget instead of waiting like a page without a posting.';
    """)
