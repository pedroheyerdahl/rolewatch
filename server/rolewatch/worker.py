"""The single local worker: collects runs and assesses queued posting versions."""
import logging
import os
import time
from collections import defaultdict
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum, auto
from functools import partial
from heapq import nsmallest
from threading import local
from uuid import UUID

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from openai import APIError, APIStatusError
from psycopg.types.json import Jsonb

from .auth import pilot_enabled
from .collector import PartialBoardRead, collect, collect_boards, enrich_greenhouse_pay, is_jobgether_repost_board
from .config import DAILY_SCREENING_CALLS, SEARCH_MODEL, model_configured, validate_pilot_limits
from .criteria import WORK_BRIEF_FIELDS, search_setup_error
from .discovery import discovery_run
from .discovery_leads import queue_tracked_board_rechecks, verify_board_leads
from .graph import TITLE_TRIAGE_PROMPT, ScreeningBudgetExhausted, build_graph, screening_call_guard, triage_titles
from .paid_usage import PaidUsageLimit
from .preferred import search_companies as search_preferred_companies
from .queues import AUTOMATED, CANONICAL_JOB, INBOX_ASSESSMENT, LOCATION_SCOPE, NOT_BLOCKED, OPEN
from .schedule import due_slot, schedule_zone
from .source_http import retry_after_seconds
from .store import (POLICY, SCREENING_BUDGET_DEFERRED, SCREENING_CALLS_USED, SCREENING_PAUSE_READY_LOCK,
                    CheckpointPool, WorkspaceBlocked, bind_workspace, check_run_cancelled, db, digest, enqueue_run,
                    ingest_posting, initialize, pilot_control_schema_ready, profile_data, record_presence,
                    record_status, require_workspace_schema,
                    reserve_screening_usage, saved_criteria, screening_profile, search_rule, settle_run,
                    version_posting)
from .telemetry import ERROR_DETAIL_LIMIT, context, event, failure_reason, source_failure_category, stage

MAX_ATTEMPTS = 3
# The previous API could queue a saved answer without resetting its screening attempts.
UNSTARTED_REVIEW = "a.review IS NOT NULL AND a.error IS NULL AND a.retry_at IS NULL"
# Assessments wait on the model, so a few run at once.
CONCURRENT_ASSESSMENTS = 4
CONCURRENT_WORKSPACES = 2
CHECKPOINT_PRUNE_BATCH_SIZE = 250
JEV_SAMPLE_SIZE = 32
GREENHOUSE_PAY_DETAILS_PER_RUN = 5


def reserve_screening_call(assessment_version=None):
    # Commit before calling the provider so retries and worker restarts share the limit.
    with db() as conn:
        if assessment_version is not None and not conn.execute(
            "SELECT 1 FROM assessments WHERE version=%s AND state='running'", (assessment_version,),
        ).fetchone():
            raise CancelledError
        if not reserve_screening_usage(conn, DAILY_SCREENING_CALLS):
            raise ScreeningBudgetExhausted


def board_title_filter(source, brief):
    context_key = digest([SEARCH_MODEL, TITLE_TRIAGE_PROMPT, brief])
    saved = source["title_triage"] or {}
    decisions = dict(saved["titles"]) if saved.get("context") == context_key else {}
    attempted = False

    def titles_to_skip(titles, *, complete=True):
        nonlocal attempted
        titles = set(filter(None, titles))
        pending = sorted(titles - decisions.keys())
        if pending and not attempted:
            attempted = True
            try:
                excluded = triage_titles(pending, brief)
            except (ScreeningBudgetExhausted, PaidUsageLimit):
                source["triage_deferred"] = True
            except (APIError, ValueError, TimeoutError):
                event("title_triage_unavailable", level="warn", reason="model_or_validation_failed")
            else:
                decisions.update({title: title in excluded for title in pending})
                if os.getenv("ROLEWATCH_JEV_SHADOW") == "1":
                    # Hash order samples across the batch instead of taking an alphabetical prefix.
                    sample = nsmallest(JEV_SAMPLE_SIZE, pending, key=digest)
                    source["title_triage_sample"] = {
                        "brief": brief, "total": len(pending),
                        "decisions": {title: decisions[title] for title in sample},
                    }
        if complete:
            active = {title: decisions[title] for title in titles & decisions.keys()}
            source["title_triage"] = {"context": context_key, "titles": active} if active else None
        skipped = {title for title in titles if decisions.get(title)}
        if source.get("triage_deferred"):
            skipped.update(titles - decisions.keys())
        return skipped

    return titles_to_skip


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
                j.duplicate_of IS NULL AND j.current_version=task.version AND j.status='Not applied yet'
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


