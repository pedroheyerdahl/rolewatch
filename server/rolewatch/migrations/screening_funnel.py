"""Screening decides location from posting facts, so the posting no longer carries a location scope. An assessment
names its profile by digest, and each profile is saved once per workspace instead of in every assessment input."""
from ..queues import PROFILE_DIGEST


def migrate(conn, _version):
    conn.execute("ALTER TABLE jobs DROP COLUMN posting_location_scope")
    conn.execute("""
        CREATE TABLE screening_profiles (
            workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid
                REFERENCES rolewatch_control.workspaces(id),
            digest text NOT NULL,
            profile jsonb NOT NULL,
            PRIMARY KEY (workspace_id, digest)
        );
        ALTER TABLE screening_profiles ENABLE ROW LEVEL SECURITY;
        CREATE POLICY workspace_rows ON screening_profiles TO rolewatch_workspace
            USING (workspace_id = current_setting('rolewatch.workspace_id')::uuid);
        GRANT SELECT, INSERT ON screening_profiles TO rolewatch_workspace;
    """)
    digest = PROFILE_DIGEST.format("input->'profile'")
    conn.execute(f"""
        INSERT INTO screening_profiles (workspace_id, digest, profile)
        SELECT DISTINCT ON (workspace_id, {digest}) workspace_id, {digest}, input->'profile'
        FROM assessments WHERE input ? 'profile'
    """)
    moved = conn.execute(f"""
        UPDATE assessments SET input = input - 'profile' || jsonb_build_object('profile_digest', {digest})
        WHERE input ? 'profile'
    """).rowcount
    print(f"Moved the profile out of {moved} assessment inputs.", flush=True)
