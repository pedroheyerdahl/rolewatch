"""Persist search-run and screening transitions for the request and worker paths."""
from concurrent.futures import CancelledError
from contextlib import nullcontext
from datetime import datetime, timedelta, UTC

from langchain_core.exceptions import ModelRefusalError
from openai import APIStatusError
from psycopg.types.json import Jsonb

from . import store
from .config import (DAILY_RUN_RECHECK_CALLS, DAILY_SCREENING_CALLS, admin_screening_call_limit, admin_subject,
                     model_configured)
from .paid_usage import ACCOUNT_SCREENING, LIFETIME_RESERVATION_PENDING, RUN_RECHECKS, SCREENING_LIMIT_MESSAGE, PaidUsageLimit
from .queues import (CANONICAL_JOB, CURRENT_PROFILE_QUESTION, INBOX_CANDIDATE, JOBS, NOT_BLOCKED, OPEN, QUESTION_FACT_ID,
                     SCREENING_INPUT, TO_REVIEW)
from .resume import NO_EXPERIENCE_PREFIX
from .source_http import retry_after_seconds
from .criteria import search_setup_error
from .store import (SCREENING_DAY, WorkspaceBlocked, check_run_cancelled, check_worker_stopping, current_workspace_id,
                    db, enqueue_run, matches_paused, profile_data, save_profile, saved_criteria, screening_profile,
                    version_posting, workspace_blocked)
from .telemetry import ERROR_DETAIL_LIMIT, LIFETIME_BUDGET_ERROR, OPENAI_QUOTA_ERROR, event, failure_reason

MAX_ATTEMPTS = 3
# The outcomes that put a job in the inbox.
INBOX_OUTCOMES = ("strong", "plausible", "needs_review")
LEASE_DURATION = timedelta(seconds=30)
# Assessments wait on the model, so several run at once.
CONCURRENT_ASSESSMENTS = 12
RECHECK = """EXISTS (SELECT FROM assessments prior
    WHERE prior.workspace_id=a.workspace_id AND prior.job_id=a.job_id AND prior.version<>a.version
      AND prior.result IS NOT NULL)"""
ACTIONABLE_ASSESSMENT = f"{CANONICAL_JOB} AND j.current_version=a.version AND {OPEN}"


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
                    state='cancelled',worker_id=NULL,claim_id=NULL,lease_expires_at=NULL,finished_at=now(),error=NULL WHERE id=%s""", (run_id,))
    conn.execute("UPDATE run_steps SET state='cancelled' WHERE run_id=%s AND state='running'", (run_id,))
    cancelled = conn.execute("""UPDATE assessments SET state='cancelled',worker_id=NULL,claim_id=NULL,lease_expires_at=NULL,retry_at=NULL,budget_deferred=false,error=NULL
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
    prefix = "Experience with " if decision == "yes" else NO_EXPERIENCE_PREFIX
    profile["facts"].append({"id": fact_id, "text": f"{prefix}{question['experience']}."})
    save_profile(conn, profile)
    _rescreen_question_jobs(conn, profile, fact_id)
    mark_inbox_changed(conn)
    return True


def claim_run(conn, worker_id):
    # The workspace lock serializes claims for different runs in the same workspace.
    candidate = conn.execute("""
        SELECT r.workspace_id,r.id,r.collection_started_at IS NULL AS first_claim FROM runs r
        JOIN rolewatch_control.workspaces w ON w.id=r.workspace_id
        WHERE r.state='queued' AND w.blocked_at IS NULL
          AND NOT EXISTS (SELECT FROM runs active WHERE active.workspace_id=r.workspace_id AND active.state='running')
        ORDER BY CASE WHEN r.collection_started_at IS NULL THEN r.scheduled_for END NULLS LAST,
                 r.kind='rescreen',r.created_at,r.workspace_id,r.id
        LIMIT 1 FOR NO KEY UPDATE OF w SKIP LOCKED FOR UPDATE OF r SKIP LOCKED
    """).fetchone()
    if candidate is None:
        return None
    # Take a fresh snapshot after locking the workspace, in case another claim just committed.
    return conn.execute("""
        UPDATE runs r SET state='running',collection_started_at=COALESCE(r.collection_started_at,now()),
            worker_id=%s,claim_id=gen_random_uuid(),lease_expires_at=clock_timestamp()+%s
        WHERE (r.workspace_id,r.id)=(%s,%s)
          AND NOT EXISTS (SELECT FROM runs active WHERE active.workspace_id=r.workspace_id AND active.state='running')
        RETURNING r.*,%s::boolean AS first_claim
    """, (worker_id, LEASE_DURATION, candidate["workspace_id"], candidate["id"], candidate["first_claim"])).fetchone()