def enrich_board_pay(run_id, source, postings, skipped):
    """Read missing pay only for shortlisted Greenhouse revisions."""
    with db() as conn:
        cached = {row["id"]: row["revision"] for row in conn.execute("""
            SELECT j.posting#>>'{raw,id}' AS id, j.posting#>>'{raw,updated_at}' AS revision
            FROM job_sources s JOIN jobs j ON j.id=s.job_id
            WHERE s.source_id=%s AND j.duplicate_of IS NULL
              AND (j.posting->'raw') ? 'pay_input_ranges'
        """, (source["id"],))}
    targets = []
    for posting in postings:
        raw = posting.get("raw") or {}
        revision = raw.get("updated_at")
        if (posting["title"] not in skipped and isinstance(revision, str) and revision
                and cached.get(str(raw.get("id"))) != revision):
            targets.append(posting)
    # Rotate candidates across runs so a bad detail endpoint cannot starve a board.
    shortlist = nsmallest(GREENHOUSE_PAY_DETAILS_PER_RUN, targets,
                         key=lambda posting: digest([str(run_id), posting["key"]]))
    enriched = {}
    for posting in shortlist:
        with db() as conn:
            check_run_cancelled(conn, run_id, lock=True)
            # A restart still counts reads attempted before the board receipt was saved.
            reserved = conn.execute("""UPDATE runs SET greenhouse_pay_reads=greenhouse_pay_reads+1
                WHERE id=%s AND greenhouse_pay_reads < %s RETURNING id""",
                (run_id, GREENHOUSE_PAY_DETAILS_PER_RUN)).fetchone()
            if reserved is None:
                break
        try:
            enriched[posting["key"]] = enrich_greenhouse_pay(source, posting)
        except (OSError, ValueError) as error:
            reason = failure_reason(error)
            event("greenhouse_pay_unavailable", level="warn", reason=reason)
            if reason == "rate_limited":
                break
    return [enriched.get(posting["key"], posting) for posting in postings]


