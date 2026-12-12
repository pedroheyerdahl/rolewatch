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


def compact_leads(conn, _version):
    # Convert both values in one table rewrite, reclaiming the old posting storage.
    # Keep date-only expirations and timestamps in the original format used by the adapter.
    conn.execute("""
        ALTER TABLE rolewatch_index.leads ADD COLUMN valid_through text;
        ALTER TABLE rolewatch_index.leads
            ALTER COLUMN posting DROP NOT NULL,
            ALTER COLUMN posting TYPE text USING (posting->>'application_url'),
            ALTER COLUMN valid_through TYPE text USING (
                CASE WHEN jsonb_typeof(posting #> '{raw,jobPosting,validThrough}') = 'string'
                     THEN posting #>> '{raw,jobPosting,validThrough}' END);
        ALTER TABLE rolewatch_index.leads RENAME COLUMN posting TO application_url;
    """)