def claim_assessments(conn, worker_id, slots=CONCURRENT_ASSESSMENTS):
    """Take one assessment per workspace before taking a second from any."""
    tasks = conn.execute(f"""
        WITH eligible AS (
            SELECT a.workspace_id,a.version,a.attempts,{RECHECK} AS recheck,r.created_at,r.kind AS run_kind
            FROM assessments a
            JOIN rolewatch_control.workspaces w ON w.id=a.workspace_id
            LEFT JOIN runs r ON (r.workspace_id,r.id)=(a.workspace_id,a.run_id)
            WHERE a.state='queued' AND a.attempts<%(max_attempts)s AND w.blocked_at IS NULL
              AND (a.run_id IS NULL OR r.state NOT IN ('queued','running','paused'))
              AND (a.retry_at IS NULL OR a.retry_at<=now())
        ), ranked AS (
            SELECT *,row_number() OVER priority AS turn,first_value(recheck) OVER priority AS first_recheck
            FROM eligible
            WINDOW priority AS (PARTITION BY workspace_id ORDER BY recheck,created_at,version)
        ), in_flight AS (
            SELECT workspace_id,count(*) AS total FROM assessments WHERE state='running' GROUP BY workspace_id
        ), available AS MATERIALIZED (
            SELECT q.*,q.turn+COALESCE(f.total,0) AS round,w.last_assessment_claim_at
            FROM ranked q JOIN assessments a USING (workspace_id,version)
            JOIN rolewatch_control.workspaces w ON w.id=q.workspace_id
            LEFT JOIN in_flight f ON f.workspace_id=q.workspace_id
            WHERE q.recheck=q.first_recheck AND a.state='queued' AND a.attempts=q.attempts
              AND w.blocked_at IS NULL AND (a.retry_at IS NULL OR a.retry_at<=now())
            ORDER BY round,w.last_assessment_claim_at NULLS FIRST,q.recheck,q.created_at,q.workspace_id,q.version
            LIMIT %(slots)s FOR UPDATE OF a SKIP LOCKED FOR NO KEY UPDATE OF w SKIP LOCKED
        ), batch AS (
            SELECT *,row_number() OVER priority AS position,first_value(attempts) OVER priority AS first_attempts
            FROM available WINDOW priority AS (
                ORDER BY round,last_assessment_claim_at NULLS FIRST,recheck,created_at,workspace_id,version
            )
        ), claimed AS (
            UPDATE assessments a SET state='running',retry_at=NULL,budget_deferred=false,
                attempts=LEAST(b.attempts+1,%(max_attempts)s-1),
                worker_id=%(worker_id)s,claim_id=gen_random_uuid(),lease_expires_at=clock_timestamp()+%(lease)s
            FROM batch b
            WHERE (a.workspace_id,a.version)=(b.workspace_id,b.version)
              AND ((%(idle)s AND b.position=1) OR GREATEST(b.attempts,b.first_attempts)<%(max_attempts)s-1)
            RETURNING a.*,{SCREENING_INPUT} AS screening_input,b.attempts+1 AS attempt,b.recheck,b.run_kind,b.position
        ), served AS (
            UPDATE rolewatch_control.workspaces SET last_assessment_claim_at=statement_timestamp()
            WHERE id IN (SELECT workspace_id FROM claimed)
        )
        SELECT * FROM claimed ORDER BY position
    """, {"worker_id": worker_id, "lease": LEASE_DURATION,
          "max_attempts": MAX_ATTEMPTS, "slots": slots, "idle": slots == CONCURRENT_ASSESSMENTS}).fetchall()
    return [{**task, "input": task.pop("screening_input")} for task in tasks]


def renew_leases(conn, worker_id):
    for table in ("runs", "assessments"):
        conn.execute(f"""
            WITH active AS (
                SELECT workspace_id,claim_id FROM {table}
                WHERE state='running' AND worker_id=%s AND lease_expires_at>clock_timestamp()
                FOR UPDATE SKIP LOCKED
            )
            UPDATE {table} q SET lease_expires_at=clock_timestamp()+%s FROM active
            WHERE (q.workspace_id,q.claim_id)=(active.workspace_id,active.claim_id)
              AND q.lease_expires_at>clock_timestamp()
        """, (worker_id, LEASE_DURATION))


