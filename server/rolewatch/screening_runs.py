"""Persist search-run and screening transitions for the request and worker paths."""
from concurrent.futures import CancelledError
from datetime import datetime, timedelta, UTC

from langchain_core.exceptions import ModelRefusalError
from openai import APIStatusError
from psycopg.types.json import Jsonb

from . import ai_route, index_text, index_version, store
from .boards import workday
from .boards.application import form_target
from .config import model_configured
from .paid_usage import MONTHLY_RESERVATION_PENDING, PaidUsageLimit
from .queues import (AUTOMATED, CANONICAL_JOB, CURRENT_PROFILE_QUESTION, INBOX_CANDIDATE,
                     INBOX_OUTCOMES, JOBS, LINKED_WORKDAY_KEY, NOT_BLOCKED, OPEN, POSTING_UNVERIFIED,
                     QUESTION_FACT_ID, SCREENING_INPUT, SCREENING_TEXT, TO_REVIEW)
from .resume import NO_EXPERIENCE_PREFIX
from .source_http import retry_after_seconds
from .criteria import criteria_from, search_setup_error
from .store import (MAX_ASSESSMENT_ATTEMPTS as MAX_ATTEMPTS, WorkspaceBlocked, check_run_cancelled, check_worker_stopping,
                    enqueue_run, profile_data, save_profile, saved_criteria, screening_profile,
                    version_posting, workspace_blocked)
from .telemetry import ERROR_DETAIL_LIMIT, MONTHLY_BUDGET_ERROR, OPENAI_QUOTA_ERROR, event, failure_reason

LEASE_DURATION = timedelta(seconds=30)
# Assessments wait on the model, so several run at once.
CONCURRENT_ASSESSMENTS = 12
# Match and screen on Standard through onboarding. Use the owning run's start so
# another search completing cannot change the tier of a run already in progress.
BACKGROUND = f"""(owner.kind IS DISTINCT FROM 'search' OR owner.scheduled_for IS NOT NULL OR EXISTS (
    SELECT FROM runs r WHERE r.workspace_id=owner.workspace_id AND r.kind='search'
      AND r.finished_at<=COALESCE(owner.collection_started_at,owner.created_at)
      AND {store.USEFUL_FINISHED_SEARCH}
))"""
RECHECK = """EXISTS (SELECT FROM assessments prior
    WHERE prior.workspace_id=a.workspace_id AND prior.job_id=a.job_id AND prior.version<>a.version
      AND prior.result IS NOT NULL)"""
ACTIONABLE_ASSESSMENT = f"{CANONICAL_JOB} AND j.current_version=a.version AND {OPEN}"
REQUESTED_SEARCH = "({run}.kind='search' AND {run}.scheduled_for IS NULL) IS TRUE"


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
    candidate = conn.execute(f"""
        SELECT r.workspace_id,r.id,r.collection_started_at IS NULL AS first_claim FROM runs r
        JOIN rolewatch_control.workspaces w ON w.id=r.workspace_id
        WHERE r.state='queued' AND w.blocked_at IS NULL
          AND NOT EXISTS (SELECT FROM runs active WHERE active.workspace_id=r.workspace_id AND active.state='running')
        ORDER BY {REQUESTED_SEARCH.format(run='r')} DESC,
                 CASE WHEN r.collection_started_at IS NULL THEN r.scheduled_for END NULLS LAST,
                 r.kind='rescreen',r.created_at,r.workspace_id,r.id
        LIMIT 1 FOR NO KEY UPDATE OF w SKIP LOCKED FOR UPDATE OF r SKIP LOCKED
    """).fetchone()
    if candidate is None:
        return None
    # Take a fresh snapshot after locking the workspace, in case another claim just committed.
    return conn.execute(f"""
        UPDATE runs owner SET state='running',collection_started_at=COALESCE(owner.collection_started_at,now()),
            worker_id=%s,claim_id=gen_random_uuid(),lease_expires_at=clock_timestamp()+%s
        WHERE (owner.workspace_id,owner.id)=(%s,%s)
          AND NOT EXISTS (SELECT FROM runs active WHERE active.workspace_id=owner.workspace_id AND active.state='running')
        RETURNING owner.*,%s::boolean AS first_claim,
                  {REQUESTED_SEARCH.format(run='owner')} AS requested,{BACKGROUND} AS background
    """, (worker_id, LEASE_DURATION, candidate["workspace_id"], candidate["id"], candidate["first_claim"])).fetchone()


