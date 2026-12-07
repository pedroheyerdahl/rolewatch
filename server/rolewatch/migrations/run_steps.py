"""Backfill ordered run steps before removing the old progress column."""


def migrate(conn, _version):
    conn.execute("""
        CREATE TABLE run_steps (
            workspace_id uuid NOT NULL DEFAULT current_setting('rolewatch.workspace_id')::uuid,
            run_id uuid NOT NULL,
            step_id text NOT NULL,
            position bigint NOT NULL,
            name text NOT NULL,
            state text NOT NULL,
            stage text,
            seen integer NOT NULL DEFAULT 0,
            error text,
            category text,
            triage_issue text,
            stop boolean NOT NULL DEFAULT false,
            payload jsonb NOT NULL DEFAULT '{}',
            search_count integer GENERATED ALWAYS AS (COALESCE(jsonb_array_length(payload->'searches'), 0)) STORED,
            PRIMARY KEY (workspace_id, run_id, step_id),
            UNIQUE (workspace_id, run_id, position),
            FOREIGN KEY (workspace_id, run_id) REFERENCES runs(workspace_id, id) ON DELETE CASCADE
        )
    """)
    copied = conn.execute("""
        INSERT INTO run_steps (workspace_id, run_id, step_id, position, name, state, stage, seen,
                               error, category, triage_issue, stop, payload)
        SELECT r.workspace_id, r.id, s->>'id', position, COALESCE(s->>'name', s->>'id'), s->>'state', s->>'stage',
               COALESCE((s->>'seen')::int, 0), s->>'error', s->>'category', s->>'triage_issue',
               COALESCE((s->>'stop')::boolean, false),
               s - ARRAY['id','name','state','stage','seen','error','category','triage_issue','stop']
        FROM runs r CROSS JOIN LATERAL jsonb_array_elements(r.sources) WITH ORDINALITY AS steps(s, position)
    """).rowcount
    total = conn.execute("SELECT COALESCE(sum(jsonb_array_length(sources)), 0) AS n FROM runs").fetchone()["n"]
    if copied != total:
        raise RuntimeError(f"Run step backfill copied {copied} of {total} rows.")
    # The old worker debited selections before fetching. Keep the debit even when the lead is still pending.
    conn.execute("""
        WITH selected AS (
            SELECT s.workspace_id,s.run_id,sum((s.payload->>'inspected')::int) AS total
            FROM run_steps s JOIN runs r ON r.workspace_id=s.workspace_id AND r.id=s.run_id
            WHERE r.state IN ('queued','running') AND s.step_id LIKE 'agent:step:%'
              AND (s.payload->>'inspected')::int>0
            GROUP BY s.workspace_id,s.run_id
        )
        INSERT INTO run_steps (workspace_id,run_id,step_id,position,name,state,payload)
        SELECT s.workspace_id,s.run_id,'agent:pages',1 + (
            SELECT max(position) FROM run_steps WHERE workspace_id=s.workspace_id AND run_id=s.run_id
        ),'Employer verification','ok',jsonb_build_object('inspected',COALESCE((p.payload->>'inspected')::int,0) + s.total)
        FROM selected s LEFT JOIN run_steps p
            ON p.workspace_id=s.workspace_id AND p.run_id=s.run_id AND p.step_id='agent:pages'
        ON CONFLICT (workspace_id,run_id,step_id) DO UPDATE SET payload=run_steps.payload || EXCLUDED.payload
    """)
    # Periodic rechecks have their own per-run allocation and were recorded as leads.
    conn.execute("""
        INSERT INTO run_steps (workspace_id,run_id,step_id,position,name,state,seen,payload)
        SELECT r.workspace_id,r.id,'agent:rechecks',COALESCE((
            SELECT max(s.position) FROM run_steps s WHERE s.workspace_id=r.workspace_id AND s.run_id=r.id
        ),0)+1,'Open web recheck','ok',count(*),jsonb_build_object('inspected',count(*) FILTER (WHERE l.state<>'pending'))
        FROM runs r JOIN discovery_leads l ON l.workspace_id=r.workspace_id AND l.run_id=r.id
        WHERE r.state IN ('queued','running') AND l.query='Open web recheck'
        GROUP BY r.workspace_id,r.id
    """)
    conn.execute("""
        ALTER TABLE run_steps ENABLE ROW LEVEL SECURITY;
        CREATE POLICY workspace_rows ON run_steps TO rolewatch_workspace
            USING (workspace_id = current_setting('rolewatch.workspace_id')::uuid);
        GRANT SELECT, INSERT, UPDATE, DELETE ON run_steps TO rolewatch_workspace;
        ALTER TABLE runs DROP COLUMN sources;
        ANALYZE run_steps;
    """)
    print(f"Verified {copied} backfilled run steps.", flush=True)