def requeue_expired_runs(conn):
    return conn.execute("""
        WITH expired AS (
            SELECT workspace_id,id FROM runs WHERE state='running' AND lease_expires_at<=statement_timestamp()
            FOR UPDATE SKIP LOCKED
        ), recovered AS (
            UPDATE runs r SET state='queued',worker_id=NULL,claim_id=NULL,lease_expires_at=NULL
            FROM expired q WHERE (r.workspace_id,r.id)=(q.workspace_id,q.id)
            RETURNING r.workspace_id,r.id
        ), failed_steps AS (
            UPDATE run_steps s SET state='error' FROM recovered r
            WHERE (s.workspace_id,s.run_id)=(r.workspace_id,r.id) AND s.state='running'
        )
        SELECT * FROM recovered
    """).fetchall()


def requeue_expired_assessments(conn):
    # Keep the run-before-assessment locking order used by cancellation and completion.
    expired = conn.execute("""
        WITH locked_runs AS MATERIALIZED (
            SELECT id FROM runs WHERE id IN (
                SELECT run_id FROM assessments WHERE state='running' AND lease_expires_at<=statement_timestamp()
            ) ORDER BY id FOR UPDATE SKIP LOCKED
        ), expired AS (
            SELECT version FROM assessments WHERE state='running' AND lease_expires_at<=statement_timestamp()
              AND (run_id IS NULL OR run_id IN (SELECT id FROM locked_runs))
            FOR UPDATE SKIP LOCKED
        )
        UPDATE assessments a
        SET state=CASE WHEN a.attempts>=%s THEN 'error' ELSE 'queued' END,
            error=CASE WHEN a.attempts>=%s THEN 'Worker stopped repeatedly on this assessment' ELSE a.error END,
            worker_id=NULL,claim_id=NULL,lease_expires_at=NULL
        FROM expired q WHERE a.version=q.version RETURNING a.run_id,a.state
    """, (MAX_ATTEMPTS, MAX_ATTEMPTS)).fetchall()
    failed = [row for row in expired if row["state"] == "error"]
    for run_id in {row["run_id"] for row in failed if row["run_id"]}:
        settle_run(conn, run_id)
    if failed:
        mark_inbox_changed(conn)
        event("assessment_failed", level="warn", reason="worker_stopped")
    return len(expired) - len(failed)


SCREENING_CALL_LIMIT = "CASE WHEN w.auth_subject=%(admin_subject)s THEN %(admin_limit)s ELSE %(daily_limit)s END"


def _screening_limits():
    return {"admin_subject": admin_subject(), "daily_limit": DAILY_SCREENING_CALLS,
            "admin_limit": max(DAILY_SCREENING_CALLS, admin_screening_call_limit() or 0)}


def release_screening_deferrals(conn):
    conn.execute(f"""
        WITH ready AS (
            SELECT a.workspace_id,a.version FROM assessments a
            JOIN rolewatch_control.workspaces w ON w.id=a.workspace_id
            WHERE w.blocked_at IS NULL AND a.state='queued' AND a.budget_deferred
              AND a.retry_at>now()
              AND a.error=%(deferred_reason)s
              AND COALESCE((SELECT used FROM screening_usage s WHERE s.workspace_id=w.id AND s.day={SCREENING_DAY}),0)
                  < {SCREENING_CALL_LIMIT}
            FOR UPDATE OF a SKIP LOCKED
        )
        UPDATE assessments a SET retry_at=NULL,budget_deferred=false,error=NULL
        FROM ready r WHERE (a.workspace_id,a.version)=(r.workspace_id,r.version)
    """, _screening_limits() | {"deferred_reason": ACCOUNT_SCREENING})


def screening_call_limit(conn) -> int:
    limits = _screening_limits()
    if not limits["admin_subject"] or limits["admin_limit"] == limits["daily_limit"]:
        return limits["daily_limit"]
    return conn.execute(f"""
        SELECT {SCREENING_CALL_LIMIT} AS call_limit FROM rolewatch_control.workspaces w WHERE w.id=%(workspace)s
    """, limits | {"workspace": current_workspace_id()}).fetchone()["call_limit"]


