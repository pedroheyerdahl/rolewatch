"""Retire synthetic runs and move unfinished manual assessments to model screening."""


def migrate(conn):
    from ..screening_runs import settle_run
    from ..store import POLICY, assessment_version, queue_assessment, screening_profile

    conn.execute("""
        -- Remove synthetic rows before the inbox starts reading the whole workspace.
        CREATE TEMP TABLE retired_demo_jobs ON COMMIT DROP AS
            SELECT id FROM jobs WHERE posting @> '{"raw":{"demo":true}}';
        CREATE TEMP TABLE retired_assessment_threads ON COMMIT DROP AS
            SELECT a.version FROM assessments a
            LEFT JOIN jobs j ON j.id=a.job_id AND j.current_version=a.version
            WHERE a.job_id IN (SELECT id FROM retired_demo_jobs)
               OR (a.input->>'mode'='manual' AND a.state IN ('queued','running','review')
                   AND a.review IS NULL AND j.status='Not applied yet');

        -- Some workspaces have never started a worker and have no checkpoint tables.
        DO $$
        BEGIN
            IF to_regclass('checkpoints') IS NOT NULL THEN
                DELETE FROM checkpoint_writes WHERE thread_id IN (SELECT version FROM retired_assessment_threads);
                DELETE FROM checkpoint_blobs WHERE thread_id IN (SELECT version FROM retired_assessment_threads);
                DELETE FROM checkpoints WHERE thread_id IN (SELECT version FROM retired_assessment_threads);
            END IF;
        END
        $$;

        DELETE FROM decision_feedback WHERE job_id IN (SELECT id FROM retired_demo_jobs);
        DELETE FROM application_events WHERE job_id IN (SELECT id FROM retired_demo_jobs);
        DELETE FROM job_sources WHERE job_id IN (SELECT id FROM retired_demo_jobs);
        DELETE FROM assessments WHERE job_id IN (SELECT id FROM retired_demo_jobs);
        DELETE FROM jobs WHERE id IN (SELECT id FROM retired_demo_jobs);
        DELETE FROM runs WHERE kind='demo';

        -- Keep the provenance of imported openings and finish any already queued assessments.
        UPDATE runs SET state='partial',finished_at=now(),error='Posting-link import was retired.'
        WHERE kind='links' AND state IN ('queued','running');
        DROP TABLE known_jobs;

        DROP INDEX runs_recent;
        CREATE INDEX runs_recent ON runs (created_at DESC,id DESC) WHERE kind IN ('search','live');
    """)

    # Demo assessments are gone. The remaining selected threads belonged to unanswered manual reviews.
    runs = set()
    rows = conn.execute("""SELECT a.version,a.job_id,a.run_id,a.input
                           FROM assessments a JOIN retired_assessment_threads USING (version)""")
    for row in rows:
        envelope = row["input"]
        envelope.pop("mode")
        envelope["profile"] = screening_profile(envelope["profile"])
        envelope["policy"] = POLICY
        version = assessment_version(envelope["posting"], envelope["profile"], POLICY)
        queue_assessment(conn, version, row["job_id"], row["run_id"], envelope)
        conn.execute("UPDATE jobs SET current_version=%s WHERE id=%s", (version, row["job_id"]))
        conn.execute("UPDATE assessments SET state='superseded' WHERE version=%s", (row["version"],))
        if row["run_id"]:
            runs.add(row["run_id"])

    for run_id in runs:
        conn.execute("""UPDATE runs SET state='screening',finished_at=NULL
                        WHERE id=%s AND kind IN ('search','live') AND state IN ('complete','partial')
                          AND EXISTS (SELECT FROM assessments WHERE run_id=runs.id AND state IN ('queued','running'))""",
                     (run_id,))
        settle_run(conn, run_id)
