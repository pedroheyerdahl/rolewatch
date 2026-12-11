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


def keep_readings(conn, _version):
    """Keep the model's reading with the facts grounded from it, so a change to grounding alone maps it again."""
    conn.execute("""
        ALTER TABLE rolewatch_index.saved_facts ADD COLUMN reading_digest text, ADD COLUMN reading jsonb;
        CREATE INDEX saved_facts_reading ON rolewatch_index.saved_facts (reading_digest, read_digest)
            WHERE reading_digest IS NOT NULL;
        ALTER TABLE rolewatch_index.description_batches ADD COLUMN reading_digest text;
        COMMENT ON COLUMN rolewatch_index.saved_facts.reading IS
            'The model''s reply the facts were grounded from, under the step''s digest without its grounding refs '
            '(ai_steps.reading_digests). Passages the description holds are kept as {"$at": [start, end]} spans '
            '(description_facts.kept_reading). Null on reads saved before 2026-12-11 and on steps that keep none.';
    """)