def source_run(run):
    def check_cancelled():
        with db() as conn:
            check_run_cancelled(conn, run["id"])

    known = defaultdict(list)
    workday_keys = defaultdict(set)
    with db() as conn:
        criteria = screening_profile(profile_data(conn))["criteria"]
        sources = conn.execute("SELECT * FROM sources WHERE watched ORDER BY name").fetchall()
        for row in conn.execute("""SELECT s.id,s.kind,j.url,j.status,j.identity_keys,j.posting->>'key' AS key
            FROM sources s
            JOIN job_sources p ON p.source_id=s.id AND p.on_board
            JOIN jobs j ON j.id=p.job_id
            WHERE s.watched AND s.kind IN ('workday','smartrecruiters')
              AND (j.status='Not applied yet' OR s.kind='workday') AND j.duplicate_of IS NULL"""):
            if row["status"] == "Not applied yet":
                known[row["id"]].append(row["url"])
            if row["kind"] == "workday":
                workday_keys[row["id"]].add(row["key"])
                workday_keys[row["id"]].update(key.removeprefix("ats:") for key in row["identity_keys"] or ()
                                               if key.startswith("ats:workday:"))

    receipts = list(run["sources"])
    # Resume finished boards after interruption. Each board commits its receipt and queue together.
    finished = {receipt["id"] for receipt in receipts}
    brief = {key: criteria[key] for key in WORK_BRIEF_FIELDS}
    filters = {}
    checks = []
    for source in sources:
        source_id = source["id"]
        if source_id in finished or is_jobgether_repost_board(source["url"]):
            continue
        options = {"known_urls": known[source_id]} if known[source_id] else {}
        if brief["titles"] or brief["skills"]:
            filters[source_id] = board_title_filter(source, brief)
            if source["kind"] == "workday":
                options.update(skip_titles=filters[source_id], known_keys=workday_keys[source_id])
        checks.append((source, options))
    for source, duration_ms, postings, failure in collect_boards(checks, collect, check_cancelled=check_cancelled):
        check_cancelled()
        receipt = {"id": source["id"], "name": source["name"], "state": "ok", "seen": 0, "error": None}
        reason = None
        try:
            if failure is not None:
                if not postings and not isinstance(failure, PartialBoardRead):
                    raise failure
                receipt.update(state="partial", error=str(failure)[:ERROR_DETAIL_LIMIT],
                               category=source_failure_category(failure_reason(failure)))
            receipt["seen"] = len(postings)
            title_filter = filters.get(source["id"])
            complete = failure is None
            skipped = (title_filter((posting["title"] for posting in postings), complete=complete)
                       if title_filter and source["kind"] != "workday" else set())
            if source["kind"] == "greenhouse" and postings:
                postings = enrich_board_pay(run["id"], source, postings, skipped)
            if "title_triage_sample" in source:
                receipt["title_triage_sample"] = source["title_triage_sample"]
            if complete and source.get("triage_deferred"):
                receipt.update(state="partial", error="Daily screening limit reached. New titles will be checked on the next board refresh.")
            with db() as conn:
                check_run_cancelled(conn, run["id"], lock=True)
                # Removal and collection serialize on the board before changing its presence.
                saved = conn.execute("SELECT title_triage FROM sources WHERE id=%s AND watched FOR UPDATE",
                                     (source["id"],)).fetchone()
                if saved is None:
                    continue
                if source["title_triage"] != saved["title_triage"]:
                    conn.execute("UPDATE sources SET title_triage=%s WHERE id=%s",
                                 (Jsonb(source["title_triage"]), source["id"]))
                # Read the latest profile after the board fetch and hold it through assessment queueing.
                profile = profile_data(conn, lock=True)
                new = 0
                seen_ids = []
                listed_urls = {posting["url"] for posting in postings} if complete else None
                for posting in postings:
                    job_id, queued, _ = ingest_posting(conn, posting, profile, run["id"], listed_urls=listed_urls,
                                                       allow_new=posting["title"] not in skipped)
                    new += queued
                    if job_id:
                        seen_ids.append(job_id)
                record_presence(conn, source["id"], seen_ids, complete=complete)
                conn.execute(
                    "UPDATE runs SET sources=%s, seen=seen+%s, new_versions=new_versions+%s WHERE id=%s",
                    (Jsonb(receipts + [receipt]), len(postings), new, run["id"]),
                )
        except CancelledError:
            raise
        except Exception as exc:
            reason = failure_reason(exc)
            receipt.update(state="error", seen=0, error=f"{type(exc).__name__}: {str(exc)[:ERROR_DETAIL_LIMIT]}",
                           category=source_failure_category(reason))
            with db() as conn:
                check_run_cancelled(conn, run["id"], lock=True)
                conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb(receipts + [receipt]), run["id"]))
        event("collection_completed", level="error" if reason else "info", run_id=str(run["id"]), stage="collection",
              reason=reason,
              kind=source.get("kind") if source.get("kind") in {"greenhouse", "lever", "ashby", "workable", "workday", "smartrecruiters"} else "other",
              outcome=receipt["state"], seen=receipt["seen"],
              duration_ms=duration_ms)
        receipts.append(receipt)


