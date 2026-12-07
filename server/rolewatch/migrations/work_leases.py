"""Upgrade interrupted work to the shared queue."""


def migrate(conn, _version):
    # Version 9 workers hold this session lock and cannot participate in leasing.
    if not conn.execute("SELECT pg_try_advisory_xact_lock(111918) AS stopped").fetchone()["stopped"]:
        raise RuntimeError("Stop the old Rolewatch worker before migrating to schema version 10.")

    from ..screening_runs import MAX_ATTEMPTS, mark_inbox_changed, settle_run

    conn.execute("""
        ALTER TABLE runs ADD COLUMN worker_id uuid, ADD COLUMN claim_id uuid, ADD COLUMN lease_expires_at timestamptz;
        ALTER TABLE assessments ADD COLUMN worker_id uuid, ADD COLUMN claim_id uuid,
            ADD COLUMN lease_expires_at timestamptz;
        ALTER TABLE rolewatch_control.workspaces ADD COLUMN last_worker_heartbeat_at timestamptz,
            ADD COLUMN last_assessment_claim_at timestamptz;
        ALTER TABLE runs RENAME COLUMN start_deadline TO scheduled_for;
        -- Version 9 could record the same slot twice. Keep both runs and give one the slot.
        WITH legacy_slots AS (
            SELECT workspace_id,id,row_number() OVER (
                PARTITION BY workspace_id,scheduled_for
                ORDER BY CASE WHEN state IN ('queued','running') THEN 0
                              WHEN collection_started_at IS NOT NULL THEN 1 ELSE 2 END,
                         created_at,id
            ) AS slot_rank
            FROM runs WHERE scheduled_for IS NOT NULL
        )
        UPDATE runs r SET scheduled_for=CASE WHEN s.slot_rank=1 THEN r.scheduled_for-interval '1 minute' END
        FROM legacy_slots s WHERE (r.workspace_id,r.id)=(s.workspace_id,s.id);
        DROP INDEX runs_queued_start_deadline;
        CREATE UNIQUE INDEX runs_scheduled_slot ON runs(workspace_id,scheduled_for) WHERE scheduled_for IS NOT NULL;

        UPDATE run_steps s SET state='error' FROM runs r
        WHERE (s.workspace_id,s.run_id)=(r.workspace_id,r.id) AND r.state='running' AND s.state='running';

        CREATE INDEX runs_expiring_lease ON runs(lease_expires_at) WHERE state='running';
        CREATE INDEX assessments_expiring_lease ON assessments(lease_expires_at) WHERE state='running';
        CREATE INDEX assessments_ready_by_workspace ON assessments(workspace_id, run_id, version) WHERE state='queued';
    """)
    runs = conn.execute("UPDATE runs SET state='queued' WHERE state='running'").rowcount
    failed = conn.execute("""
        UPDATE assessments SET state='error',retry_at=NULL,budget_deferred=false,
            error='Worker stopped repeatedly on this assessment'
        WHERE state IN ('queued','running') AND attempts>=%s RETURNING workspace_id,run_id
    """, (MAX_ATTEMPTS,)).fetchall()
    affected = {}
    for task in failed:
        affected.setdefault(task["workspace_id"], set()).add(task["run_id"])
    for workspace_id, run_ids in affected.items():
        conn.execute("SET LOCAL ROLE rolewatch_workspace")
        conn.execute("SELECT set_config('rolewatch.workspace_id',%s,true)", (str(workspace_id),))
        for run_id in run_ids - {None}:
            # Schema 9 has no notification columns; migration 12 marks these workspaces as notified.
            settle_run(conn, run_id, notify=False)
        mark_inbox_changed(conn)
        conn.execute("RESET ROLE")
    recovered = conn.execute("UPDATE assessments SET state='queued' WHERE state='running'").rowcount
    conn.execute("CREATE UNIQUE INDEX one_collecting_run_per_workspace ON runs(workspace_id) WHERE state='running'")
    print(f"Requeued {runs} interrupted runs and {recovered} assessments. "
          f"Marked {len(failed)} exhausted assessments as failed.", flush=True)
