"""Save the facts a posting-reading step returned, once for every workspace and the job index."""
# Application facts (keyed by the form's questions) and description facts (keyed by the posting's content) share this
# table. The facts describe the posting alone, so there is no workspace key and no row level security. Like
# coverage_scorecards, no grant is given to rolewatch_workspace: only control transactions read and write it.


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE rolewatch_index.saved_facts (
            step_digest text NOT NULL,
            read_digest text NOT NULL,
            facts jsonb NOT NULL,
            saved_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (step_digest, read_digest)
        )
    """)