def process_run(run):
    with stage("collection"):
        source_run(run)
    queue_tracked_board_rechecks(run["id"])
    with stage("preferred_discovery"):
        search_preferred_companies(run)
    if run["kind"] == "search":
        with db() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id=%s", (run["id"],)).fetchone()
        if run["state"] == "cancelled":
            raise CancelledError
        with stage("discovery"):
            discovery_run(run)
    else:
        verify_board_leads(run["id"])
    with stage("settle_run"), db() as conn:
        run_id = run["id"]
        check_run_cancelled(conn, run_id, lock=True)
        profile = profile_data(conn, lock=True)
        open_assessments = f"""
            SELECT j.posting FROM jobs j
            JOIN assessments a ON a.job_id=j.id AND a.version=j.current_version
            WHERE {CANONICAL_JOB} AND {OPEN} AND {NOT_BLOCKED}
        """
        jobs = conn.execute(f"{open_assessments} AND a.state='cancelled'").fetchall()
        if run["kind"] == "search":
            jobs.extend(conn.execute(f"""
                {open_assessments} AND {INBOX_ASSESSMENT} AND {AUTOMATED} AND a.review IS NULL
                  AND {LOCATION_SCOPE} IS DISTINCT FROM 'excluded'
                  AND a.input->>'policy' IS DISTINCT FROM %s
                ORDER BY j.id LIMIT 100
            """, (POLICY,)).fetchall())
        queued = sum(version_posting(conn, job["posting"], profile, run_id) for job in jobs)
        if queued:
            conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (queued, run_id))
        settle_run(conn, run_id, collected=True)


def screening_stage(output):
    if "assessment" in output:
        return "assessment"
    return "eligibility"


def lock_assessment_run(conn, task):
    # Cancellation and assessment completion both take the run lock before writing assessments.
    if task["run_id"]:
        conn.execute("SELECT id FROM runs WHERE id=%s FOR UPDATE", (task["run_id"],))


def process_assessment(task, graph):
    config = {"configurable": {"thread_id": task["version"]}}
    snapshot = graph.get_state(config)
    paused = any(item.interrupts for item in snapshot.tasks)
    if paused and not task["review"]:
        output = snapshot.values
    elif not paused and not snapshot.next and snapshot.values.get("result"):
        output = snapshot.values
    else:
        starting = not paused and not snapshot.next
        if starting:
            # Save the primary assessment before paid follow-up work, or save once on completion or review.
            output = graph.invoke({"input": task["input"]}, config, durability="exit",
                                  interrupt_before=["check_eligibility"])
        else:
            resume = Command(resume=task["review"]) if paused else None
            output = graph.invoke(resume, config)
        snapshot = graph.get_state(config)
        if starting and snapshot.next == ("check_eligibility",):
            output = graph.invoke(None, config)
            snapshot = graph.get_state(config)
        paused = any(item.interrupts for item in snapshot.tasks)
    data = {**output["result"], "screening_stage": screening_stage(output)}
    for key in ("profile_facts", "model_calls", "input_tokens", "output_tokens"):
        if key in output:
            data[key] = output[key]
    # The question belongs to an open review only.
    data.pop("review_question", None)
    if paused:
        data["review_question"] = output["review_question"]
    with db() as conn:
        lock_assessment_run(conn, task)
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


def assessment_retry_delay(exc, attempt):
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


def assess(task, graph):
    if not task["actionable"]:
        with db() as conn:
            lock_assessment_run(conn, task)
            conn.execute("UPDATE assessments SET state='superseded',review=NULL,error=NULL WHERE version=%s AND state='running'",
                         (task["version"],))
            if task["run_id"]:
                settle_run(conn, task["run_id"])
        return
    token = screening_call_guard.set(partial(reserve_screening_call, task["version"]))
    try:
        with context(run_id=str(task["run_id"]) if task["run_id"] else None, assessment_id=task["version"]):
            with stage("assessment", attempt=task["attempts"]):
                process_assessment(task, graph)
    except CancelledError:
        return
    except (ScreeningBudgetExhausted, PaidUsageLimit, WorkspaceBlocked) as exc:
        error = SCREENING_BUDGET_DEFERRED if isinstance(exc, ScreeningBudgetExhausted) else str(exc)
        retry_at = exc.retry_at if isinstance(exc, PaidUsageLimit) else None
        with db() as conn:
            lock_assessment_run(conn, task)
            conn.execute("""UPDATE assessments SET state='queued',attempts=attempts-1,error=%s,retry_at=%s
                            WHERE version=%s AND state='running'""",
                         (error, retry_at, task["version"]))
    except Exception as exc:
        retry = task["attempts"] < MAX_ATTEMPTS
        delay = assessment_retry_delay(exc, task["attempts"]) if retry else None
        with db() as conn:
            lock_assessment_run(conn, task)
            conn.execute(
                """UPDATE assessments SET state=%s,error=%s,retry_at=now()+%s*interval '1 second'
                   WHERE version=%s AND state='running'""",
                ("queued" if retry else "error", f"{type(exc).__name__}: {str(exc)[:ERROR_DETAIL_LIMIT]}", delay, task["version"]),
            )
            if task["run_id"]:
                settle_run(conn, task["run_id"])
    finally:
        screening_call_guard.reset(token)


