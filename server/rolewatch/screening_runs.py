"""Persist search-run and screening transitions for the request and worker paths."""
from concurrent.futures import CancelledError
from datetime import datetime, timezone

from openai import APIStatusError
from psycopg.types.json import Jsonb

from .config import DAILY_RUN_RECHECK_CALLS, DAILY_SCREENING_CALLS, admin_screening_call_limit, admin_subject
from .paid_usage import ACCOUNT_SCREENING, LIFETIME_RESERVATION_PENDING, RUN_RECHECKS, SCREENING_LIMIT_MESSAGE, PaidUsageLimit
from .queues import CANONICAL_JOB, CURRENT_PROFILE_QUESTION, INBOX_CANDIDATE, NOT_BLOCKED, OPEN, QUESTION_FACT_ID
from .source_http import retry_after_seconds
from .store import (SCREENING_DAY, TRACKED_BOARD_RECHECK, WorkspaceBlocked, check_run_cancelled, check_worker_stopping, current_workspace_id,
                    db, enqueue_run, profile_data, save_profile, screening_profile, version_posting)
from .telemetry import ERROR_DETAIL_LIMIT, EXA_QUOTA_ERROR, LIFETIME_BUDGET_ERROR, OPENAI_QUOTA_ERROR, event, failure_reason

MAX_ATTEMPTS = 3
RUN_CAN_START = "(collection_started_at IS NOT NULL OR start_deadline IS NULL OR start_deadline>clock_timestamp())"
# Assessments wait on the model, so a few run at once.
CONCURRENT_ASSESSMENTS = 4
RECHECK = """EXISTS (SELECT FROM assessments prior
    WHERE prior.job_id=a.job_id AND prior.version<>a.version AND prior.result IS NOT NULL)"""
ACTIONABLE_ASSESSMENT = f"""{CANONICAL_JOB} AND j.current_version=a.version AND j.status='Not applied yet'
    AND EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board)"""


