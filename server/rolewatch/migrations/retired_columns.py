"""Drop the tables and columns that nothing reads since index-only matching replaced per-user search."""


def migrate(conn, _version):
    conn.execute("""
        DROP TABLE index_matches;
        DROP INDEX rolewatch_index.posting_versions_read_board;
        ALTER TABLE rolewatch_index.posting_versions DROP COLUMN board_facts, DROP COLUMN board_facts_revision;
        ALTER TABLE rolewatch_index.location_keys DROP COLUMN board_read;
        -- Per-user discovery wrote these; index matching writes only a step's name, state and counts.
        ALTER TABLE run_steps DROP COLUMN search_count, DROP COLUMN payload, DROP COLUMN stop, DROP COLUMN triage_issue;
        DROP INDEX assessments_failed_job;
        ALTER TABLE assessments DROP COLUMN had_terminal_failure,
            DROP CONSTRAINT assessment_current_employer_locations;
        ALTER TABLE profile DROP CONSTRAINT profile_current_employer_locations;
        CREATE INDEX assessments_failed_job ON assessments (workspace_id, job_id) WHERE state='error';
        DROP INDEX jobs_url;
        ALTER TABLE jobs DROP COLUMN url_key
    """)