def screening_graph_factory(checkpoints: CheckpointPool):
    graphs = local()

    def graph_for_thread():
        # Each assessment thread keeps its own saver lock and borrows scoped connections as needed.
        if not hasattr(graphs, "screening"):
            graphs.screening = build_graph(PostgresSaver(checkpoints))
        return graphs.screening

    return graph_for_thread


def assess_batch(pool, tasks, graph_factory):
    def run(task):
        assess(task, graph_factory())

    # Assessment threads need their own copy of the selected workspace context.
    pending = [pool.submit(copy_context().run, run, task) for task in tasks]
    # Recovery must wait for outstanding tasks in this batch to stop writing.
    wait(pending)
    for future in pending:
        future.result()


def scheduled_run(conn, now, rule):
    """Queue the most recent due search."""
    slot = due_slot(now, rule)
    if slot is None:
        return
    slot = slot.astimezone(timezone.utc)
    cutoff = now.astimezone(timezone.utc) - timedelta(days=1)
    if rule.get("anchor"):
        cutoff = max(cutoff, datetime.fromisoformat(rule["anchor"]))
    if slot < cutoff:
        return
    midnight = slot.astimezone(schedule_zone(rule)).replace(hour=0, minute=0, second=0, microsecond=0)
    conn.execute("SELECT pg_advisory_xact_lock(111917)")
    due = conn.execute("""
        SELECT NOT EXISTS (SELECT FROM runs WHERE kind IN ('live','search')
            AND (state IN ('queued','running') OR COALESCE(collection_started_at, created_at) >= %s)) AS due,
            EXISTS (SELECT FROM runs WHERE kind='search'
                AND (state<>'cancelled' OR cancelled_after_collection)
                AND COALESCE(collection_started_at, created_at) >= %s) AS searched_today
    """, (slot, midnight)).fetchone()
    if due["due"]:
        # Public discovery runs once a day. Later slots only refresh the watched boards.
        kind = "live" if due["searched_today"] else "search"
        run_id = enqueue_run(conn, kind)
        event("run_queued", run_id=str(run_id), kind=kind, outcome="scheduled",
              queue_age_ms=max(0, round((now - slot).total_seconds() * 1000)))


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


@dataclass
class WorkerState:
    next_check: float = 0
    retry_at: float = 0
    ready: bool = False


def prune_checkpoints(conn):
    # Completed results are saved separately. A stopped screening can replay startup from its saved input.
    # Step 1 ends at the deterministic gate. Pending writes can already contain later model results.
    return conn.execute("""
        WITH prunable AS (
            SELECT a.version FROM assessments a
            WHERE EXISTS (SELECT FROM checkpoints c WHERE c.thread_id=a.version)
              AND (
                  (a.state='complete' AND a.result IS NOT NULL)
                  OR (a.state IN ('cancelled','superseded') AND a.review IS NULL
                      AND NOT EXISTS (
                          SELECT FROM checkpoints c WHERE c.thread_id=a.version AND (
                              c.checkpoint_ns<>'' OR
                              (c.metadata->'step' IN ('-1'::jsonb,'0'::jsonb,'1'::jsonb)) IS NOT TRUE
                          )
                      )
                      AND NOT EXISTS (
                          SELECT FROM checkpoint_writes w WHERE w.thread_id=a.version AND w.channel NOT IN (
                              'input','branch:to:gate','branch:to:assess','__error__'
                          )
                      )
                  )
              )
            ORDER BY a.version
            LIMIT %s
            FOR UPDATE OF a SKIP LOCKED
        ), deleted_writes AS (
            DELETE FROM checkpoint_writes w USING prunable p WHERE w.thread_id=p.version
        ), deleted_blobs AS (
            DELETE FROM checkpoint_blobs b USING prunable p WHERE b.thread_id=p.version
        ), deleted_checkpoints AS (
            DELETE FROM checkpoints c USING prunable p WHERE c.thread_id=p.version RETURNING c.thread_id
        )
        SELECT count(DISTINCT thread_id) AS threads FROM deleted_checkpoints
    """, (CHECKPOINT_PRUNE_BATCH_SIZE,)).fetchone()["threads"]