def claim_assessments(conn, worker_id, slots=CONCURRENT_ASSESSMENTS):
    """Serve requested searches first, sharing slots across workspaces within each priority."""
    # A final attempt can jump the queue only when it can run alone right away.
    priority = "(requested AND (%(idle)s OR attempts<%(max_attempts)s-1))"
    tasks = conn.execute(f"""
        WITH eligible AS (
            SELECT a.workspace_id,a.version,a.run_id,a.attempts,a.priority_requested,{RECHECK} AS recheck,
                   (a.priority_requested OR {REQUESTED_SEARCH.format(run='r')}) AS requested,r.created_at
            FROM assessments a
            JOIN jobs j ON (j.workspace_id,j.id,j.current_version)=(a.workspace_id,a.job_id,a.version)
            JOIN rolewatch_control.workspaces w ON w.id=a.workspace_id
            LEFT JOIN runs r ON (r.workspace_id,r.id)=(a.workspace_id,a.run_id)
            WHERE a.state='queued' AND a.attempts<%(max_attempts)s AND w.blocked_at IS NULL
              AND (a.run_id IS NULL OR r.state NOT IN ('queued','running','paused'))
              AND (a.retry_at IS NULL OR a.retry_at<=now())
        ), ranked AS (
            SELECT *,{priority} AS queue_priority,row_number() OVER priority AS turn,
                   first_value(recheck) OVER priority AS first_recheck
            FROM eligible
            WINDOW priority AS (PARTITION BY workspace_id,{priority} ORDER BY recheck,created_at,version)
        ), in_flight AS (
            SELECT workspace_id,count(*) AS total FROM assessments WHERE state='running' GROUP BY workspace_id
        ), available AS MATERIALIZED (
            SELECT q.*,q.turn+COALESCE(f.total,0) AS round,w.last_assessment_claim_at
            FROM ranked q JOIN assessments a USING (workspace_id,version)
            JOIN rolewatch_control.workspaces w ON w.id=q.workspace_id
            LEFT JOIN in_flight f ON f.workspace_id=q.workspace_id
            WHERE q.recheck=q.first_recheck AND a.state='queued' AND a.attempts=q.attempts
              -- A concurrent request can promote this check after the ranking snapshot.
              AND a.run_id IS NOT DISTINCT FROM q.run_id AND a.priority_requested=q.priority_requested
              AND w.blocked_at IS NULL AND (a.retry_at IS NULL OR a.retry_at<=now())
            ORDER BY q.queue_priority DESC,round,w.last_assessment_claim_at NULLS FIRST,q.recheck,q.created_at,q.workspace_id,q.version
            LIMIT %(slots)s FOR UPDATE OF a SKIP LOCKED FOR NO KEY UPDATE OF w SKIP LOCKED
        ), batch AS (
            SELECT *,row_number() OVER priority AS position,first_value(attempts) OVER priority AS first_attempts
            FROM available WINDOW priority AS (
                ORDER BY queue_priority DESC,round,last_assessment_claim_at NULLS FIRST,recheck,created_at,workspace_id,version
            )
        ), claimed AS (
            UPDATE assessments a SET state='running',retry_at=NULL,budget_deferred=false,
                attempts=LEAST(b.attempts+1,%(max_attempts)s-1),
                worker_id=%(worker_id)s,claim_id=gen_random_uuid(),lease_expires_at=clock_timestamp()+%(lease)s
            FROM batch b LEFT JOIN runs owner ON (owner.workspace_id,owner.id)=(b.workspace_id,b.run_id)
            WHERE (a.workspace_id,a.version)=(b.workspace_id,b.version)
              AND ((%(idle)s AND b.position=1) OR GREATEST(b.attempts,b.first_attempts)<%(max_attempts)s-1)
            RETURNING a.*,{SCREENING_INPUT} AS screening_input,{SCREENING_TEXT} AS description_body,
                      b.attempts+1 AS attempt,b.recheck,b.requested,{BACKGROUND} AS background,b.position
        ), served AS (
            UPDATE rolewatch_control.workspaces SET last_assessment_claim_at=statement_timestamp()
            WHERE id IN (SELECT workspace_id FROM claimed)
        )
        SELECT * FROM claimed ORDER BY position
    """, {"worker_id": worker_id, "lease": LEASE_DURATION,
          "max_attempts": MAX_ATTEMPTS, "slots": slots, "idle": slots == CONCURRENT_ASSESSMENTS}).fetchall()
    return _claimed(conn, tasks)


def _claimed(conn, tasks):
    return [{**task, "input": task.pop("screening_input")}
            for task in store.screening_inputs(conn, tasks, key="screening_input")]


