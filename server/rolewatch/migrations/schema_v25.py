"""Apply saved review answers and remove assessment checkpoint tables."""


def migrate(conn):
    from ..screening_runs import mark_inbox_changed, settle_run
    from ..store import record_status

    answered = conn.execute("""
        UPDATE assessments a SET state='complete',error=NULL,retry_at=NULL,budget_deferred=false,
            result=(COALESCE(a.result, '{}'::jsonb) - 'review_question') || jsonb_build_object(
                'outcome', CASE a.review->>'decision' WHEN 'decline' THEN 'excluded' ELSE 'plausible' END,
                'reason', COALESCE(NULLIF(a.review->>'note', ''),
                                   'User chose to ' || (a.review->>'decision') || ' this assessment.'),
                'reviewed_by_user', true
            )
        FROM jobs j WHERE j.id=a.job_id
            AND a.state IN ('queued','running','error') AND a.review->>'decision' IN ('accept','decline')
        RETURNING a.run_id, CASE WHEN a.review->>'decision'='decline' AND j.current_version=a.version
                                     AND j.status='Not applied yet' AND j.duplicate_of IS NULL
                                THEN j.id END AS declined_job_id
    """).fetchall()
    for row in answered:
        if row["declined_job_id"]:
            record_status(conn, row["declined_job_id"], "Decided not to apply")
    if answered:
        run_ids = [row["run_id"] for row in answered if row["run_id"]]
        for run in conn.execute("SELECT id,state,error FROM runs WHERE id=ANY(%s)", (run_ids,)):
            # Revisit runs closed by assessment settlement and preserve other historical failures.
            partial_screening = run["state"] == "partial" and run["error"] == "Some sources or assessments failed."
            settle_run(conn, run["id"], collected=partial_screening)
        mark_inbox_changed(conn)
    conn.execute("""
        ALTER TABLE assessments ADD CONSTRAINT assessments_review_recorded
            CHECK (review IS NULL OR state NOT IN ('queued','running'));
        DROP TABLE IF EXISTS checkpoint_writes, checkpoint_blobs, checkpoints, checkpoint_migrations;
    """)