def reserve_screening_usage(conn):
    return conn.execute(f"""
        INSERT INTO screening_usage(day,used) VALUES ({SCREENING_DAY},1)
        ON CONFLICT (workspace_id,day) DO UPDATE SET used=screening_usage.used+1
        WHERE screening_usage.used < %s RETURNING used
    """, (screening_call_limit(conn),)).fetchone() is not None


def reserve_screening_call(task=None, *, run_id=None, conn=None):
    check_worker_stopping()
    # Reserve both allowances before calling the provider. A failed reservation rolls back both.
    with (db() if conn is None else nullcontext(conn)) as conn:
        if run_id is not None:
            check_run_cancelled(conn, run_id, lock=True)
        recheck_run_id = task["run_id"] if task and task["recheck"] else None
        if task:
            if workspace_blocked(conn, lock=True):
                raise WorkspaceBlocked
            if recheck_run_id:
                _lock_assessment_run(conn, task)
            check_assessment_claim(conn, task)
        if recheck_run_id and not conn.execute(f"""
            UPDATE runs
            SET recheck_calls=CASE WHEN recheck_usage_day={SCREENING_DAY} THEN recheck_calls+1 ELSE 1 END,
                recheck_usage_day={SCREENING_DAY}
            WHERE id=%s AND (recheck_usage_day IS DISTINCT FROM {SCREENING_DAY} OR recheck_calls<%s)
            RETURNING id
        """, (recheck_run_id, DAILY_RUN_RECHECK_CALLS)).fetchone():
            message, reason = "This run reached its daily recheck limit.", RUN_RECHECKS
        elif not reserve_screening_usage(conn):
            message, reason = SCREENING_LIMIT_MESSAGE, ACCOUNT_SCREENING
        else:
            return
        day = conn.execute(f"SELECT {SCREENING_DAY} AS day").fetchone()["day"]
        raise PaidUsageLimit(message, day, reason=reason)


def _assessment_claim_valid(conn, task):
    check_worker_stopping()
    return conn.execute("""
        SELECT 1 FROM (
            SELECT lease_expires_at FROM assessments WHERE version=%s AND state='running' AND claim_id=%s
            FOR UPDATE
        ) claimed WHERE lease_expires_at>clock_timestamp()
    """, (task["version"], task["claim_id"])).fetchone() is not None


def check_assessment_claim(conn, task):
    if not _assessment_claim_valid(conn, task):
        raise CancelledError


def start_final_attempt(conn, task):
    if not _assessment_claim_valid(conn, task):
        return False
    return conn.execute("UPDATE assessments SET attempts=%s WHERE version=%s AND attempts=%s",
                        (task["attempt"], task["version"], task["attempts"])).rowcount == 1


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


def mark_run_failed(conn, run_id):
    check_run_cancelled(conn, run_id, lock=True)
    failed = conn.execute("""UPDATE runs SET state='error',worker_id=NULL,claim_id=NULL,lease_expires_at=NULL,error='Run could not finish',finished_at=now()
        WHERE id=%s AND state<>'cancelled'""", (run_id,)).rowcount
    if failed:
        conn.execute("UPDATE run_steps SET state='error' WHERE run_id=%s AND state='running'", (run_id,))


RESCREEN_JOBS = f"FROM jobs j WHERE {CANONICAL_JOB} AND {OPEN} AND {NOT_BLOCKED}"


def queue_match(conn, *, refreshed_at=None):
    """Queue a search that matches this account against the index, unless one is already waiting to start.

    `refreshed_at` names the index refresh the search covers, so each refresh queues it once. Returns the new run's id,
    or None when no model is configured, the account is blocked or paused, it has no search brief, or a waiting search already covers it."""
    # Take the lock that preference saves and the pause switch hold, so they and a refresh queue one search between them.
    if (not model_configured() or matches_paused(conn, lock=True) or workspace_blocked(conn)
            or search_setup_error(saved_criteria(conn))):
        return None
    if conn.execute("SELECT 1 FROM runs WHERE kind='search' AND state='queued' AND collection_started_at IS NULL"
                    ).fetchone():
        return None
    queued = conn.execute("""
        INSERT INTO runs (id,kind,scheduled_for) VALUES (gen_random_uuid(),'search',%s)
        ON CONFLICT (workspace_id,scheduled_for) WHERE scheduled_for IS NOT NULL DO NOTHING RETURNING id
    """, (refreshed_at,)).fetchone()
    return queued and queued["id"]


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


