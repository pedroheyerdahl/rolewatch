"""Persist search-run and screening transitions for the request and worker paths."""
from datetime import datetime, timezone
from enum import Enum, auto

from openai import APIStatusError
from psycopg.types.json import Jsonb

from .config import DAILY_SCREENING_CALLS
from .graph import ScreeningBudgetExhausted
from .paid_usage import PaidUsageLimit
from .queues import CANONICAL_JOB
from .source_http import retry_after_seconds
from .store import (SCREENING_BUDGET_DEFERRED, SCREENING_CALLS_USED, SCREENING_PAUSE_READY_LOCK,
                    TRACKED_BOARD_RECHECK, WorkspaceBlocked, check_run_cancelled, record_status)
from .telemetry import ERROR_DETAIL_LIMIT, event

MAX_ATTEMPTS = 3
# The previous API could queue a saved answer without resetting its screening attempts.
UNSTARTED_REVIEW = "a.review IS NOT NULL AND a.error IS NULL AND a.retry_at IS NULL"
# Assessments wait on the model, so a few run at once.
CONCURRENT_ASSESSMENTS = 4


class RunControlError(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def _lock_search_run_state(conn, run_id):
    row = conn.execute("SELECT state FROM runs WHERE id=%s AND kind IN ('search','live') FOR UPDATE",
                       (run_id,)).fetchone()
    if not row:
        raise RunControlError("not_found", "Run not found")
    return row["state"]


def set_screening_paused(conn, run_id, paused, *, check_worker_ready=False):
    if _lock_search_run_state(conn, run_id) not in ("screening", "paused"):
        raise RunControlError("conflict", "This run has no screening to pause or resume.")
    if paused and check_worker_ready:
        # Only the compatible worker holds the exclusive lock. Shared probes can run concurrently.
        unavailable = conn.execute("SELECT pg_try_advisory_xact_lock_shared(%s) AS unavailable",
                                   (SCREENING_PAUSE_READY_LOCK,)).fetchone()["unavailable"]
        if unavailable:
            raise RunControlError("worker_unavailable",
                                  "The screening worker is starting or updating. Try pausing again shortly.")
    conn.execute("UPDATE runs SET state=%s WHERE id=%s", ("paused" if paused else "screening", run_id))
    if not paused:
        settle_run(conn, run_id)


def cancel_run(conn, run_id):
    state = _lock_search_run_state(conn, run_id)
    if state == "cancelled":
        return
    if state not in ("queued", "running", "screening", "paused"):
        raise RunControlError("conflict", "This run has already finished.")
    conn.execute("""UPDATE runs SET cancelled_after_collection=(state IN ('screening','paused')),
                    state='cancelled',finished_at=now(),error=NULL WHERE id=%s""", (run_id,))
    conn.execute("""UPDATE assessments SET state='cancelled',retry_at=NULL,error=NULL
                    WHERE run_id=%s AND state IN ('queued','running') AND review IS NULL""", (run_id,))


def queue_review(conn, job_id, version, review):
    return conn.execute(
        f"""WITH current_job AS (
                SELECT j.current_version FROM jobs j
                WHERE j.id=%(id)s AND j.current_version=%(version)s
                  AND j.status='Not applied yet' AND {CANONICAL_JOB}
                FOR UPDATE
            )
            UPDATE assessments a SET review=%(review)s, state='queued', attempts=0
            FROM current_job j WHERE a.version=j.current_version AND a.state='review' RETURNING a.version""",
        {"review": Jsonb(review), "id": job_id, "version": version},
    ).fetchone() is not None


def claim_run(conn):
    return conn.execute("""
        UPDATE runs SET state='running', collection_started_at=COALESCE(collection_started_at,now()) WHERE id=(
            SELECT id FROM runs WHERE state='queued' ORDER BY created_at,id LIMIT 1
        ) AND state='queued' RETURNING *
    """).fetchone()


class TurnMode(Enum):
    LOCAL = auto()
    SHARED = auto()
    FINAL = auto()


class FinalAttemptPending(Exception):
    """The pilot dispatcher must give this workspace an exclusive turn."""


def claim_assessments(conn, *, mode=TurnMode.LOCAL):
    """Give saved reviews and new postings priority, and claim final attempts alone."""
    tasks = conn.execute(f"""
        WITH candidates AS (
            SELECT a.version, a.job_id, a.attempts, a.review IS NULL AS automatic,
                   CASE WHEN a.attempts >= %(max_attempts)s THEN 1 ELSE a.attempts+1 END AS next_attempt,
                   COALESCE(p.disposition<>'new', EXISTS (
                       SELECT FROM assessments prior WHERE prior.job_id=a.job_id AND prior.version<>a.version
                   )) AS recheck, r.created_at
            FROM assessments a
            LEFT JOIN run_postings p ON p.run_id=a.run_id AND p.job_id=a.job_id
            LEFT JOIN runs r ON r.id=a.run_id
            WHERE a.state='queued'
              AND (a.attempts < %(max_attempts)s OR ({UNSTARTED_REVIEW}))
              AND (NOT %(final_only)s OR a.attempts=%(max_attempts)s-1)
              AND (r.state IS DISTINCT FROM 'paused' OR a.review IS NOT NULL)
              AND CASE WHEN a.error=%(budget_deferred)s THEN {SCREENING_CALLS_USED} < %(daily_calls)s
                       ELSE a.retry_at IS NULL OR a.retry_at <= now() END
            ORDER BY automatic,recheck,r.created_at,a.version
            LIMIT %(batch_size)s
        ), ranked AS (
            SELECT *, row_number() OVER priority AS position, first_value(next_attempt) OVER priority AS first_attempt
            FROM candidates
            WINDOW priority AS (ORDER BY automatic,recheck,created_at,version)
        ), batch AS (
            SELECT *, NOT %(allow_final)s AND first_attempt=%(max_attempts)s AS needs_exclusive
            FROM ranked
            WHERE position=1 OR GREATEST(next_attempt,first_attempt) < %(max_attempts)s
        ), claimed AS (
            UPDATE assessments task SET state='running',attempts=c.next_attempt,retry_at=NULL
            FROM batch c JOIN jobs j ON j.id=c.job_id
            WHERE task.version=c.version AND task.state='queued' AND task.attempts=c.attempts
              AND NOT c.needs_exclusive
            RETURNING task.*,
                {CANONICAL_JOB} AND j.current_version=task.version AND j.status='Not applied yet'
                AND EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board) AS actionable
        )
        SELECT claimed.* FROM batch c LEFT JOIN claimed USING (version)
        WHERE c.needs_exclusive OR claimed.version IS NOT NULL
        ORDER BY c.position
    """, {"max_attempts": MAX_ATTEMPTS, "budget_deferred": SCREENING_BUDGET_DEFERRED,
          "daily_calls": DAILY_SCREENING_CALLS, "batch_size": CONCURRENT_ASSESSMENTS,
          "allow_final": mode is not TurnMode.SHARED, "final_only": mode is TurnMode.FINAL}).fetchall()
    # A shared turn sees a final candidate without updating its row.
    if tasks and tasks[0]["version"] is None:
        raise FinalAttemptPending
    return tasks


def claim_work(conn, *, mode=TurnMode.LOCAL):
    run = None if mode is TurnMode.FINAL else claim_run(conn)
    return run, [] if run else claim_assessments(conn, mode=mode)


def recover_work(conn):
    runs = conn.execute("UPDATE runs SET state='queued' WHERE state='running'").rowcount
    exhausted = f"""a.attempts >= %s AND (
        a.state='running' OR (a.state='queued' AND NOT ({UNSTARTED_REVIEW}))
    )"""
    # Lock collected runs before changing their assessments, as cancellation and completion do.
    affected_runs = conn.execute(f"""SELECT id FROM runs WHERE state IN ('screening','paused') AND id IN (
        SELECT run_id FROM assessments a WHERE {exhausted}
    ) ORDER BY id FOR UPDATE""", (MAX_ATTEMPTS,)).fetchall()
    conn.execute(f"""UPDATE assessments a SET state='error',retry_at=NULL,error='Worker stopped repeatedly on this assessment'
                     WHERE {exhausted}""", (MAX_ATTEMPTS,))
    assessments = conn.execute("UPDATE assessments SET state='queued' WHERE state='running'").rowcount
    for run in affected_runs:
        settle_run(conn, run["id"])
    event("worker_recovered", recovered_runs=runs, recovered_assessments=assessments)


def record_run_progress(conn, run_id, *, receipts=None, seen=0, new_versions=0):
    """Save the latest source receipts and increment the run counters."""
    conn.execute("""UPDATE runs SET sources=COALESCE(%s,sources), seen=seen+%s, new_versions=new_versions+%s
                    WHERE id=%s""", (Jsonb(receipts) if receipts is not None else None, seen, new_versions, run_id))


def reserve_greenhouse_pay_read(conn, run_id, limit):
    check_run_cancelled(conn, run_id, lock=True)
    # Count reads attempted before a restart even if the board receipt was not saved.
    return conn.execute("""UPDATE runs SET greenhouse_pay_reads=greenhouse_pay_reads+1
        WHERE id=%s AND greenhouse_pay_reads < %s RETURNING id""", (run_id, limit)).fetchone() is not None


def refresh_discovery_seen(conn, run_id):
    conn.execute(
        """UPDATE runs SET
           seen=(SELECT COALESCE(sum((x->>'seen')::int),0) FROM jsonb_array_elements(sources) x
                 WHERE x->>'id' NOT LIKE 'agent:%%' AND x->>'id' NOT LIKE 'exa:%%' AND x->>'id' NOT LIKE 'preferred:%%'
                   AND x->>'id' NOT IN ('hn:jobs','jobgether:jobs'))+
                (SELECT count(*) FROM discovery_leads WHERE run_id=%s)
           WHERE id=%s""", (run_id, run_id),
    )


def mark_run_failed(conn, run_id):
    conn.execute("UPDATE runs SET state='error', error='Run could not finish', finished_at=now() "
                 "WHERE id=%s AND state<>'cancelled'", (run_id,))


def finish_profile_rescreen(conn, run_id, source, seen, new_versions):
    conn.execute("""UPDATE runs SET state='screening',collection_started_at=now(),sources=%s,
                    seen=%s,new_versions=%s WHERE id=%s""",
                 (Jsonb([{"id": source, "state": "ok"}]), seen, new_versions, run_id))
    settle_run(conn, run_id, collected=True)


def settle_run(conn, run_id, *, collected=False):
    """Close a collected run once its assessments finish: screening, then complete or partial."""
    row = conn.execute("SELECT sources,state FROM runs WHERE id=%s FOR UPDATE", (run_id,)).fetchone()
    # A run interrupted during collection is queued again. Its assessments must not close it.
    if not row or row["state"] == "cancelled" or not (collected or row["state"] in ("screening", "paused")):
        return
    pending = conn.execute(
        "SELECT 1 FROM assessments WHERE run_id=%s AND state IN ('queued','running') LIMIT 1", (run_id,),
    ).fetchone()
    if pending and row["state"] == "paused":
        return
    failures = any(x.get("state") in ("error", "partial") for x in row["sources"])
    if not row["sources"]:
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
        "UPDATE runs SET state=%s,finished_at=CASE WHEN %s THEN NULL ELSE now() END,error=%s WHERE id=%s",
        (state, bool(pending), "Some sources or assessments failed." if failures else None, run_id),
    )