def renew_leases(conn, worker_id):
    for table in ("runs", "assessments"):
        conn.execute(f"""
            WITH active AS (
                SELECT workspace_id,claim_id FROM {table}
                WHERE state='running' AND worker_id=%s AND lease_expires_at>clock_timestamp()
                FOR NO KEY UPDATE SKIP LOCKED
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


def save_run_step(conn, run_id, step_id, name, *, state="ok", stage=None, seen=0, error=None, category=None):
    """Write under the run lock, preserving the original position and historical metadata."""
    conn.execute("""INSERT INTO run_steps (run_id,step_id,name,state,stage,seen,error,category,position)
        SELECT %s,%s,%s,%s,%s,%s,%s,%s,COALESCE(max(position),0)+1 FROM run_steps WHERE run_id=%s
        ON CONFLICT (workspace_id,run_id,step_id) DO UPDATE SET
            (name,state,stage,seen,error,category) =
            (EXCLUDED.name,EXCLUDED.state,EXCLUDED.stage,EXCLUDED.seen,EXCLUDED.error,EXCLUDED.category)""",
        (run_id, step_id, name, state, stage, seen, error, category, run_id))


def record_run_progress(conn, run_id, *, seen=0, new_versions=0, inbox_changed=False):
    conn.execute("UPDATE runs SET seen=seen+%s, new_versions=new_versions+%s WHERE id=%s",
                 (seen, new_versions, run_id))
    if new_versions or inbox_changed:
        mark_inbox_changed(conn)


def mark_run_failed(conn, run_id):
    check_run_cancelled(conn, run_id, lock=True)
    failed = conn.execute("""UPDATE runs SET state='error',worker_id=NULL,claim_id=NULL,lease_expires_at=NULL,error='Run could not finish',finished_at=now()
        WHERE id=%s AND state<>'cancelled'""", (run_id,)).rowcount
    if failed:
        conn.execute("UPDATE run_steps SET state='error' WHERE run_id=%s AND state='running'", (run_id,))


RECHECKABLE = f"{CANONICAL_JOB} AND {OPEN} AND {NOT_BLOCKED}"
# Look up one current assessment by its key. A flat join can scan the workspace once per job.
CURRENT_OPEN_ASSESSMENTS = f"""
    FROM jobs j JOIN LATERAL (
        SELECT * FROM assessments a
        WHERE (a.workspace_id,a.version)=(j.workspace_id,j.current_version) AND a.job_id=j.id
        LIMIT 1
    ) a ON true
    WHERE {RECHECKABLE}
"""
def queue_match(conn, *, refreshed_at=None):
    """Queue a search against the index or promote the scheduled search already waiting for this account.

    `refreshed_at` names the index refresh the search covers, so each refresh queues it once. Returns the new run's id,
    or the promoted run's id. A search can queue only with a model, an unblocked account, and a saved search brief."""
    if not model_configured():
        return None
    # Take the lock that preference saves hold, so a save and a refresh queue one search between them.
    conn.execute("SELECT FROM profile FOR UPDATE")
    if workspace_blocked(conn) or search_setup_error(saved_criteria(conn)):
        return None
    waiting = conn.execute("""SELECT id,scheduled_for FROM runs
        WHERE kind='search' AND state='queued' AND collection_started_at IS NULL
        ORDER BY (scheduled_for IS NULL) DESC,created_at,id LIMIT 1""").fetchone()
    if waiting:
        if refreshed_at is not None or waiting["scheduled_for"] is None:
            return None
        promoted = conn.execute("""UPDATE runs SET scheduled_for=NULL
            WHERE id=%s AND state='queued' AND collection_started_at IS NULL RETURNING id""",
            (waiting["id"],)).fetchone()
        if promoted:
            return promoted["id"]
    queued = conn.execute("""
        INSERT INTO runs (id,kind,scheduled_for) VALUES (gen_random_uuid(),'search',%s)
        ON CONFLICT (workspace_id,scheduled_for) WHERE scheduled_for IS NOT NULL DO NOTHING RETURNING id
    """, (refreshed_at,)).fetchone()
    return queued and queued["id"]


def prioritize_matched_assessments(conn, run_id, job_ids):
    """Give queued matches priority while keeping their original run and retry state."""
    conn.execute("""
        UPDATE assessments a SET priority_requested=true FROM jobs j
        WHERE (j.workspace_id,j.id,j.current_version)=(a.workspace_id,a.job_id,a.version)
          AND j.id=ANY(%s) AND a.state='queued' AND NOT a.priority_requested
          AND a.run_id IS DISTINCT FROM %s
    """, (job_ids, run_id))


def save_criteria(conn, settings):
    """Save preferences and coalesce each kind of work under the same profile lock."""
    old = profile_data(conn, lock=True)
    updated = {**old, "criteria": settings}
    conn.execute("UPDATE profile SET data=jsonb_set(data, '{criteria}', %s)", (Jsonb(settings),))
    if screening_profile(old) != screening_profile(updated) and conn.execute(f"""
        SELECT 1 WHERE NOT EXISTS (SELECT FROM runs WHERE kind='rescreen' AND state='queued')
          AND EXISTS (SELECT FROM jobs j WHERE {RECHECKABLE})
    """).fetchone():
        run_id = enqueue_run(conn, "rescreen")
        event("run_queued", run_id=str(run_id), kind="rescreen", outcome="criteria_changed")
    # An unchanged save matches only an account never matched. Ranking also uses non-screening preferences.
    if criteria_from(old) != settings or not conn.execute(
            "SELECT 1 FROM runs WHERE kind='search' LIMIT 1").fetchone():
        if run_id := queue_match(conn):
            event("run_queued", run_id=str(run_id), kind="search", outcome="criteria_changed")


def search_rechecks(conn, run):
    """Retry cancelled checks."""
    check_run_cancelled(conn, run["id"], lock=True)
    return [job["id"] for job in conn.execute(f"SELECT j.id {CURRENT_OPEN_ASSESSMENTS} AND a.state='cancelled'")]


def prepare_search_rechecks(conn, run, ids):
    # Decisions and settings can change between selection and each batch.
    check_run_cancelled(conn, run["id"], lock=True)
    profile = profile_data(conn, lock=True)
    jobs = conn.execute(f"""SELECT j.posting,{store.JOB_CONTENT} {CURRENT_OPEN_ASSESSMENTS}
                            AND j.id=ANY(%s) AND a.state='cancelled'""", (ids,)).fetchall()
    queued = queue_postings(conn, jobs, profile, run["id"])
    if queued:
        record_run_progress(conn, run["id"], new_versions=queued)


def recheck_workday_pages(conn):
    """Recheck when verification settles or the native posting key points to a newer listing."""
    saved_version = "a.input->'posting'->>%(version)s"
    saved_source = index_version.version_by_digest("v.posting->>'key' AS key", saved_version)
    saved_key = f"(SELECT key FROM ({saved_source}) saved WHERE key LIKE 'workday:%%' LIMIT 1)"
    current_listing = index_version.current_listing(
        "v.version,v.posting,v.description_digest",
        f"""COALESCE(a.input->'posting'->>%(native_key)s,j.posting->>%(native_key)s,
                     {saved_key},{LINKED_WORKDAY_KEY},j.posting->>'key')""", saved_version)
    changed = f"(live.version IS NOT NULL AND live.version IS DISTINCT FROM {saved_version})"
    held = f"""FROM assessments a
        JOIN jobs j ON (j.workspace_id,j.id,j.current_version)=(a.workspace_id,a.job_id,a.version)
        LEFT JOIN LATERAL ({current_listing}) live ON true
        LEFT JOIN rolewatch_index.workday_details d ON d.version={saved_version} AND d.expires_at>now()
        WHERE a.state='complete' AND {POSTING_UNVERIFIED} AND {RECHECKABLE} AND {AUTOMATED}"""
    request = f"(live.version IS NOT NULL AND NOT {changed} AND d.version IS NULL)"
    due = f"({changed} OR d.page IS NOT NULL)"
    keys = {"version": index_version.INDEX_BOARD_VERSION, "native_key": workday.SOURCE_POSTING_KEY}
    ready = conn.execute(f"SELECT live.version,{request} AS request {held} AND ({due} OR {request})", keys).fetchall()
    if requests := [row["version"] for row in ready if row["request"]]:
        with store.db(control=True) as control:
            store.request_workday_pages(control, requests)
    if all(row["request"] for row in ready):
        return 0
    # Lock in matching's order, the profile before its jobs. Locked jobs can't move between this read and their new
    # version, and one another writer holds waits for the next pass.
    profile = profile_data(conn, lock=True)
    jobs = conn.execute(f"""SELECT
        CASE WHEN {changed} THEN live.posting || jsonb_build_object(
            %(version)s::text,live.version,'key',j.posting->>'key','company',j.company,'employer_key',j.employer_key)
            || jsonb_strip_nulls(jsonb_build_object(%(native_key)s::text,
                NULLIF(live.posting->>'key',j.posting->>'key')))
            ELSE j.posting END AS posting,
        CASE WHEN {changed} THEN {index_text.body_of("live.description_digest")}
            ELSE {store.JOB_TEXT} END AS description_body,
        CASE WHEN NOT {changed} THEN {store.JOB_RAW} END AS index_raw
        {held} AND {due} FOR UPDATE OF j SKIP LOCKED""", keys).fetchall()
    if jobs:
        rescreen_postings(conn, profile, jobs)
        # A recheck can switch to a version already decided, which no worker completion announces.
        mark_inbox_changed(conn)
    return len(jobs)


def queue_policy_recheck(conn):
    """Queue a rescreen when an automatic result in effect was decided under an earlier policy, unless one waits. The
    rescreen re-decides each job from its saved answers, so only jobs the new rules need a paid read or reply for
    wait in the queue. A check still queued under an earlier policy moves to the current one when it is claimed."""
    # Take the lock that preference saves hold, so two starting workers queue one rescreen between them.
    conn.execute("SELECT FROM profile FOR UPDATE")
    if conn.execute(f"""SELECT 1 {CURRENT_OPEN_ASSESSMENTS} AND {AUTOMATED} AND a.state IN ('complete','review')
                          AND a.input->>'policy' IS DISTINCT FROM %s
                          AND NOT EXISTS (SELECT FROM runs WHERE kind='rescreen' AND state='queued')
                        LIMIT 1""", (store.POLICY,)).fetchone():
        run_id = enqueue_run(conn, "rescreen")
        event("run_queued", run_id=str(run_id), kind="rescreen", outcome="policy_changed")


def prepare_rescreen_batch(conn, run_id, profile, after, limit):
    check_run_cancelled(conn, run_id, lock=True)
    jobs = conn.execute(f"""SELECT j.id,j.posting,{store.JOB_CONTENT} FROM jobs j WHERE {RECHECKABLE} AND j.id>%s
                            ORDER BY j.id LIMIT %s""", (after, limit)).fetchall()
    queue_postings(conn, jobs, profile, run_id)
    if jobs:
        mark_inbox_changed(conn)
    return (jobs[-1]["id"] if jobs else after), len(jobs)


def claim_replays(conn, run, tried, limit, *, versions=None):
    """Claim queued re-checks of the run, of jobs already decided once, to decide each from saved answers before it
    waits in the queue. `tried` lists the versions a replay already sent back. An operator can instead supply a
    bounded set of versions from a billing-paused run, including first checks."""
    check_run_cancelled(conn, run["id"], lock=True)
    return _claimed(conn, conn.execute(f"""
        WITH due AS (
            SELECT a.workspace_id,a.version FROM assessments a
            JOIN jobs j ON (j.workspace_id,j.id,j.current_version)=(a.workspace_id,a.job_id,a.version)
            WHERE a.run_id=%s AND a.state='queued' AND (a.retry_at IS NULL OR a.retry_at<=now())
              AND NOT a.version=ANY(%s)
              AND ((%s::text[] IS NULL AND {RECHECK}) OR (a.version=ANY(%s) AND EXISTS (
                  SELECT FROM runs r WHERE r.id=a.run_id AND r.state='paused' AND r.error=%s
              )))
            ORDER BY a.version LIMIT %s FOR UPDATE OF a SKIP LOCKED
        )
        UPDATE assessments a SET state='running',worker_id=%s,claim_id=gen_random_uuid(),
            lease_expires_at=clock_timestamp()+%s
        FROM due WHERE (a.workspace_id,a.version)=(due.workspace_id,due.version)
        RETURNING a.*,{SCREENING_INPUT} AS screening_input,{SCREENING_TEXT} AS description_body,a.attempts+1 AS attempt
    """, (run["id"], list(tried), versions, versions, OPENAI_QUOTA_ERROR,
          limit, run["worker_id"], LEASE_DURATION)).fetchall())


def requeue_claimed_assessment(conn, task, *, attempts=None):
    """Release a stopped assessment while it still owns its claim, optionally restoring its retry count."""
    conn.execute("""UPDATE assessments SET state='queued',worker_id=NULL,claim_id=NULL,lease_expires_at=NULL,
                     attempts=LEAST(attempts,COALESCE(%s,attempts))
                    WHERE version=%s AND claim_id=%s AND state='running'""",
                 (attempts, task["version"], task["claim_id"]))


def finish_rescreen(conn, run_id, seen):
    # A restart scans from the beginning and reuses versions already written by this run.
    conn.execute("""UPDATE runs SET seen=%s,
                    new_versions=(SELECT count(*) FROM assessments WHERE run_id=runs.id)
                    WHERE id=%s""", (seen, run_id))
    settle_run(conn, run_id, collected=True)


def queue_postings(conn, jobs, profile, run_id):
    """Version each job's posting, selected with store.JOB_CONTENT, for screening in this run, and return how many
    assessments it queued. A posting whose board facts the index can't give, its version and key both gone, keeps
    its saved result and is counted in an alert, so it blocks no other posting."""
    queued = deferred = 0
    for job in store.job_postings(conn, jobs):
        try:
            with conn.transaction():
                queued += version_posting(conn, job["posting"], profile, run_id)
        except store.BoardFactsUnavailable:
            deferred += 1
    if deferred:
        event("rescreen_deferred", level="warn", reason=f"{deferred} of {len(jobs)} jobs")
    return queued


def rescreen_postings(conn, profile, jobs):
    """Queue a rescreen run that assesses these jobs' postings now, and return how many assessments it queued."""
    run_id = enqueue_run(conn, "rescreen")
    conn.execute("UPDATE runs SET collection_started_at=now() WHERE id=%s", (run_id,))
    queued = queue_postings(conn, jobs, profile, run_id)
    finish_rescreen(conn, run_id, len(jobs))
    return queued


def requeue_claimed_run(conn, run):
    conn.execute("""
        WITH released AS (
            UPDATE runs SET state='queued',worker_id=NULL,claim_id=NULL,lease_expires_at=NULL
            WHERE id=%s AND state='running' AND claim_id=%s RETURNING id
        )
        UPDATE run_steps SET state='error' WHERE run_id IN (SELECT id FROM released) AND state='running'
    """, (run["id"], run["claim_id"]))


def resume_billing_screening(conn):
    """Resume runs paused for billing by an older worker after a successful match pass."""
    for run in conn.execute("UPDATE runs SET state='screening' WHERE state='paused' RETURNING id").fetchall():
        settle_run(conn, run["id"])


def retry_failed_rescreen(conn):
    # A rescreen run always sweeps every job when it runs again, so the latest failed one stands in for the failed
    # update even when a narrower rescreen (an answered question) came after it. One already waiting covers it.
    conn.execute("""UPDATE runs SET state='queued',error=NULL,finished_at=NULL WHERE id=(
                        SELECT id FROM runs WHERE kind='rescreen' AND state='error' ORDER BY created_at DESC LIMIT 1)
                    AND NOT EXISTS (SELECT FROM runs WHERE kind='rescreen' AND state='queued')""")


def _rescreen_question_jobs(conn, profile, fact_id):
    jobs = conn.execute(f"""SELECT j.posting,{store.JOB_CONTENT}
        FROM jobs j JOIN assessments a ON a.version=j.current_version
        WHERE {CANONICAL_JOB} AND {CURRENT_PROFILE_QUESTION} AND {QUESTION_FACT_ID}=%s
        ORDER BY j.id""", (fact_id,)).fetchall()
    if jobs:
        rescreen_postings(conn, profile, jobs)


def settle_run(conn, run_id, *, collected=False, notify=True):
    """Close a collected run once its assessments finish: screening, then complete or partial."""
    row = conn.execute("SELECT kind,state,error FROM runs WHERE id=%s FOR UPDATE", (run_id,)).fetchone()
    # A run interrupted during collection is queued again. Its assessments must not close it.
    if not row or row["state"] == "cancelled" or not (collected or row["state"] in ("screening", "paused")):
        return
    pending = conn.execute(
        "SELECT 1 FROM assessments WHERE run_id=%s AND state IN ('queued','running') LIMIT 1", (run_id,),
    ).fetchone()
    if row["state"] == "paused" and (pending or row["error"] != OPENAI_QUOTA_ERROR):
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


def supersede_obsolete_assessments(conn, limit):
    """Retire queued versions without claiming them or loading their saved inputs."""
    return conn.execute("""
        WITH obsolete AS (
            SELECT a.workspace_id,a.version
            FROM assessments a JOIN jobs j ON (j.workspace_id,j.id)=(a.workspace_id,a.job_id)
            WHERE a.state='queued' AND a.version IS DISTINCT FROM j.current_version
            ORDER BY a.version LIMIT %s FOR UPDATE OF j,a SKIP LOCKED
        )
        UPDATE assessments a SET state='superseded'
        FROM obsolete o WHERE (a.workspace_id,a.version)=(o.workspace_id,o.version)
    """, (limit,)).rowcount


def settle_drained_runs(conn, limit):
    """Finish runs whose last queued check was retired, even after a worker restart."""
    runs = conn.execute("""
        SELECT r.id FROM runs r
        WHERE (r.state='screening' OR (r.state='paused' AND r.error=%s)) AND NOT EXISTS (
            SELECT FROM assessments a WHERE (a.workspace_id,a.run_id)=(r.workspace_id,r.id)
              AND a.state IN ('queued','running')
        )
        ORDER BY r.created_at,r.id LIMIT %s FOR UPDATE OF r SKIP LOCKED
    """, (OPENAI_QUOTA_ERROR, limit)).fetchall()
    for run in runs:
        settle_run(conn, run["id"])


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


def prepare_assessment(conn, task):
    blocked = workspace_blocked(conn, lock=True)
    _lock_assessment_run(conn, task)
    # Collection can make this version current again. Lock the job before re-reading
    # its current version and presence so the two transitions agree on who queues it.
    job = conn.execute("""SELECT CASE WHEN restore_override IS NULL THEN previous_assessment_version END AS previous
                          FROM jobs WHERE id=%s FOR UPDATE""", (task["job_id"],)).fetchone()
    check_assessment_claim(conn, task)
    if blocked:
        raise WorkspaceBlocked
    if conn.execute(f"""SELECT 1 FROM jobs j JOIN assessments a ON a.job_id=j.id
                        WHERE a.version=%s AND {ACTIONABLE_ASSESSMENT}""", (task["version"],)).fetchone():
        snapshot = task["input"]
        same_policy = snapshot.get("policy") == store.POLICY
        # Only a posting the index does not hold reads its board facts from its job, which keeps that payload.
        source = None if same_policy else conn.execute("SELECT posting FROM jobs WHERE id=%s",
                                                      (task["job_id"],)).fetchone()["posting"]
        posting = store.with_board_facts(snapshot["posting"], source, reread=not same_policy, conn=conn)
        profile = snapshot["profile"] if same_policy else store.screening_profile(snapshot["profile"])
        version = (task["version"] if same_policy and posting is snapshot["posting"] else
                   store.assessment_version(posting, profile, store.POLICY))
        if same_policy and version == task["version"]:
            snapshot["posting"] = posting
            if job["previous"] and (checkpoint := _screening_checkpoint(conn, task, job["previous"])):
                task["checkpoint"] = checkpoint
            return True
        if version == task["version"]:
            raise ValueError("Assessment policy does not match its version")
        # Keep the frozen input but restart screening under the executing policy.
        envelope = {"posting": posting, "profile": profile, "policy": store.POLICY,
                    **{key: snapshot[key] for key in ("review_fingerprint", "employer_key") if snapshot.get(key)}}
        store.queue_assessment(conn, version, task["job_id"], task["run_id"], envelope,
                               priority_requested=task["priority_requested"])
        store.replace_assessment(conn, task["job_id"], task["version"], version)
        mark_inbox_changed(conn)
    else:
        store.supersede_assessment(conn, task["version"])
    if task["run_id"]:
        settle_run(conn, task["run_id"])
    return False


def _screening_checkpoint(conn, task, previous_version):
    """Carry a finished screening decision when only its ranking inputs changed."""
    current = task["input"]
    posting = current["posting"]
    criteria = current["profile"]["criteria"]
    # These readers can find different evidence even while the saved posting is unchanged.
    if form_target(posting.get("application_url") or posting["url"]) or criteria.get("employer_locations"):
        return None
    previous = conn.execute(f"""SELECT a.result,{SCREENING_INPUT} AS input FROM assessments a
        WHERE a.version=%s AND a.job_id=%s AND a.state='complete' AND a.input IS NOT NULL AND a.review IS NULL
          AND a.result->>'reviewed_by_user' IS DISTINCT FROM 'true'""", (previous_version, task["job_id"])).fetchone()
    if not previous or not (result := previous["result"]):
        return None
    if any(key in result for key in ("detail_pending", "screening_issues", "profile_question")):
        return None
    old = previous["input"]
    policy = old.get("policy")
    predecessor = store.RANK_ONLY_PREDECESSORS.get(store.POLICY)
    if not policy or policy not in (predecessor, store.POLICY) or not old["profile"]:
        return None
    profile = {**current["profile"], "criteria": dict(criteria)}
    if policy == predecessor:
        profile["criteria"].pop("target_levels", None)
    else:
        profile["criteria"]["target_levels"] = old["profile"]["criteria"].get("target_levels", [])
    if (profile != old["profile"] or old.get("employer_key") != current.get("employer_key")
            or old.get("review_fingerprint") != current.get("review_fingerprint")
            or old["posting"].get(index_version.INDEX_BOARD_VERSION) != posting.get(index_version.INDEX_BOARD_VERSION)
            or store.assessment_version(posting, profile, policy) != previous_version):
        return None
    return {**{key: value for key, value in result.items() if key != "preference_score"}, "model_calls": 0}


def _defer_if_needed(conn, task, exc):
    """A pause returns the attempt to the queue without using up a retry."""
    retry_at = None
    if isinstance(exc, WorkspaceBlocked):
        reason = str(exc)
    elif isinstance(exc, PaidUsageLimit) and exc.work_deferred:
        reason, retry_at = exc.reason, exc.retry_at
    elif failure_reason(exc) == OPENAI_QUOTA_ERROR:
        # Wait on the provider's cooldown without holding checks that can finish from saved answers.
        reason = OPENAI_QUOTA_ERROR
        retry_at = datetime.now(UTC) + timedelta(seconds=max(1, ai_route.paused_seconds()))
    else:
        return False
    conn.execute("""UPDATE assessments SET state='queued',worker_id=NULL,claim_id=NULL,lease_expires_at=NULL,
                    attempts=attempts-1,error=%s,retry_at=%s,budget_deferred=%s WHERE version=%s""",
                 (reason, retry_at, retry_at is not None, task["version"]))
    return True


def _failed_attempt(task, exc, draft, categories):
    """Return the card, error and retry delay for a failed check. Only a final attempt can publish a draft."""
    if getattr(exc, "work_deferred", False):
        return None, None, None
    refusal = isinstance(exc, ModelRefusalError)
    if refusal:
        categories.add("model_refusal")
    limited = isinstance(exc, PaidUsageLimit)
    pending = limited and exc.reason == MONTHLY_RESERVATION_PENDING
    detail = "The model could not assess this opening." if refusal else str(exc)[:ERROR_DETAIL_LIMIT]
    error = f"{type(exc).__name__}: {detail}"
    if task["attempt"] < MAX_ATTEMPTS and (not limited or pending):
        return None, error, _assessment_retry_delay(exc, task["attempt"])

    # Preserve what fit established before the last check failed.
    card = None
    if draft or refusal:
        previous = draft or task.get("result") or {}
        notice = detail if refusal else "A mandatory screening check could not finish."
        card = {"evidence": [], **previous, "outcome": "needs_review", "requirements_fit": "unknown", "reason": notice,
                "screening_stage": "fit",
                "uncertainties": list(dict.fromkeys([*previous.get("uncertainties", ()), notice])),
                "screening_issues": sorted(categories | set(previous.get("screening_issues", ())))}
    if pending:
        # Holds that never cleared mean the account's monthly allowance is all but spent.
        categories.add(MONTHLY_BUDGET_ERROR)
    return card, None if card else error, None


def _verified_assessment_result(conn, task, outcome, result):
    posting = (task.get("input") or {}).get("posting", {})
    version = posting.get(index_version.INDEX_BOARD_VERSION)
    if result and version and workday.needs_detail(posting, posting.get("board_facts", {})):
        # The listing can change while the screening model is running.
        current = conn.execute(index_version.current_listing("v.version", "%(key)s", "%(version)s"),
                               {"key": workday.native_key(posting), "version": version}).fetchone()
        if current is None or current["version"] != version:
            outcome = None
    if outcome is None:
        return {"outcome": "needs_review", "location_scope": "unread", "detail_pending": True,
                "reason": "The employer posting is awaiting verification.",
                "model_calls": (result or {}).get("model_calls", 0)}
    return result


def finish_assessment(conn, task, outcome: dict | Exception | None, *, issues=(), draft_result=None, notify=True):
    """Commit one claimed attempt. None means the source has no verified posting to screen."""
    if workspace_blocked(conn, lock=True):
        # A block during the model call must leave the worker stage as deferred, just like a block before it.
        if not isinstance(outcome, Exception):
            raise WorkspaceBlocked
        outcome = WorkspaceBlocked()
    _lock_assessment_run(conn, task)
    run_id = task["run_id"]
    categories = set(issues)
    if isinstance(outcome, Exception):
        result, error, delay = _failed_attempt(task, outcome, draft_result, categories)
    else:
        result, error, delay = outcome, None, None

    # The answer request locks the profile too. Take it before the assessment so either side can queue a recheck.
    question = result.get("profile_question") if result and result["outcome"] == "needs_review" else None
    profile = profile_data(conn, lock=True) if question else None
    job = conn.execute("SELECT current_version FROM jobs WHERE id=%s FOR UPDATE", (task["job_id"],)).fetchone()
    if not _assessment_claim_valid(conn, task):
        return
    if job["current_version"] != task["version"]:
        store.supersede_assessment(conn, task["version"])
        if run_id:
            settle_run(conn, run_id, notify=notify)
        return "superseded"
    result = _verified_assessment_result(conn, task, outcome, result)
    if run_id:
        for category in sorted(categories):
            _record_screening_issue(conn, run_id, category)
    if isinstance(outcome, Exception) and _defer_if_needed(conn, task, outcome):
        return

    state = "complete" if result is not None else "queued" if delay is not None else "error"
    conn.execute("""UPDATE assessments SET state=%s,worker_id=NULL,claim_id=NULL,lease_expires_at=NULL,error=%s,
                    retry_at=now()+%s*interval '1 second',budget_deferred=false,result=COALESCE(%s,result)
                    WHERE version=%s""", (state, error, delay, Jsonb(result) if result is not None else None, task["version"]))
    if question and not result.get("detail_pending") and any(fact["id"] == question["fact_id"] for fact in profile["facts"]):
        _rescreen_question_jobs(conn, profile, question["fact_id"])
    if result and result["outcome"] in INBOX_OUTCOMES and not result.get("detail_pending"):
        conn.execute("UPDATE jobs SET surfaced_at=now() WHERE surfaced_at IS NULL AND id=%s", (task["job_id"],))
    if state == "error":
        event("assessment_failed", level="warn", reason=failure_reason(outcome))
    if run_id:
        settle_run(conn, run_id, notify=notify)
    if state != "queued":
        mark_inbox_changed(conn)
    return state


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
