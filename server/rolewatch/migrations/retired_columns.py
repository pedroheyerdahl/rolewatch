"""Drop the tables and columns that nothing reads since index-only matching replaced per-user search."""


def migrate(conn, _version):
    conn.execute("""
        DROP TABLE IF EXISTS index_matches, discovery_leads;
        DROP INDEX IF EXISTS rolewatch_index.posting_versions_read_board;
        ALTER TABLE rolewatch_index.posting_versions DROP COLUMN IF EXISTS board_facts,
            DROP COLUMN IF EXISTS board_facts_revision;
        ALTER TABLE rolewatch_index.location_keys DROP COLUMN IF EXISTS board_read;
        -- Per-user discovery wrote these; index matching writes only a step's name, state and counts.
        ALTER TABLE run_steps DROP COLUMN IF EXISTS search_count, DROP COLUMN IF EXISTS payload,
            DROP COLUMN IF EXISTS stop, DROP COLUMN IF EXISTS triage_issue;
        DROP INDEX IF EXISTS assessments_failed_job;
        ALTER TABLE assessments DROP COLUMN IF EXISTS had_terminal_failure,
            DROP CONSTRAINT IF EXISTS assessment_current_employer_locations;
        ALTER TABLE profile DROP CONSTRAINT IF EXISTS profile_current_employer_locations;
        CREATE INDEX assessments_failed_job ON assessments (workspace_id, job_id) WHERE state='error';
        DROP INDEX IF EXISTS jobs_url;
        ALTER TABLE jobs DROP COLUMN IF EXISTS url_key;
        DROP FUNCTION IF EXISTS url_digest(text)
    """)
