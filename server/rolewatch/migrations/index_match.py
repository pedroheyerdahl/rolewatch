"""Store one shared embedding per posting version."""

def migrate(conn, _version):
    conn.execute("""
        CREATE EXTENSION IF NOT EXISTS vector;

        ALTER TABLE rolewatch_index.openings ADD COLUMN current_version_since timestamptz;
        CREATE INDEX openings_current_version_since ON rolewatch_index.openings (current_version_since)
            WHERE state = 'open' AND current_version_since IS NOT NULL;

        -- Version is a content digest and stays the same when dedup moves a posting.
        CREATE TABLE rolewatch_index.embeddings (
            version text PRIMARY KEY,
            model text NOT NULL,
            embedding vector NOT NULL
        );
        GRANT SELECT ON rolewatch_index.embeddings TO rolewatch_workspace;
    """)
