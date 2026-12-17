"""Match every account after each index refresh instead of on a schedule, and remember inbox visits."""


def migrate(conn, _version):
    conn.execute("""
        -- A schedule with no times was the paused setting. Every other schedule gives way to the index refreshes.
        UPDATE profile SET data=(data - 'search_schedule') || CASE
            WHEN data->'search_schedule'->>'mode'='daily'
             AND jsonb_array_length(COALESCE(data->'search_schedule'->'times','[]'::jsonb))=0
            THEN '{"matches_paused":true}'::jsonb ELSE '{}'::jsonb END
        WHERE data ? 'search_schedule';

        -- When a job first reached the inbox, so the inbox can count what is new since the last visit.
        ALTER TABLE jobs ADD COLUMN surfaced_at timestamptz;
        UPDATE jobs j SET surfaced_at=now() WHERE EXISTS (
            SELECT FROM assessments a WHERE (a.workspace_id,a.job_id)=(j.workspace_id,j.id)
              AND a.state='complete' AND a.result->>'outcome' IN ('strong','plausible','needs_review'));

        ALTER TABLE rolewatch_control.workspaces ADD COLUMN inbox_visited_at timestamptz,
            ADD COLUMN previous_inbox_visit_at timestamptz;
        GRANT SELECT (inbox_visited_at, previous_inbox_visit_at),
            UPDATE (inbox_visited_at, previous_inbox_visit_at) ON rolewatch_control.workspaces TO rolewatch_workspace;
    """)


def drop_pause(conn, _version):
    """Accounts are no longer paused by hand: one nobody uses stops being matched after two weeks on its own."""
    conn.execute("UPDATE profile SET data=data - 'matches_paused' WHERE data ? 'matches_paused'")


def prioritize_screening(conn, _version):
    conn.execute("ALTER TABLE assessments ADD COLUMN priority_requested boolean NOT NULL DEFAULT false")



def resume_legacy_billing_runs(conn, _version):
    """Put legacy billing-paused runs back under the normal screening worker."""
    conn.execute("UPDATE runs SET state='screening',error=NULL WHERE state='paused'")