def rescreen_postings(conn, profile, postings, *, reuse=True):
    """Queue a rescreen run that assesses these postings now, and return how many assessments it queued. Without
    reuse, a result saved under an earlier policy is screened again instead of carried over."""
    run_id = enqueue_run(conn, "rescreen")
    conn.execute("UPDATE runs SET collection_started_at=now() WHERE id=%s", (run_id,))
    queued = sum(version_posting(conn, posting, profile, run_id, reuse=reuse) for posting in postings)
    finish_rescreen(conn, run_id, len(postings))
    return queued


def requeue_claimed_run(conn, run):
    conn.execute("""UPDATE runs SET state='queued',worker_id=NULL,claim_id=NULL,lease_expires_at=NULL
        WHERE id=%s AND state='running' AND claim_id=%s AND lease_expires_at>clock_timestamp()
    """, (run["id"], run["claim_id"]))


def resume_waiting_screening(conn):
    """Resume screening that waits for someone to act: runs paused for provider billing, and the latest preference
    update if it failed. A refresh calls this, since the inbox has no controls for either. A run the person paused
    stays paused."""
    for run in conn.execute("SELECT id FROM runs WHERE state='paused' AND error IS NOT NULL ORDER BY created_at"
                            ).fetchall():
        set_screening_paused(conn, run["id"], False)
    latest = conn.execute("SELECT id,state FROM runs WHERE kind='rescreen' ORDER BY created_at DESC LIMIT 1").fetchone()
    if latest and latest["state"] == "error":
        retry_rescreen(conn, latest["id"])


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
        rescreen_postings(conn, profile, [job["posting"] for job in jobs])


def _rescreen_answered_question(conn, profile, question):
    if question and any(fact["id"] == question["fact_id"] for fact in profile["facts"]):
        _rescreen_question_jobs(conn, profile, question["fact_id"])


def settle_run(conn, run_id, *, collected=False, notify=True):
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
    steps = conn.execute("""SELECT count(*) AS total,
        count(*) FILTER (WHERE state IN ('error','partial')) AS failures
        FROM run_steps WHERE run_id=%s""", (run_id,)).fetchone()
    # A collecting run that recorded no step checked nothing.
    failures = bool(steps["failures"]) or (row["kind"] != "rescreen" and not steps["total"])
    failures |= bool(conn.execute(
        "SELECT 1 FROM assessments WHERE run_id=%s AND state='error' LIMIT 1", (run_id,),
    ).fetchone())
    state = "screening" if pending else ("partial" if failures else "complete")
    conn.execute(
        """UPDATE runs SET state=%s,worker_id=NULL,claim_id=NULL,lease_expires_at=NULL,
            finished_at=CASE WHEN %s THEN NULL WHEN state='partial' THEN COALESCE(finished_at,now()) ELSE now() END,
            error=%s WHERE id=%s""",
        (state, bool(pending), "Some sources or assessments failed." if failures else None, run_id),
    )
    if notify and row["kind"] == "search" and state != "screening":
        # The worker emails users whose first finished search leaves matches in their inbox.
        conn.execute(f"""UPDATE rolewatch_control.workspaces SET first_matches_email_due_at=now()
            WHERE id=current_setting('rolewatch.workspace_id')::uuid
              AND first_matches_email_due_at IS NULL AND first_matches_emailed_at IS NULL
              AND EXISTS (SELECT {JOBS} WHERE {CANONICAL_JOB} AND {TO_REVIEW})""")
    return state


def _lock_assessment_run(conn, task):
    # Cancellation and assessment completion both take the run lock before writing assessments.
    if task["run_id"]:
        conn.execute("SELECT id FROM runs WHERE id=%s FOR UPDATE", (task["run_id"],))


def _record_screening_issue(conn, run_id, category):
    step_id = f"screening:{category}"
    if conn.execute("""SELECT 1 FROM runs r WHERE r.id=%s
        AND NOT EXISTS (SELECT FROM run_steps WHERE run_id=r.id AND step_id=%s)""",
        (run_id, step_id)).fetchone():
        save_run_step(conn, run_id, step_id, "Screening follow-up", state="partial",
                      stage="screening", category=category)


