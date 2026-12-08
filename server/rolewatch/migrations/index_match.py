"""Store one shared embedding per posting version."""

def migrate(conn, _version):
    conn.execute("""
        CREATE EXTENSION IF NOT EXISTS vector;

        -- Version is a content digest and stays the same when dedup moves a posting.
        CREATE TABLE rolewatch_index.embeddings (
            version text PRIMARY KEY,
            model text NOT NULL,
            embedding halfvec NOT NULL
        );
        GRANT SELECT ON rolewatch_index.embeddings TO rolewatch_workspace;
    """)
