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


def location_keys(conn, _version):
    conn.execute("""
        -- The searches a posting version's location facts leave it in, computed once by the index's facts scan.
        CREATE TABLE rolewatch_index.location_keys (
            opening_id bigint NOT NULL,
            version text NOT NULL,
            revision text NOT NULL,
            board_read boolean NOT NULL,
            -- The posting text's read digests (full and capped), so saving a new read drops the keys at once.
            read_digests text[] NOT NULL,
            -- The latest save among the location and detail reads the keys were computed from.
            reads_saved_at timestamptz,
            -- NULL when every search keeps the version.
            keys text[],
            PRIMARY KEY (opening_id, version)
        );
        CREATE INDEX location_keys_read_digests ON rolewatch_index.location_keys USING gin (read_digests);
        GRANT SELECT ON rolewatch_index.location_keys TO rolewatch_workspace;
    """)