def _defer_assessment(conn, task, reason, *, retry_at=None, data=None):
    changed = conn.execute("""UPDATE assessments SET state='queued',worker_id=NULL,claim_id=NULL,lease_expires_at=NULL,
                              attempts=attempts-1,error=%s,retry_at=%s,budget_deferred=%s,result=COALESCE(%s,result)
                              WHERE version=%s AND state='running'""",
                           (reason, retry_at, retry_at is not None, Jsonb(data) if data is not None else None,
                            task["version"])).rowcount
    if changed and reason == RUN_RECHECKS:
        # Obsolete assessments can be discarded immediately without spending a call.
        conn.execute(f"""UPDATE assessments a SET error=%s,retry_at=%s,budget_deferred=true
                        FROM jobs j
                        WHERE a.job_id=j.id AND a.run_id=%s AND a.state='queued'
                          AND {RECHECK} AND {ACTIONABLE_ASSESSMENT}
                          AND (a.retry_at IS NULL OR a.retry_at<=now()
                               OR (NOT a.budget_deferred AND a.retry_at<%s))""",
                     (reason, retry_at, task["run_id"], retry_at))
    return changed


def _mark_surfaced(conn, version, outcome):
    """Remember when a job first reaches the inbox."""
    if outcome in INBOX_OUTCOMES:
        conn.execute("""UPDATE jobs SET surfaced_at=now() WHERE surfaced_at IS NULL
                        AND id=(SELECT job_id FROM assessments WHERE version=%s)""", (version,))


def record_assessment_result(conn, task, data, *, issues=()):
    blocked = workspace_blocked(conn, lock=True)
    _lock_assessment_run(conn, task)
    question = data.get("profile_question") if data["outcome"] == "needs_review" else None
    # Take the same lock as the answer request so either side can queue the recheck.
    profile = profile_data(conn, lock=True) if question else None
    if not _assessment_claim_valid(conn, task):
        return
    if blocked:
        raise WorkspaceBlocked
    changed = conn.execute("""UPDATE assessments SET state='complete',worker_id=NULL,claim_id=NULL,lease_expires_at=NULL,
                              result=%s,error=NULL,retry_at=NULL,budget_deferred=false
                              WHERE version=%s AND state='running'""", (Jsonb(data), task["version"])).rowcount
    if changed:
        _rescreen_answered_question(conn, profile, question)
        _mark_surfaced(conn, task["version"], data["outcome"])
    if changed and task["run_id"]:
        for category in sorted(set(issues)):
            _record_screening_issue(conn, task["run_id"], category)
        settle_run(conn, task["run_id"])
    if changed:
        mark_inbox_changed(conn)


def prepare_assessment(conn, task):
    blocked = workspace_blocked(conn, lock=True)
    _lock_assessment_run(conn, task)
    # Collection can make this version current again. Lock the job before re-reading
    # its current version and presence so the two transitions agree on who queues it.
    conn.execute("SELECT id FROM jobs WHERE id=%s FOR UPDATE", (task["job_id"],))
    check_assessment_claim(conn, task)
    if blocked:
        raise WorkspaceBlocked
    if conn.execute(f"""SELECT 1 FROM jobs j JOIN assessments a ON a.job_id=j.id
                        WHERE a.version=%s AND {ACTIONABLE_ASSESSMENT}""", (task["version"],)).fetchone():
        snapshot = task["input"]
        same_policy = snapshot.get("policy") == store.POLICY
        job = None if same_policy else conn.execute("SELECT posting FROM jobs WHERE id=%s", (task["job_id"],)).fetchone()["posting"]
        posting = store.with_board_facts(snapshot["posting"], job, reread=not same_policy, conn=conn)
        profile = snapshot["profile"]
        version = (task["version"] if same_policy and posting is snapshot["posting"] else
                   store.assessment_version(posting, profile, store.POLICY))
        if same_policy and version == task["version"]:
            snapshot["posting"] = posting
            return True
        if version == task["version"]:
            raise ValueError("Assessment policy does not match its version")
        # Keep the frozen input but restart screening under the executing policy.
        envelope = {"posting": posting, "profile": profile, "policy": store.POLICY}
        if fingerprint := snapshot.get("review_fingerprint"):
            envelope["review_fingerprint"] = fingerprint
        store.queue_assessment(conn, version, task["job_id"], task["run_id"], envelope)
        conn.execute("UPDATE jobs SET current_version=%s WHERE id=%s", (version, task["job_id"]))
        mark_inbox_changed(conn)
    conn.execute("""UPDATE assessments SET state='superseded',worker_id=NULL,claim_id=NULL,
                    lease_expires_at=NULL,error=NULL WHERE version=%s""", (task["version"],))
    if task["run_id"]:
        settle_run(conn, task["run_id"])
    return False


