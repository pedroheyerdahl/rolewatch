"""Embed index openings with pgvector and record each workspace's matches from the index."""


def migrate(conn, _version):
    # Creating the extension needs a superuser. On a hosted database an administrator creates it first.
    conn.execute("""
        CREATE EXTENSION IF NOT EXISTS vector;

        -- The model names its dimension, so a model change re-embeds openings without a migration.
        CREATE TABLE rolewatch_index.embeddings (
            opening_id bigint PRIMARY KEY REFERENCES rolewatch_index.openings(id),
            model text NOT NULL,
            embedding vector NOT NULL,
            embedded_at timestamptz NOT NULL
        );
        CREATE INDEX embeddings_embedded_at ON rolewatch_index.embeddings (embedded_at);
        GRANT SELECT ON rolewatch_index.embeddings TO rolewatch_workspace;

        CREATE TABLE index_matches (
            workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid,
            run_id uuid NOT NULL,
            mode text NOT NULL CHECK (mode IN ('shadow','live')),
            matched_through timestamptz NOT NULL,
            title_triage jsonb,
            report jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, run_id),
            FOREIGN KEY (workspace_id, run_id) REFERENCES runs(workspace_id, id) ON DELETE CASCADE
        );
        CREATE INDEX index_matches_created_at ON index_matches (workspace_id, created_at);
        ALTER TABLE index_matches ENABLE ROW LEVEL SECURITY;
        CREATE POLICY workspace_rows ON index_matches TO rolewatch_workspace
            USING (workspace_id = current_setting('rolewatch.workspace_id')::uuid);
        GRANT SELECT, INSERT, UPDATE, DELETE ON index_matches TO rolewatch_workspace;
    """)
