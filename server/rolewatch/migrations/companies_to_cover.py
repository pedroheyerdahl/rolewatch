"""Companies to cover: one list per workspace. A company with a job board the workspace gave stays a watched source;
a company named without one is kept here under its employer registry key, so the index's source discovery looks for
its careers page."""
from psycopg.types.json import Jsonb

from ..employer_names import employer_key


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE covered_companies (
            workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
                REFERENCES rolewatch_control.workspaces(id) ON DELETE CASCADE,
            key text NOT NULL,
            name text NOT NULL,
            added_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, key)
        );
        ALTER TABLE covered_companies ENABLE ROW LEVEL SECURITY;
        CREATE POLICY workspace_rows ON covered_companies TO rolewatch_workspace
            USING (workspace_id = current_setting('rolewatch.workspace_id')::uuid);
        GRANT SELECT, INSERT, UPDATE, DELETE ON covered_companies TO rolewatch_workspace;
        -- The list shows how far the index covers each company.
        GRANT SELECT (source_id) ON rolewatch_index.posting_presence TO rolewatch_workspace;
        GRANT SELECT (employer_key) ON rolewatch_index.discovery_employers TO rolewatch_workspace;
    """)
    # Preferred employers move out of the search preferences. A company whose board is watched is already covered.
    watched = {(row["workspace_id"], employer_key(row["name"]))
               for row in conn.execute("SELECT workspace_id,name FROM sources WHERE watched")}
    moved = {}
    for row in conn.execute("""
            SELECT p.workspace_id, e.value AS name FROM profile p
            CROSS JOIN jsonb_array_elements_text(COALESCE(p.data#>'{criteria,preferred_employers}','[]')) AS e(value)"""):
        name = " ".join(row["name"].split())
        if (key := employer_key(name)) and (row["workspace_id"], key) not in watched:
            moved.setdefault((row["workspace_id"], key), name)
    conn.execute("""INSERT INTO covered_companies (workspace_id,key,name)
                    SELECT workspace_id,key,name FROM jsonb_to_recordset(%s) AS r(workspace_id uuid,key text,name text)""",
                 (Jsonb([{"workspace_id": str(workspace), "key": key, "name": name}
                         for (workspace, key), name in moved.items()]),))
    conn.execute("""UPDATE profile SET data=data #- '{criteria,preferred_employers}'
                    WHERE data->'criteria' ? 'preferred_employers'""")