def _pause_for_billing(conn, run_id, reason):
    return conn.execute("""UPDATE runs SET state='paused',error=%s
        WHERE id=%s AND state IN ('screening','paused')
          AND EXISTS (SELECT FROM assessments WHERE run_id=%s AND state IN ('queued','running'))
        """, (reason, run_id, run_id)).rowcount


def record_assessment_failure(conn, task, exc, *, issues=(), draft_result=None):  # noqa: C901
    blocked = workspace_blocked(conn, lock=True)
    _lock_assessment_run(conn, task)
    if blocked:
        exc = WorkspaceBlocked()
    reason = failure_reason(exc)
    refusal = isinstance(exc, ModelRefusalError)
    categories = set(issues)
    if refusal:
        categories.add("model_refusal")
    budget_deferred = isinstance(exc, PaidUsageLimit) and exc.work_deferred
    deferred = budget_deferred or isinstance(exc, WorkspaceBlocked)
    pending_reservation = isinstance(exc, PaidUsageLimit) and exc.reason == LIFETIME_RESERVATION_PENDING
    retry = task["attempt"] < MAX_ATTEMPTS and (pending_reservation or not isinstance(exc, PaidUsageLimit))
    previous = None
    # After the last attempt, an opening that passed every check is shown with what the fit step finished.
    if not deferred and not retry and (draft_result or refusal or reason == LIFETIME_BUDGET_ERROR):
        previous = draft_result or task.get("result") or {}
    question = previous.get("profile_question") if previous else None
    # Match the successful completion lock order before publishing the question.
    profile = profile_data(conn, lock=True) if question else None
    if not _assessment_claim_valid(conn, task):
        return
    if task["run_id"]:
        for category in sorted(categories):
            _record_screening_issue(conn, task["run_id"], category)
    if (task["run_id"] and reason == OPENAI_QUOTA_ERROR
            and _pause_for_billing(conn, task["run_id"], reason)):
        _defer_assessment(conn, task, None)
        return
    if deferred:
        _defer_assessment(conn, task, exc.reason if budget_deferred else str(exc),
                          retry_at=exc.retry_at if budget_deferred else None)
        return
    delay = _assessment_retry_delay(exc, task["attempt"]) if retry else None
    detail = "The model could not assess this opening." if refusal else str(exc)[:ERROR_DETAIL_LIMIT]
    fallback = None
    if previous is not None:
        if reason == LIFETIME_BUDGET_ERROR:
            categories.add(LIFETIME_BUDGET_ERROR)
        notice = {LIFETIME_BUDGET_ERROR: "Full screening could not finish within the lifetime provider allowance."}.get(reason)
        if notice is None:
            notice = detail if refusal else "A mandatory screening check could not finish."
        fallback = {**previous, "outcome": "needs_review", "requirements_fit": "unknown", "reason": notice,
                    "screening_stage": "fit",
                    "uncertainties": list(dict.fromkeys([*previous.get("uncertainties", ()), notice])),
                    "screening_issues": sorted(categories | set(previous.get("screening_issues", ())))}
        fallback.setdefault("evidence", [])
    changed = conn.execute(
        """UPDATE assessments SET state=%s,worker_id=NULL,claim_id=NULL,lease_expires_at=NULL,error=%s,
                                  retry_at=now()+%s*interval '1 second',result=COALESCE(%s,result)
           WHERE version=%s AND state='running'""",
        ("complete" if fallback else "queued" if retry else "error",
         None if fallback else f"{type(exc).__name__}: {detail}", delay,
         Jsonb(fallback) if fallback else None, task["version"]),
    )
    if changed.rowcount:
        _rescreen_answered_question(conn, profile, question)
        if fallback:
            _mark_surfaced(conn, task["version"], fallback["outcome"])
        if not retry and not fallback:
            event("assessment_failed", level="warn", reason=reason)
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
        max_delay = (datetime.max.replace(tzinfo=UTC) - datetime.now(UTC)).total_seconds()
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