def _lock_assessment_run(conn, task):
    # Cancellation and assessment completion both take the run lock before writing assessments.
    if task["run_id"]:
        conn.execute("SELECT id FROM runs WHERE id=%s FOR UPDATE", (task["run_id"],))


def record_assessment_result(conn, task, data, *, paused):
    _lock_assessment_run(conn, task)
    # A paused assessment can predate the saved location while the user finishes reviewing it.
    changed = conn.execute("""UPDATE assessments SET state=%s, error=NULL,
                     result=(CASE WHEN result ? 'work_location' THEN jsonb_build_object('work_location', result->'work_location')
                                  ELSE '{}'::jsonb END) || %s WHERE version=%s AND state='running'""",
                           ("review" if paused else "complete", Jsonb(data), task["version"])).rowcount
    if not changed:
        return
    if not paused and task["review"] and task["review"]["decision"] == "decline":
        current = conn.execute(
            "SELECT current_version,status FROM jobs WHERE id=%s FOR UPDATE", (task["job_id"],),
        ).fetchone()
        if current["current_version"] == task["version"] and current["status"] == "Not applied yet":
            record_status(conn, task["job_id"], "Decided not to apply")
    if task["run_id"]:
        settle_run(conn, task["run_id"])


def supersede_assessment(conn, task):
    _lock_assessment_run(conn, task)
    conn.execute("UPDATE assessments SET state='superseded',review=NULL,error=NULL WHERE version=%s AND state='running'",
                 (task["version"],))
    if task["run_id"]:
        settle_run(conn, task["run_id"])


def record_assessment_failure(conn, task, exc):
    _lock_assessment_run(conn, task)
    if isinstance(exc, (ScreeningBudgetExhausted, PaidUsageLimit, WorkspaceBlocked)):
        error = SCREENING_BUDGET_DEFERRED if isinstance(exc, ScreeningBudgetExhausted) else str(exc)
        retry_at = exc.retry_at if isinstance(exc, PaidUsageLimit) else None
        conn.execute("""UPDATE assessments SET state='queued',attempts=attempts-1,error=%s,retry_at=%s
                        WHERE version=%s AND state='running'""",
                     (error, retry_at, task["version"]))
        return
    retry = task["attempts"] < MAX_ATTEMPTS
    delay = _assessment_retry_delay(exc, task["attempts"]) if retry else None
    conn.execute(
        """UPDATE assessments SET state=%s,error=%s,retry_at=now()+%s*interval '1 second'
           WHERE version=%s AND state='running'""",
        ("queued" if retry else "error", f"{type(exc).__name__}: {str(exc)[:ERROR_DETAIL_LIMIT]}", delay, task["version"]),
    )
    if task["run_id"]:
        settle_run(conn, task["run_id"])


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
