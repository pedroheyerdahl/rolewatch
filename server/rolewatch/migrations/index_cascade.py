"""Persist shadow evidence and index candidates' workspace identities."""
from psycopg import sql


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE index_matches (
            workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid,
            run_id uuid NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            report jsonb,
            PRIMARY KEY (workspace_id,run_id),
            FOREIGN KEY (workspace_id,run_id) REFERENCES runs(workspace_id,id) ON DELETE CASCADE
        );
        CREATE INDEX index_matches_pending ON index_matches (created_at) WHERE report IS NULL;
        CREATE INDEX posting_presence_key ON rolewatch_index.posting_presence (posting_key);
        GRANT SELECT (posting_key, opening_id) ON rolewatch_index.posting_presence TO rolewatch_workspace;

        CREATE TABLE index_match_title_triage (
            workspace_id uuid PRIMARY KEY DEFAULT current_setting('rolewatch.workspace_id')::uuid
                REFERENCES rolewatch_control.workspaces(id) ON DELETE CASCADE,
            cache jsonb
        );

        CREATE TABLE index_job_openings (
            workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid,
            job_id text NOT NULL,
            opening_id bigint NOT NULL REFERENCES rolewatch_index.openings(id),
            PRIMARY KEY (workspace_id,job_id,opening_id),
            FOREIGN KEY (workspace_id,job_id) REFERENCES jobs(workspace_id,id) ON DELETE CASCADE
        );
    """)
    for name in ("index_matches", "index_match_title_triage", "index_job_openings"):
        table = sql.Identifier(name)
        conn.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(table))
        conn.execute(sql.SQL("""CREATE POLICY workspace_rows ON {} TO rolewatch_workspace
            USING (workspace_id=current_setting('rolewatch.workspace_id')::uuid)""").format(table))
        conn.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON {} TO rolewatch_workspace").format(table))


def show_closure_signs(conn, _version):
    """Let a job card say its posting may be closed because the board it sits on went unread: the workspace reads
    which source each live copy is on."""
    conn.execute("GRANT SELECT (source_id) ON rolewatch_index.posting_presence TO rolewatch_workspace")