class RunControlError(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def _lock_search_run_state(conn, run_id):
    row = conn.execute("SELECT state FROM runs WHERE id=%s AND kind IN ('search','live','rescreen') FOR UPDATE",
                       (run_id,)).fetchone()
    if not row:
        raise RunControlError("not_found", "Run not found")
    return row["state"]


def set_screening_paused(conn, run_id, paused):
    if _lock_search_run_state(conn, run_id) not in ("screening", "paused"):
        raise RunControlError("conflict", "This run has no screening to pause or resume.")
    conn.execute("UPDATE runs SET state=%s WHERE id=%s", ("paused" if paused else "screening", run_id))
    if paused:
        return "paused"
    return settle_run(conn, run_id)


def cancel_run(conn, run_id):
    state = _lock_search_run_state(conn, run_id)
    if state == "cancelled":
        return
    if state not in ("queued", "running", "screening", "paused"):
        raise RunControlError("conflict", "This run has already finished.")
    conn.execute("""UPDATE runs SET cancelled_after_collection=(state IN ('screening','paused')),
                    state='cancelled',finished_at=now(),error=NULL WHERE id=%s""", (run_id,))
    conn.execute("UPDATE run_steps SET state='cancelled' WHERE run_id=%s AND state='running'", (run_id,))
    cancelled = conn.execute("""UPDATE assessments SET state='cancelled',retry_at=NULL,budget_deferred=false,error=NULL
                                WHERE run_id=%s AND state IN ('queued','running')""", (run_id,))
    if cancelled.rowcount:
        mark_inbox_changed(conn)


def accept_review(conn, job_id, version, note):
    task = conn.execute("SELECT run_id FROM assessments WHERE version=%s AND job_id=%s AND state='review'",
                        (version, job_id)).fetchone()
    if not task:
        return False
    _lock_assessment_run(conn, task)
    result = {"outcome": "plausible", "reason": note or "User chose to accept this assessment.",
              "reviewed_by_user": True}
    changed = conn.execute(
        f"""WITH current_job AS (
                SELECT j.current_version FROM jobs j
                WHERE j.id=%(id)s AND j.current_version=%(version)s
                  AND {INBOX_CANDIDATE} AND {NOT_BLOCKED} AND {CANONICAL_JOB}
                FOR UPDATE
            )
            UPDATE assessments a SET state='complete',error=NULL,retry_at=NULL,budget_deferred=false,
                review=%(review)s,result=(COALESCE(a.result,'{{}}'::jsonb) - 'review_question') || %(result)s
            FROM current_job j WHERE a.version=j.current_version AND a.state='review'""",
        {"review": Jsonb({"decision": "accept", "note": note}), "result": Jsonb(result), "id": job_id, "version": version},
    ).rowcount
    if changed:
        if task["run_id"]:
            settle_run(conn, task["run_id"])
        mark_inbox_changed(conn)
    return bool(changed)


def answer_profile_question(conn, job_id, version, decision):
    profile = profile_data(conn, lock=True)
    row = conn.execute(f"""SELECT a.result->'profile_question' AS question
        FROM jobs j JOIN assessments a ON a.version=j.current_version
        WHERE j.id=%s AND j.current_version=%s AND {CANONICAL_JOB} AND {CURRENT_PROFILE_QUESTION}
        FOR UPDATE OF j""", (job_id, version)).fetchone()
    if not row:
        return False
    question = row["question"]
    fact_id = question["fact_id"]
    if any(fact["id"] == fact_id for fact in profile["facts"]):
        return False
    prefix = "Experience" if decision == "yes" else "No experience"
    profile["facts"].append({"id": fact_id, "text": f"{prefix} with {question['experience']}."})
    save_profile(conn, profile)
    _rescreen_question_jobs(conn, profile, fact_id)
    mark_inbox_changed(conn)
    return True


def refresh_scheduled_queue(conn) -> bool:
    """Expire missed starts and report whether a scheduled run is waiting."""
    return conn.execute("""
        WITH expired AS (
            UPDATE runs SET state='cancelled', finished_at=start_deadline,
                            error='Scheduled time passed before collection started'
            WHERE state='queued' AND collection_started_at IS NULL AND start_deadline<=statement_timestamp()
        )
        SELECT EXISTS (
            SELECT FROM runs WHERE state='queued' AND collection_started_at IS NULL
                AND start_deadline>statement_timestamp()
        ) AS waiting
    """).fetchone()["waiting"]


def claim_run(conn):
    return conn.execute(f"""
        WITH candidate AS (
            SELECT id FROM runs WHERE state='queued'
              AND {RUN_CAN_START}
            ORDER BY (collection_started_at IS NULL AND start_deadline IS NOT NULL) DESC, kind='rescreen', created_at, id
            LIMIT 1 FOR UPDATE SKIP LOCKED
        )
        UPDATE runs r SET state='running', collection_started_at=COALESCE(r.collection_started_at,now())
        FROM candidate WHERE r.id=candidate.id
          AND {RUN_CAN_START}
        RETURNING r.*
    """).fetchone()


def claim_assessments(conn):
    """Give first assessments priority and claim final attempts alone."""
    return conn.execute(f"""
        WITH candidates AS (
            SELECT a.version, a.job_id, a.attempts, a.attempts+1 AS next_attempt,
                   {RECHECK} AS recheck, r.created_at
            FROM assessments a
            LEFT JOIN runs r ON r.id=a.run_id
            WHERE a.state='queued'
              AND a.attempts < %(max_attempts)s
              AND r.state IS DISTINCT FROM 'paused'
              AND (a.retry_at IS NULL OR a.retry_at <= now())
            ORDER BY recheck,r.created_at,a.version
            LIMIT %(batch_size)s
        ), ranked AS (
            SELECT *, row_number() OVER priority AS position, first_value(next_attempt) OVER priority AS first_attempt,
                   first_value(recheck) OVER priority AS first_recheck
            FROM candidates
            WINDOW priority AS (ORDER BY recheck,created_at,version)
        ), batch AS (
            SELECT *
            FROM ranked
            WHERE position=1 OR (recheck=first_recheck AND GREATEST(next_attempt,first_attempt) < %(max_attempts)s)
        ), claimed AS (
            -- The last attempt is counted when an assessment thread starts it.
            UPDATE assessments a SET state='running',retry_at=NULL,budget_deferred=false,
                attempts=CASE WHEN c.next_attempt=%(max_attempts)s THEN c.attempts ELSE c.next_attempt END
            FROM batch c JOIN jobs j ON j.id=c.job_id
            WHERE a.version=c.version AND a.state='queued' AND a.attempts=c.attempts
            RETURNING a.*, c.next_attempt AS attempt, c.recheck, {ACTIONABLE_ASSESSMENT} AS actionable
        )
        SELECT claimed.* FROM batch c JOIN claimed USING (version)
        ORDER BY c.position
    """, {"max_attempts": MAX_ATTEMPTS, "batch_size": CONCURRENT_ASSESSMENTS}).fetchall()


def claim_work(conn):
    run = claim_run(conn)
    return run, [] if run else claim_assessments(conn)


def screening_call_limit(conn) -> int:
    workspace = current_workspace_id()
    subject = admin_subject()
    override = admin_screening_call_limit()
    if not subject or override is None or override <= DAILY_SCREENING_CALLS:
        return DAILY_SCREENING_CALLS
    admin = conn.execute("SELECT 1 FROM rolewatch_control.workspaces WHERE id=%s AND auth_subject=%s",
                         (workspace, subject)).fetchone()
    return override if admin else DAILY_SCREENING_CALLS


def reserve_screening_usage(conn):
    return conn.execute(f"""
        INSERT INTO screening_usage(day,used) VALUES ({SCREENING_DAY},1)
        ON CONFLICT (workspace_id,day) DO UPDATE SET used=screening_usage.used+1
        WHERE screening_usage.used < %s RETURNING used
    """, (screening_call_limit(conn),)).fetchone() is not None


def reserve_screening_call(assessment_version=None, *, recheck_run_id=None):
    check_worker_stopping()
    # Reserve both allowances before calling the provider. A failed reservation rolls back both.
    with db() as conn:
        if recheck_run_id and not conn.execute(f"""
            UPDATE runs
            SET recheck_calls=CASE WHEN recheck_usage_day={SCREENING_DAY} THEN recheck_calls+1 ELSE 1 END,
                recheck_usage_day={SCREENING_DAY}
            WHERE id=%s AND (recheck_usage_day IS DISTINCT FROM {SCREENING_DAY} OR recheck_calls<%s)
            RETURNING id
        """, (recheck_run_id, DAILY_RUN_RECHECK_CALLS)).fetchone():
            message, reason = "This run reached its daily recheck limit.", RUN_RECHECKS
        elif assessment_version is not None and not conn.execute(
            "SELECT 1 FROM assessments WHERE version=%s AND state='running'", (assessment_version,),
        ).fetchone():
            raise CancelledError
        elif not reserve_screening_usage(conn):
            message, reason = SCREENING_LIMIT_MESSAGE, ACCOUNT_SCREENING
        else:
            return
        day = conn.execute(f"SELECT {SCREENING_DAY} AS day").fetchone()["day"]
        raise PaidUsageLimit(message, day, reason=reason)


def start_final_attempt(conn, task):
    return conn.execute(
        "UPDATE assessments SET attempts=%s WHERE version=%s AND state='running' AND attempts=%s",
        (task["attempt"], task["version"], task["attempts"]),
    ).rowcount == 1


def recover_work(conn):
    runs = conn.execute("""
        WITH interrupted AS (
            UPDATE runs SET state='queued' WHERE state='running' RETURNING id
        ), failed_steps AS (
            UPDATE run_steps s SET state='error' FROM interrupted r WHERE s.run_id=r.id AND s.state='running'
        )
        SELECT count(*) AS total FROM interrupted
    """).fetchone()["total"]
    exhausted = "a.attempts >= %s AND a.state IN ('queued','running')"
    # Lock collected runs before changing their assessments, as cancellation and completion do.
    affected_runs = conn.execute(f"""SELECT id FROM runs WHERE state IN ('screening','paused') AND id IN (
        SELECT run_id FROM assessments a WHERE {exhausted}
    ) ORDER BY id FOR UPDATE""", (MAX_ATTEMPTS,)).fetchall()
    failed = conn.execute(f"""UPDATE assessments a SET state='error',retry_at=NULL,budget_deferred=false,
                              error='Worker stopped repeatedly on this assessment'
                              WHERE {exhausted}""", (MAX_ATTEMPTS,)).rowcount
    assessments = conn.execute("UPDATE assessments SET state='queued' WHERE state='running'").rowcount
    # A new worker can have a higher allowance than the one that deferred this work.
    conn.execute(f"""UPDATE assessments SET retry_at=NULL,budget_deferred=false,error=NULL
                     WHERE state='queued' AND budget_deferred AND retry_at>now() AND error=%s
                       AND COALESCE((SELECT used FROM screening_usage WHERE day={SCREENING_DAY}), 0)<%s""",
                 (ACCOUNT_SCREENING, screening_call_limit(conn)))
    for run in affected_runs:
        settle_run(conn, run["id"])
    if failed:
        mark_inbox_changed(conn)
    event("worker_recovered", recovered_runs=runs, recovered_assessments=assessments)


def mark_inbox_changed(conn):
    conn.execute("UPDATE inbox_revision SET revision=revision+1")


def save_run_step(conn, run_id, step_id, name, *, state="ok", stage=None, seen=0, error=None,
                  category=None, triage_issue=None, stop=False, payload=None):
    """Write a step while holding the run lock. Updates keep the original position."""
    conn.execute("""INSERT INTO run_steps (run_id,step_id,name,state,stage,seen,error,category,triage_issue,stop,
                                            payload,position)
        SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,COALESCE(max(position),0)+1
        FROM run_steps WHERE run_id=%s
        ON CONFLICT (workspace_id,run_id,step_id) DO UPDATE
        SET name=EXCLUDED.name, state=EXCLUDED.state, stage=EXCLUDED.stage, seen=EXCLUDED.seen,
            error=EXCLUDED.error, category=EXCLUDED.category, triage_issue=EXCLUDED.triage_issue,
            stop=EXCLUDED.stop, payload=EXCLUDED.payload""",
        (run_id, step_id, name, state, stage, seen, error, category, triage_issue, stop, Jsonb(payload or {}), run_id))


def record_run_progress(conn, run_id, *, seen=0, new_versions=0, inbox_changed=False):
    conn.execute("UPDATE runs SET seen=seen+%s, new_versions=new_versions+%s WHERE id=%s",
                 (seen, new_versions, run_id))
    if new_versions or inbox_changed:
        mark_inbox_changed(conn)


def reserve_greenhouse_pay_read(conn, run_id, limit):
    check_run_cancelled(conn, run_id, lock=True)
    # Count attempted reads even if the board step was not saved.
    return conn.execute("""UPDATE runs SET greenhouse_pay_reads=greenhouse_pay_reads+1
        WHERE id=%s AND greenhouse_pay_reads < %s RETURNING id""", (run_id, limit)).fetchone() is not None


def refresh_discovery_seen(conn, run_id):
    conn.execute(
        """UPDATE runs SET
           seen=(SELECT COALESCE(sum(s.seen),0) FROM run_steps s WHERE s.run_id=runs.id
                   AND s.stage IS DISTINCT FROM 'screening'
                   AND s.step_id NOT LIKE 'agent:%%' AND s.step_id NOT LIKE 'exa:%%'
                   AND s.step_id NOT LIKE 'preferred:%%' AND s.step_id NOT IN ('hn:jobs','jobgether:jobs'))+
                (SELECT count(*) FROM discovery_leads WHERE run_id=%s)
           WHERE id=%s""", (run_id, run_id),
    )


def mark_run_failed(conn, run_id):
    failed = conn.execute("""UPDATE runs SET state='error',error='Run could not finish',finished_at=now()
        WHERE id=%s AND state<>'cancelled'""", (run_id,)).rowcount
    if failed:
        conn.execute("UPDATE run_steps SET state='error' WHERE run_id=%s AND state='running'", (run_id,))


RESCREEN_JOBS = f"FROM jobs j WHERE {CANONICAL_JOB} AND {OPEN} AND {NOT_BLOCKED}"


def queue_criteria_rescreen(conn, old, updated):
    if screening_profile(old) == screening_profile(updated):
        return
    # Saves hold the profile row lock, so concurrent edits share a pending run.
    needed = conn.execute(f"""
        SELECT NOT EXISTS (SELECT FROM runs WHERE kind='rescreen' AND state='queued')
           AND EXISTS (SELECT {RESCREEN_JOBS}) AS needed
    """).fetchone()["needed"]
    if needed:
        run_id = enqueue_run(conn, "rescreen")
        event("run_queued", run_id=str(run_id), kind="rescreen", outcome="criteria_changed")


def prepare_rescreen_batch(conn, run_id, profile, after, limit):
    check_run_cancelled(conn, run_id, lock=True)
    jobs = conn.execute(f"""SELECT j.id,j.posting {RESCREEN_JOBS} AND j.id>%s
                            ORDER BY j.id LIMIT %s""", (after, limit)).fetchall()
    for job in jobs:
        version_posting(conn, job["posting"], profile, run_id)
    if jobs:
        mark_inbox_changed(conn)
    return (jobs[-1]["id"] if jobs else after), len(jobs)


def finish_rescreen(conn, run_id, seen):
    # A restart scans from the beginning and reuses versions already written by this run.
    conn.execute("""UPDATE runs SET seen=%s,
                    new_versions=(SELECT count(*) FROM assessments WHERE run_id=runs.id)
                    WHERE id=%s""", (seen, run_id))
    settle_run(conn, run_id, collected=True)


def requeue_rescreen(conn, run_id):
    conn.execute("UPDATE runs SET state='queued' WHERE id=%s AND kind='rescreen' AND state='running'", (run_id,))


def retry_rescreen(conn, run_id):
    retried = conn.execute("""UPDATE runs SET state='queued',error=NULL,finished_at=NULL WHERE id=%s
                              AND kind='rescreen' AND state='error' RETURNING id""", (run_id,)).fetchone()
    if not retried:
        raise RunControlError("conflict", "Only failed inbox updates can be retried.")


def _rescreen_question_jobs(conn, profile, fact_id):
    jobs = conn.execute(f"""SELECT j.posting
        FROM jobs j JOIN assessments a ON a.version=j.current_version
        WHERE {CANONICAL_JOB} AND {CURRENT_PROFILE_QUESTION} AND {QUESTION_FACT_ID}=%s
        ORDER BY j.id""", (fact_id,)).fetchall()
    if jobs:
        run_id = enqueue_run(conn, "rescreen")
        conn.execute("UPDATE runs SET collection_started_at=now() WHERE id=%s", (run_id,))
        for job in jobs:
            version_posting(conn, job["posting"], profile, run_id)
        finish_rescreen(conn, run_id, len(jobs))


def settle_run(conn, run_id, *, collected=False):
    """Close a collected run once its assessments finish: screening, then complete or partial."""
    row = conn.execute("SELECT kind,state FROM runs WHERE id=%s FOR UPDATE", (run_id,)).fetchone()
    # A run interrupted during collection is queued again. Its assessments must not close it.
    if not row or row["state"] == "cancelled" or not (collected or row["state"] in ("screening", "paused")):
        return
    pending = conn.execute(
        "SELECT 1 FROM assessments WHERE run_id=%s AND state IN ('queued','running') LIMIT 1", (run_id,),
    ).fetchone()
    if pending and row["state"] == "paused":
        return
    failures = False
    if row["kind"] != "rescreen":
        steps = conn.execute("""SELECT count(*) AS total,
            count(*) FILTER (WHERE state IN ('error','partial')) AS failures
            FROM run_steps WHERE run_id=%s""", (run_id,)).fetchone()
        failures = bool(steps["failures"])
        if not steps["total"]:
            failures = not conn.execute(
                """SELECT 1 FROM discovery_leads WHERE run_id=%s AND query=%s
                   AND state IN ('verified','known','not_listed') LIMIT 1""",
                (run_id, TRACKED_BOARD_RECHECK),
            ).fetchone()
        failures |= bool(conn.execute(
            """SELECT 1 FROM discovery_leads WHERE run_id=%s
               AND state='board_unavailable' LIMIT 1""",
            (run_id,),
        ).fetchone())
    failures |= bool(conn.execute(
        "SELECT 1 FROM assessments WHERE run_id=%s AND state='error' LIMIT 1", (run_id,),
    ).fetchone())
    state = "screening" if pending else ("partial" if failures else "complete")
    conn.execute(
        """UPDATE runs SET state=%s,
            finished_at=CASE WHEN %s THEN NULL WHEN state='partial' THEN COALESCE(finished_at,now()) ELSE now() END,
            error=%s WHERE id=%s""",
        (state, bool(pending), "Some sources or assessments failed." if failures else None, run_id),
    )
    return state


def _lock_assessment_run(conn, task):
    # Cancellation and assessment completion both take the run lock before writing assessments.
    if task["run_id"]:
        conn.execute("SELECT id FROM runs WHERE id=%s FOR UPDATE", (task["run_id"],))


def _record_screening_issue(conn, run_id, category):
    step_id = f"screening:{category}"
    if conn.execute("""SELECT 1 FROM runs r WHERE r.id=%s AND r.kind<>'rescreen'
        AND r.state IN ('screening','paused')
        AND NOT EXISTS (SELECT FROM run_steps WHERE run_id=r.id AND step_id=%s)""",
        (run_id, step_id)).fetchone():
        save_run_step(conn, run_id, step_id, "Screening follow-up", state="partial",
                      stage="screening", category=category)


def record_assessment_result(conn, task, data, *, issues=()):
    _lock_assessment_run(conn, task)
    question = data.get("profile_question") if data["outcome"] == "needs_review" else None
    # Take the same lock as the answer request so either side can queue the recheck.
    profile = profile_data(conn, lock=True) if question else None
    changed = conn.execute("""UPDATE assessments SET state='complete',error=NULL,result=%s
                              WHERE version=%s AND state='running'""", (Jsonb(data), task["version"])).rowcount
    if changed and question and any(fact["id"] == question["fact_id"] for fact in profile["facts"]):
        _rescreen_question_jobs(conn, profile, question["fact_id"])
    if changed and task["run_id"]:
        for category in sorted({EXA_QUOTA_ERROR, OPENAI_QUOTA_ERROR, LIFETIME_BUDGET_ERROR}.intersection(issues)):
            _record_screening_issue(conn, task["run_id"], category)
        settle_run(conn, task["run_id"])
    if changed:
        mark_inbox_changed(conn)


def supersede_assessment(conn, task):
    _lock_assessment_run(conn, task)
    conn.execute("UPDATE assessments SET state='superseded',error=NULL WHERE version=%s AND state='running'",
                 (task["version"],))
    if task["run_id"]:
        settle_run(conn, task["run_id"])


def record_assessment_failure(conn, task, exc):
    _lock_assessment_run(conn, task)
    reason = failure_reason(exc)
    if task['run_id'] and reason == OPENAI_QUOTA_ERROR:
        paused = conn.execute("""UPDATE runs SET state='paused',error=%s
            WHERE id=%s AND state IN ('screening','paused')
              AND EXISTS (SELECT FROM assessments WHERE version=%s AND state='running')""",
                              (OPENAI_QUOTA_ERROR, task['run_id'], task['version'])).rowcount
        if paused:
            conn.execute("""UPDATE assessments SET state='queued',attempts=attempts-1,error=NULL
                            WHERE version=%s""", (task['version'],))
            return
    budget_deferred = isinstance(exc, PaidUsageLimit) and exc.work_deferred
    if budget_deferred or isinstance(exc, WorkspaceBlocked):
        retry_at = exc.retry_at if budget_deferred else None
        conn.execute("""UPDATE assessments SET state='queued',attempts=attempts-1,error=%s,retry_at=%s,budget_deferred=%s
                        WHERE version=%s AND state='running'""",
                     (exc.reason if budget_deferred else str(exc), retry_at, budget_deferred, task["version"]))
        if budget_deferred and exc.reason == RUN_RECHECKS:
            # Obsolete assessments can be discarded immediately without spending a call.
            conn.execute(f"""UPDATE assessments a SET error=%s,retry_at=%s,budget_deferred=true
                            FROM jobs j
                            WHERE a.job_id=j.id AND a.run_id=%s AND a.state='queued'
                              AND {RECHECK} AND {ACTIONABLE_ASSESSMENT}
                              AND (a.retry_at IS NULL OR a.retry_at<=now()
                                   OR (NOT a.budget_deferred AND a.retry_at<%s))""",
                         (RUN_RECHECKS, retry_at, task["run_id"], retry_at))
        return
    pending_reservation = isinstance(exc, PaidUsageLimit) and exc.reason == LIFETIME_RESERVATION_PENDING
    retry = task["attempt"] < MAX_ATTEMPTS and (pending_reservation or not isinstance(exc, PaidUsageLimit))
    delay = _assessment_retry_delay(exc, task["attempt"]) if retry else None
    changed = conn.execute(
        """UPDATE assessments SET state=%s,error=%s,retry_at=now()+%s*interval '1 second'
           WHERE version=%s AND state='running'""",
        ("queued" if retry else "error", f"{type(exc).__name__}: {str(exc)[:ERROR_DETAIL_LIMIT]}", delay, task["version"]),
    )
    if task["run_id"]:
        if changed.rowcount and not retry and (pending_reservation or reason == LIFETIME_BUDGET_ERROR):
            _record_screening_issue(conn, task["run_id"], LIFETIME_BUDGET_ERROR)
        settle_run(conn, task["run_id"])
    if not retry and changed.rowcount:
        mark_inbox_changed(conn)


def _assessment_retry_delay(exc, attempt):
    delay = 15.0 if attempt == 1 else 60.0
    if isinstance(exc, APIStatusError) and (exc.status_code in (408, 429) or 500 <= exc.status_code < 600):
        headers = exc.response.headers
        # Retry timestamps are written by PostgreSQL and read back as Python datetimes.
        max_delay = (datetime.max.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).total_seconds()
        try:
            retry_after = float(headers.get("Retry-After-Ms", "")) / 1000
        except ValueError:
            pass
        else:
            if 0 <= retry_after < max_delay:
                return retry_after
        retry_after = float(retry_after_seconds(headers.get("Retry-After", ""), default=delay))
        if 0 <= retry_after < max_delay:
            return retry_after
    return delay
