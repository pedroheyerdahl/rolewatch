"""Store coverage scorecards and match index openings by employer and title."""
# Scorecards list misses drawn from every workspace's finds, so only the control role reads them.


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE rolewatch_index.coverage_scorecards (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            sample text NOT NULL,
            crawl_run_id bigint REFERENCES rolewatch_index.crawl_runs(id),
            scorecard jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX coverage_scorecards_sample ON rolewatch_index.coverage_scorecards (sample, created_at);
        CREATE INDEX openings_employer_title ON rolewatch_index.openings (lower(employer), lower(title));
    """)