@contextmanager
def turn_connection(ownership):
    if ownership is None:
        with db() as conn:
            yield conn
    else:
        # Use the session holding the advisory lock so a lost lock prevents more work.
        with ownership.transaction():
            yield ownership


def check_schedule(state: WorkerState, now: datetime, tick: float, *, ownership=None):
    if tick < state.next_check:
        return
    with turn_connection(ownership) as conn:
        checkpoint_threads_pruned = prune_checkpoints(conn)
        backlog = conn.execute("""SELECT count(*) AS queued_runs,
            (SELECT count(*) FROM assessments WHERE state='queued') AS queued_assessments,
            (SELECT max(finished_at) FROM runs WHERE kind='search' AND state='complete') AS last_successful_search_at,
            EXTRACT(EPOCH FROM now()-min(created_at))*1000 AS oldest_run_ms
            FROM runs WHERE state='queued'
        """).fetchone()
        rule = search_rule(conn, lock=True)
        if rule and search_setup_error(saved_criteria(conn)) is None:
            scheduled_run(conn, now, rule)
    last_success = backlog["last_successful_search_at"]
    event("worker_heartbeat", queued_runs=backlog["queued_runs"], queued_assessments=backlog["queued_assessments"],
          last_successful_search_at=last_success.isoformat() if last_success else None,
          queue_age_ms=round(backlog["oldest_run_ms"]) if backlog["oldest_run_ms"] is not None else None,
          checkpoint_threads_pruned=checkpoint_threads_pruned)
    state.next_check = tick + 30


def prepare_workspace(checkpoints: CheckpointPool):
    if not checkpoints.hosted:
        initialize()
    with db() as conn:
        if checkpoints.hosted:
            require_workspace_schema(conn)
        recover_work(conn)
    PostgresSaver(checkpoints).setup()


def work_once(pool, graph_factory=None, *, mode=TurnMode.LOCAL, ownership=None):
    with turn_connection(ownership) as conn:
        run, tasks = claim_work(conn, mode=mode)
    token = screening_call_guard.set(reserve_screening_call)
    try:
        if tasks:
            assess_batch(pool, tasks, graph_factory)
        elif run:
            with context(run_id=str(run["id"])):
                event("run_claimed", kind=run["kind"],
                      queue_age_ms=max(0, round((datetime.now(run["created_at"].tzinfo) - run["created_at"]).total_seconds() * 1000)))
                try:
                    with stage("run", kind=run["kind"]):
                        process_run(run)
                except CancelledError:
                    pass
                except Exception:
                    with db() as conn:
                        conn.execute("UPDATE runs SET state='error', error='Run could not finish', finished_at=now() "
                                     "WHERE id=%s AND state<>'cancelled'", (run["id"],))
    finally:
        screening_call_guard.reset(token)
    return bool(run or tasks)


def workspace_turn(workspace_id: UUID, state: WorkerState, pool, now: datetime, tick: float,
                   checkpoints: CheckpointPool, graph_factory, mode: TurnMode) -> bool:
    try:
        with bind_workspace(workspace_id), context(workspace_id=str(workspace_id)):
            if not state.ready:
                prepare_workspace(checkpoints)
                state.ready = True
            check_schedule(state, now, tick)
            return work_once(pool, graph_factory, mode=mode)
    except FinalAttemptPending:
        raise
    except Exception:
        event("worker_pass_failed", level="error", workspace_id=str(workspace_id), reason="workspace_pass_failed")
        state.ready = False
        state.retry_at = tick + 30
        return False


class PilotDispatcher:
    def __init__(self, assessments: ThreadPoolExecutor, workspaces: ThreadPoolExecutor, checkpoints: CheckpointPool):
        self.assessments = assessments
        self.workspaces = workspaces
        self.checkpoints = checkpoints
        self.graph_factory = screening_graph_factory(checkpoints)
        self.states: dict[UUID, WorkerState] = {}
        self.active: dict[UUID, Future[bool]] = {}
        self.last: UUID | None = None
        self.exclusive: UUID | None = None

    def dispatch(self, now: datetime, tick: float) -> tuple[Future[bool], ...]:
        for workspace_id, future in list(self.active.items()):
            if not future.done():
                continue
            try:
                future.result()
            except FinalAttemptPending:
                if self.exclusive is None:
                    self.exclusive = workspace_id
            else:
                if self.exclusive == workspace_id:
                    self.exclusive = None
            self.active.pop(workspace_id)
        if len(self.active) >= CONCURRENT_WORKSPACES or (self.exclusive is not None and self.active):
            return tuple(self.active.values())

        with db() as conn:
            if not pilot_control_schema_ready(conn):
                return tuple(self.active.values())
            workspace_ids = {row["id"] for row in conn.execute("SELECT id FROM rolewatch_control.workspaces WHERE blocked_at IS NULL")}

        if self.exclusive not in workspace_ids:
            self.exclusive = None
        # Resume after the last workspace served so a busy queue can't monopolize a slot.
        ordered = ([self.exclusive] if self.exclusive is not None else
                   sorted(workspace_ids, key=lambda item: (self.last is not None and item <= self.last, item)))
        for workspace_id in ordered:
            if len(self.active) >= CONCURRENT_WORKSPACES:
                break
            if workspace_id in self.active:
                continue
            state = self.states.setdefault(workspace_id, WorkerState())
            if tick >= state.retry_at:
                self.active[workspace_id] = self.workspaces.submit(
                    workspace_turn, workspace_id, state, self.assessments, now, tick, self.checkpoints, self.graph_factory,
                    TurnMode.FINAL if self.exclusive == workspace_id else TurnMode.SHARED,
                )
                self.last = workspace_id
        return tuple(self.active.values())


@contextmanager
def worker_ownership():
    with db() as ownership:
        ownership.autocommit = True
        # The session lock outlives commits and dies with this process.
        if not ownership.execute("SELECT pg_try_advisory_lock(111918) AS acquired").fetchone()["acquired"]:
            raise SystemExit("Another Rolewatch worker owns this database")
        ownership.execute("SELECT pg_advisory_lock(%s)", (SCREENING_PAUSE_READY_LOCK,))
        yield ownership


def main():
    if not model_configured():
        raise SystemExit("Set OPENAI_API_KEY to start the Rolewatch worker.")
    hosted = pilot_enabled()
    if hosted:
        validate_pilot_limits()
    logging.basicConfig(level=logging.WARNING)
    with ThreadPoolExecutor(max_workers=CONCURRENT_ASSESSMENTS) as pool:
        if hosted:
            with (worker_ownership(), CheckpointPool(CONCURRENT_ASSESSMENTS, hosted=True) as checkpoints,
                  ThreadPoolExecutor(max_workers=CONCURRENT_WORKSPACES) as workspaces):
                dispatcher = PilotDispatcher(pool, workspaces, checkpoints)
                while True:
                    dispatcher.dispatch(datetime.now(timezone.utc), time.monotonic())
                    time.sleep(1)
        else:
            while True:
                try:
                    with (worker_ownership() as ownership,
                          CheckpointPool(CONCURRENT_ASSESSMENTS, hosted=False) as checkpoints):
                        prepare_workspace(checkpoints)
                        graph_factory = screening_graph_factory(checkpoints)
                        state = WorkerState()
                        while True:
                            check_schedule(state, datetime.now(timezone.utc), time.monotonic(), ownership=ownership)
                            if not work_once(pool, graph_factory, ownership=ownership):
                                time.sleep(1)
                except Exception as exc:
                    event("worker_pass_failed", level="error", reason=failure_reason(exc))
                    time.sleep(5)


if __name__ == "__main__":
    main()
