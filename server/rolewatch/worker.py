"""Dispatch index-refresh searches, collection, and assessment across workspaces."""
import ctypes
import gc
import logging
import os
import signal
import sys
import threading
from collections import Counter
from concurrent.futures import CancelledError, ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from contextvars import copy_context
from datetime import datetime, timedelta, UTC
from functools import partial
from itertools import batched
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from types import FrameType
from uuid import uuid4

from openai import APIError
from psycopg import Error as DatabaseError
from psycopg.errors import LockNotAvailable

from . import (closure_audit, index_cascade, index_crawl, index_dedup, index_facts, index_harvest, index_match,
               index_retention, index_store, read_reuse, screening_runs, source_discovery, stops, web_bot_auth, workday_feed)
from .config import (INDEX_WORKSPACE_ID, admin_subject, extractor_writer_daily_usd,
                     model_configured, pilot_enabled, source_discovery_daily_usd, validate_pilot_limits,
                     workday_feed_enabled)
from .graph import ScreeningAttempt, build_graph
from .invitation_email import email_configured, send_first_matches_email, send_invite_request_email
from .paid_usage import PaidCallNeeded, PaidUsageLimit, background_work, bind_provider_claim_check, saved_answers_only
from .store import (PENDING_INVITE_REQUEST, WorkspaceBlocked, bind_connection_pool, bind_run_claim, bind_workspace,
                    check_run_cancelled, connection_pool, current_conninfo, db, drain_worker,
                    profile_data,
                    require_database_schema,
                    refresh_due_workspaces, stop_worker_work_on_exit, worker_slot, worker_draining,
                    worker_stopping)
from .telemetry import context, event, failure_reason, stage


def periodic_jobs():
    # Seconds between checks. Workday chooses its own retry time when another worker holds the file.
    return {
        workday_feed.feed_tick: 0,
        index_harvest.harvest_tick: 6 * 3600,
        closure_audit.audit_tick: 3600,
        index_retention.retention_tick: 3600,
        source_discovery.discovery_tick: 10 * 60,
    }


HOURLY_JOBS = (index_crawl.embed_tick, index_dedup.dedup_tick)
CONCURRENT_RUNS = 6
# Maintenance, email delivery and the two facts jobs each reserve one more slot.
BACKGROUND_TASKS = len(periodic_jobs()) + len(HOURLY_JOBS) + len(index_store.CRAWL_SCOPES) + 4
# Each background task holds a connection, plus one spare. A run saves its matches holding the index's openings and
# its workspace at once, and each assessment holds its fact-read claim's connection while a cold read borrows a second,
# so both count twice. Add the boards and slow sites crawls' writers and known-posting reads (index_crawl), the Workday
# file's writers and the board facts refresh, and the pages the embedding pass saves at once. The lease heartbeat
# has a connection of its own. The watch lock sessions reserve one each within this budget.
WORKER_POOL_SIZE = (2 * CONCURRENT_RUNS + BACKGROUND_TASKS + 1 + 2 * index_crawl.INDEX_WRITERS
                    + 2 * screening_runs.CONCURRENT_ASSESSMENTS + index_match.EMBEDDING_CONCURRENCY)
# How long a worker asked to stop, as a deploy replaces it, waits for its crawls to save their reads in flight. The
# platform's draining time (RAILWAY_DEPLOYMENT_DRAINING_SECONDS) must be longer.
DRAIN_SECONDS = 90
SCHEDULE_CHECK_SECONDS = 5
FACTS_POLL_SECONDS = 60
SECONDS_PER_HOUR = 3600
# On Railway the worker starts beside the API's pre-deploy migration, which has a 120 second timeout.
SCHEMA_WAIT_SECONDS = 180
ASSESSMENT_INPUT_RETIRE_BATCH_SIZE = 250
RESCREEN_BATCH_SIZE = 25
SCREENING_GRAPH = build_graph()


def replay_rechecks(run, tried):
    """Decide queued rechecks from saved answers. Checks needing new evidence wait in the normal queue."""
    while True:
        with db() as conn:
            tasks = screening_runs.claim_replays(conn, run, tried, RESCREEN_BATCH_SIZE)
        if not tasks:
            return
        for task in tasks:
            tried.add(task["version"])
            assess(task, SCREENING_GRAPH, replay=True)


def process_rescreen(run):
    run_id = run["id"]
    # A save may have seen this run as queued just before it was claimed.
    # Take its committed settings, then release the profile lock before touching jobs.
    with db() as conn:
        profile = profile_data(conn, lock=True)
    after = ""
    seen = 0
    tried = set()
    while True:
        with db() as conn:
            after, count = screening_runs.prepare_rescreen_batch(conn, run_id, profile, after, RESCREEN_BATCH_SIZE)
            seen += count
        replay_rechecks(run, tried)
        with db() as conn:
            if count < RESCREEN_BATCH_SIZE:
                # The replay ran outside the batch's transaction: a cancel, block or lost lease since then wins.
                check_run_cancelled(conn, run_id, lock=True)
                screening_runs.finish_rescreen(conn, run_id, seen)
                return
            if conn.execute("""SELECT 1 FROM runs WHERE state='queued'
                AND collection_started_at IS NULL AND kind='search' LIMIT 1""").fetchone():
                # On resume, reuse the versions already written by this rescreen.
                screening_runs.requeue_claimed_run(conn, run)
                return


def process_run(run, submit_watch=None):
    if run["kind"] == "rescreen":
        process_rescreen(run)
        return
    with db() as conn:
        matched = conn.execute("SELECT 1 FROM run_steps WHERE run_id=%s AND step_id='index_match' AND state='ok'",
                               (run["id"],)).fetchone()
    try:
        if not matched:  # A resumed run keeps the matching it already committed.
            with stage("collection"):
                if submit_watch is None:
                    failed = index_crawl.refresh_watched(run)
                else:
                    with db() as conn:
                        due, failed = index_store.watched_refresh_state(conn, run["collection_started_at"])
                    if due:
                        refresh = submit_watch(run)
                        while not wait((refresh,), timeout=1).done:
                            with db() as conn:
                                check_run_cancelled(conn, run["id"])
                        failed = refresh.result()
                with db() as conn:
                    check_run_cancelled(conn, run["id"])
                if failed:
                    event("watched_refresh_incomplete", level="warn")
            with stage("index_match"):
                index_cascade.live_run(run, collection_failed=failed)
    except (APIError, PaidUsageLimit, TimeoutError, index_cascade.ProfileChanged) as error:
        with db() as conn:
            check_run_cancelled(conn, run["id"], lock=True)
            screening_runs.save_run_step(conn, run["id"], "index_match", "Index matching", state="error",
                                         error=failure_reason(error))
    with stage("settle_run"):
        run_id = run["id"]
        with db() as conn:
            job_ids = screening_runs.search_rechecks(conn, run)
        for batch in batched(job_ids, RESCREEN_BATCH_SIZE):
            with db() as conn:
                screening_runs.prepare_search_rechecks(conn, run, list(batch))
        with db() as conn:
            check_run_cancelled(conn, run_id, lock=True)
            screening_runs.settle_run(conn, run_id, collected=True)


def assess(task, graph, *, replay=False):
    """Screen one claimed check. A replay decides it from saved answers only: a check that needs a paid call, or whose
    read fails, goes back to the queue unchanged and runs there with paid calls and retries."""
    attempt = ScreeningAttempt(final=not replay and task["attempt"] == screening_runs.MAX_ATTEMPTS,
                               saved_facts=read_reuse.SAVED_FACTS)
    try:
        if not replay and task["attempts"] < task["attempt"]:
            with db() as conn:
                if not screening_runs.start_final_attempt(conn, task):
                    return
        with db() as conn:
            if not screening_runs.prepare_assessment(conn, task):
                return
        with (bind_provider_claim_check(partial(screening_runs.check_assessment_claim, task=task)),
              saved_answers_only(replay),
              context(run_id=str(task["run_id"]) if task["run_id"] else None, assessment_id=task["version"]),
              stage("assessment", attempt=task["attempt"], replay=replay)):
            posting = index_store.collected_posting(task["input"]["posting"])
            result = None
            if posting is not None:
                state = {"input": {**task["input"], "posting": posting}}
                if "checkpoint" in task and posting == task["input"]["posting"]:
                    state["result"] = task["checkpoint"]
                result = graph.invoke(state, context=attempt)["result"]
            with db() as conn:
                screening_runs.finish_assessment(conn, task, result, issues=attempt.issues)
    except CancelledError:
        return
    except Exception as exc:
        if not replay:
            # Shutdown can begin while the failed attempt is being saved.
            with suppress(CancelledError), db() as conn:
                screening_runs.finish_assessment(
                    conn, task, exc, issues=attempt.issues, draft_result=attempt.draft_result,
                )
            return
        if not worker_stopping():
            with db() as conn:
                screening_runs.requeue_claimed_assessment(conn, task)
            if not isinstance(exc, PaidCallNeeded):
                event("replay_released", level="warn", reason=failure_reason(exc))
    finally:
        if worker_stopping():
            with db() as conn:
                screening_runs.requeue_claimed_assessment(conn, task, attempts=None if replay else task["attempt"] - 1)


def retire_assessment_inputs(conn):
    # A later request for this exact version reconstructs its input in queue_assessment.
    return conn.execute("""
        WITH obsolete AS (
            SELECT a.version FROM assessments a JOIN jobs j ON j.id=a.job_id
            WHERE a.input IS NOT NULL AND a.state IN ('cancelled','superseded') AND a.review IS NULL
              AND a.version<>j.current_version AND a.version IS DISTINCT FROM j.previous_assessment_version
              AND NOT COALESCE(a.result ? 'review_question',false)
            ORDER BY a.version LIMIT %s FOR UPDATE OF a SKIP LOCKED
        )
        UPDATE assessments a SET input=NULL,description_digest=NULL FROM obsolete o WHERE a.version=o.version
    """, (ASSESSMENT_INPUT_RETIRE_BATCH_SIZE,)).rowcount


def maintain_workspace():
    # A recheck waits for the profile lock, so it holds no lock retirement took. A held profile leaves the
    # rechecks due for a later tick instead of delaying the next accounts' maintenance.
    try:
        with db() as conn:
            conn.execute("SET LOCAL lock_timeout = '100ms'")
            workday_page_rechecks = screening_runs.recheck_workday_pages(conn)
    except LockNotAvailable:
        workday_page_rechecks = 0
    # Release the job and assessment locks before settling their runs, which cancellation locks first.
    with db() as conn:
        screening_runs.supersede_obsolete_assessments(conn, ASSESSMENT_INPUT_RETIRE_BATCH_SIZE)
    with db() as conn:
        screening_runs.settle_drained_runs(conn, ASSESSMENT_INPUT_RETIRE_BATCH_SIZE)
        assessment_inputs_retired = retire_assessment_inputs(conn)
        backlog = conn.execute("""SELECT count(*) AS queued_runs,
            (SELECT count(*) FROM assessments WHERE state='queued') AS queued_assessments,
            (SELECT max(finished_at) FROM runs WHERE kind='search' AND state='complete') AS last_successful_search_at,
            EXTRACT(EPOCH FROM now()-min(created_at))*1000 AS oldest_run_ms
            FROM runs WHERE state='queued'
        """).fetchone()
    last_success = backlog["last_successful_search_at"]
    event("worker_heartbeat", queued_runs=backlog["queued_runs"], queued_assessments=backlog["queued_assessments"],
          last_successful_search_at=last_success.isoformat() if last_success else None,
          queue_age_ms=round(backlog["oldest_run_ms"]) if backlog["oldest_run_ms"] is not None else None,
          assessment_inputs_retired=assessment_inputs_retired, workday_page_rechecks=workday_page_rechecks)


def queue_policy_rechecks():
    """Queue one rescreen in each account that shows a result decided under an earlier policy. Policies change only
    with a deploy, so each worker checks once when it starts. A blocked account's rescreen waits until it is unblocked."""
    with db(control=True) as conn:
        workspaces = [row["id"] for row in conn.execute(
            "SELECT id FROM rolewatch_control.workspaces WHERE id<>%s", (INDEX_WORKSPACE_ID,))]
    # A save holding the profile lock must not hold up the worker's start: its account is tried again after the rest.
    for _ in range(2):
        skipped = []
        for workspace_id in workspaces:
            try:
                with bind_workspace(workspace_id), context(workspace_id=str(workspace_id)), db() as conn:
                    conn.execute("SET LOCAL lock_timeout = '100ms'")
                    screening_runs.queue_policy_recheck(conn)
            except LockNotAvailable:
                skipped.append(workspace_id)
        workspaces = skipped
    for workspace_id in workspaces:
        event("policy_recheck_skipped", level="warn", workspace_id=str(workspace_id))


def maintenance_tick_period() -> int:
    # Align polling with wall-clock boundaries so a new slot gets the first look.
    return int(datetime.now(UTC).timestamp()) // SCHEDULE_CHECK_SECONDS


def queue_refresh_match(refreshed_at) -> bool:
    """Queue this account's search for the index refresh at `refreshed_at`."""
    with db() as conn:
        # One locked workspace must not delay the other accounts' searches.
        conn.execute("SET LOCAL lock_timeout = '100ms'")
        run_id = screening_runs.queue_match(conn, refreshed_at=refreshed_at)
        if run_id is None:
            return False
        screening_runs.retry_failed_rescreen(conn)
    event("run_queued", run_id=str(run_id), kind="search", outcome="index_refresh",
          queue_age_ms=round((datetime.now(UTC) - refreshed_at).total_seconds() * 1000))
    return True


def maintenance_tick():
    with db(control=True) as conn:
        recovered = screening_runs.requeue_expired_runs(conn)
        interrupted = conn.execute("""
            SELECT DISTINCT workspace_id FROM assessments
            WHERE state='running' AND lease_expires_at<=statement_timestamp()
        """).fetchall()
        # Every index refresh matches each active account once, as soon as the refresh ends.
        refresh = index_store.latest_crawl(conn)
        due = refresh_due_workspaces(conn, refresh["finished_at"]) if refresh else []

    for run in recovered:
        event("worker_recovered", workspace_id=str(run["workspace_id"]), run_id=str(run["id"]), recovered_runs=1)

    for workspace_id in due:
        try:
            with bind_workspace(workspace_id), context(workspace_id=str(workspace_id)):
                queue_refresh_match(refresh["finished_at"])
        except LockNotAvailable:
            continue

    for row in interrupted:
        workspace_id = row["workspace_id"]
        with bind_workspace(workspace_id), context(workspace_id=str(workspace_id)):
            with db() as conn:
                count = screening_runs.requeue_expired_assessments(conn)
            if count:
                event("worker_recovered", recovered_assessments=count)

    with db(control=True) as conn:
        # A reply no re-screen used for a month belongs to a profile or posting that has moved on. Blocked workspaces
        # get no maintenance, so expiry runs for every workspace here.
        conn.execute("DELETE FROM screening_replies WHERE used_at < now() - interval '30 days'")
        conn.execute("""DELETE FROM rolewatch_control.guest_previews
                        WHERE created_at < now() - interval '1 day'
                          AND (match_lease_expires_at IS NULL OR match_lease_expires_at <= now())""")
        heartbeats = conn.execute("""
            WITH due AS (
                SELECT id FROM rolewatch_control.workspaces WHERE blocked_at IS NULL AND id<>%s
                AND (last_worker_heartbeat_at IS NULL OR last_worker_heartbeat_at<=now()-interval '30 seconds')
                FOR NO KEY UPDATE SKIP LOCKED
            )
            UPDATE rolewatch_control.workspaces w SET last_worker_heartbeat_at=clock_timestamp()
            FROM due WHERE w.id=due.id RETURNING w.id
        """, (INDEX_WORKSPACE_ID,)).fetchall()
    for row in heartbeats:
        with bind_workspace(row["id"]), context(workspace_id=str(row["id"])):
            maintain_workspace()

    try:
        stops.publish_ranking_failures()
    except DatabaseError:
        event("stop_alert_publish_failed", level="warn", reason="database_error")


def run_claimed(run, submit_watch=None):
    with (bind_workspace(run["workspace_id"]), bind_run_claim(run["claim_id"]),
          bind_provider_claim_check(partial(check_run_cancelled, run_id=run["id"], lock=True)),
          background_work(run["background"]),
          context(workspace_id=str(run["workspace_id"]), run_id=str(run["id"]))):
        event("run_claimed", kind=run["kind"],
              queue_age_ms=max(0, round((datetime.now(UTC) - run["created_at"]).total_seconds() * 1000)))
        if run["first_claim"] and run["scheduled_for"] is not None:
            waited = run["collection_started_at"] - run["scheduled_for"]
            if waited >= timedelta(minutes=1):
                event("scheduled_run_delayed", level="warn", kind=run["kind"],
                      queue_age_ms=round(waited.total_seconds() * 1000))
        try:
            with db() as conn:
                check_run_cancelled(conn, run["id"])
            with stage("run", kind=run["kind"]):
                process_run(run, submit_watch)
        except CancelledError:
            pass
        except WorkspaceBlocked:
            with db() as conn:
                screening_runs.requeue_claimed_run(conn, run)
        except Exception as exc:
            event("run_failed", level="warn", reason=failure_reason(exc))
            try:
                with db() as conn:
                    screening_runs.mark_run_failed(conn, run["id"])
            except CancelledError:
                pass
            except WorkspaceBlocked:
                with db() as conn:
                    screening_runs.requeue_claimed_run(conn, run)
        finally:
            if worker_stopping():
                with db() as conn:
                    screening_runs.requeue_claimed_run(conn, run)


def deliver_invite_request_email(admin: str):
    try:
        with db(control=True) as conn:
            request = conn.execute(f"""
                WITH due AS (
                    SELECT r.email,a.email AS admin_email FROM rolewatch_control.invite_requests r
                    JOIN rolewatch_control.workspaces a
                      ON a.auth_subject=%s AND a.blocked_at IS NULL AND a.email IS NOT NULL
                    WHERE r.notification_due_at<=now() AND {PENDING_INVITE_REQUEST}
                      AND (r.notification_retry_at IS NULL OR r.notification_retry_at<=now())
                    ORDER BY r.notification_due_at,r.email LIMIT 1 FOR UPDATE OF r SKIP LOCKED
                )
                UPDATE rolewatch_control.invite_requests r
                SET notification_retry_at=clock_timestamp()+interval '5 minutes'
                FROM due WHERE r.email=due.email
                RETURNING r.email,due.admin_email,r.notification_retry_at
            """, (admin,)).fetchone()
        # On a retry Resend receives the same idempotency key, including after a worker interruption.
        if request and send_invite_request_email(request["admin_email"], request["email"]):
            with db(control=True) as conn:
                conn.execute("""
                    UPDATE rolewatch_control.invite_requests SET notification_due_at=NULL,notification_retry_at=NULL
                    WHERE email=%s AND notification_retry_at=%s
                """, (request["email"], request["notification_retry_at"]))
    except DatabaseError:
        event("invite_request_email_failed", level="warn", reason="database_error")


def deliver_first_matches_email():
    try:
        with db(control=True) as conn:
            due = conn.execute("""
                WITH due AS (
                    SELECT id FROM rolewatch_control.workspaces
                    WHERE first_matches_email_due_at<=now() AND first_matches_emailed_at IS NULL
                      AND blocked_at IS NULL AND email IS NOT NULL
                      AND (first_matches_email_retry_at IS NULL OR first_matches_email_retry_at<=now())
                    ORDER BY first_matches_email_due_at,id LIMIT 1 FOR UPDATE SKIP LOCKED
                )
                UPDATE rolewatch_control.workspaces w
                SET first_matches_email_retry_at=clock_timestamp()+interval '5 minutes'
                FROM due WHERE w.id=due.id
                RETURNING w.id,w.email,w.locale,w.first_matches_email_retry_at
            """).fetchone()
        # A retry sends the same idempotency key, so Resend delivers the email once.
        if due and send_first_matches_email(due["email"], due["locale"]):
            with db(control=True) as conn:
                conn.execute("""
                    UPDATE rolewatch_control.workspaces
                    SET first_matches_email_due_at=NULL,first_matches_email_retry_at=NULL,
                        first_matches_emailed_at=clock_timestamp()
                    WHERE id=%s AND first_matches_email_retry_at=%s
                """, (due["id"], due["first_matches_email_retry_at"]))
    except DatabaseError:
        event("first_matches_email_failed", level="warn", reason="database_error")


def deliver_emails(admin):
    if admin:
        deliver_invite_request_email(admin)
        try:
            stops.deliver_alerts(admin)
        except DatabaseError:
            event("stop_alert_email_failed", level="warn", reason="database_error")
    deliver_first_matches_email()


@contextmanager
def lease_heartbeat(worker_id):
    """Renew this worker's leases on a thread and connection of their own, so a busy loop, a heavy read or a pool the
    work has used up never lets them lapse."""
    stopped = Event()

    def beat():
        with connection_pool(max_size=1, conninfo=current_conninfo()) as own, bind_connection_pool(own):
            while not stopped.wait(SCHEDULE_CHECK_SECONDS):
                try:
                    with db(control=True) as conn:
                        screening_runs.renew_leases(conn, worker_id)
                        index_store.renew_crawl_lease(conn, worker_id)
                except Exception as exc:  # noqa: BLE001 - one failed renewal must never end the heartbeat
                    event("lease_renewal_failed", level="warn", reason=failure_reason(exc))

    thread = Thread(target=copy_context().run, args=(beat,), name="lease-heartbeat", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join()


def worker_loop(worker_id, runs, assessments, admin, send_emails, watch_pool=None, *, stop_work):  # noqa: C901
    active_runs = set()
    active_assessments = set()
    watched_refreshes = set()

    def submit_watch(run):
        future = watch_pool.submit(copy_context().run, index_crawl.refresh_watched, run)
        watched_refreshes.add(future)
        future.add_done_callback(watched_refreshes.discard)
        return future

    maintenance = email_delivery = final_attempt = draining_since = None
    intervals = periodic_jobs()
    next_check = dict.fromkeys(intervals, 0)
    periodic = {}
    hourly = dict.fromkeys(HOURLY_JOBS, (None, None))
    crawls = dict.fromkeys(index_store.crawl_scopes())
    facts = board_facts_refresh = None
    last_tick = last_facts_poll = last_reads_selection = None
    while True:
        if worker_draining():
            # Start nothing new. Crawls end their reads in flight, save them and stop, and the next worker resumes.
            draining_since = draining_since or monotonic()
            crawl_futures = {crawl for crawl in crawls.values() if crawl is not None}
            crawls_saved = not watched_refreshes and all(crawl.done() for crawl in crawl_futures)
            active = active_runs | active_assessments | crawl_futures
            if crawls_saved:
                stop_work()
            if crawls_saved and all(future.done() for future in active):
                try:
                    for future in active:
                        future.result()
                except Exception as exc:
                    event("worker_drained", level="error", outcome="failed", reason=failure_reason(exc))
                    raise
                event("worker_drained", outcome="saved")
                return
            if monotonic() - draining_since >= DRAIN_SECONDS:
                event("worker_drained", outcome="timed_out")
                return
            sleep(1)
            continue
        for active in (active_runs, active_assessments):
            for future in tuple(active):
                if future.done():
                    future.result()
                    active.remove(future)

        if maintenance is not None and maintenance.done():
            maintenance.result()
            maintenance = None
        period = maintenance_tick_period()
        if period != last_tick:
            if maintenance is None:
                maintenance = runs.submit(copy_context().run, maintenance_tick)
            if board_facts_refresh is None or board_facts_refresh.done():
                if board_facts_refresh is not None and (refreshed := board_facts_refresh.result()):
                    event("index_board_facts_refreshed", seen=refreshed)
                board_facts_refresh = runs.submit(copy_context().run, index_store.refresh_board_facts)
            # Each scope reads in a run of its own, so slow sites and Workday never hold up the other boards.
            for scope, crawl in crawls.items():
                if crawl is None or crawl.done():
                    if crawl is not None:
                        crawl.result()
                    crawls[scope] = runs.submit(copy_context().run, index_crawl.crawl_tick, worker_id, scope)
            hour = period * SCHEDULE_CHECK_SECONDS // SECONDS_PER_HOUR
            facts_poll = period * SCHEDULE_CHECK_SECONDS // FACTS_POLL_SECONDS
            # The facts pass runs on its own schedule, not after crawls, which take many hours. The hourly selection
            # checks new postings' locations with code and picks up a new UTC day's detail budget.
            if facts_poll != last_facts_poll and (facts is None or facts.done()):
                retry_reads = facts is not None and facts.result()
                facts = runs.submit(copy_context().run, index_facts.poll_index_facts,
                                    select=retry_reads or hour != last_reads_selection)
                last_facts_poll, last_reads_selection = facts_poll, hour
            # Embeddings and dedup each chain passes while they make progress, then wait for the next UTC hour.
            for job, (future, last_hour) in hourly.items():
                if future is not None and not future.done():
                    continue
                progressed = future is not None and future.result()
                if progressed or hour != last_hour:
                    hourly[job] = runs.submit(copy_context().run, job), hour
                elif future is not None:
                    hourly[job] = None, last_hour
            now = monotonic()
            for job, interval in intervals.items():
                if job in periodic:
                    if not periodic[job].done():
                        continue
                    periodic.pop(job).result()
                if now >= next_check[job]:
                    periodic[job] = runs.submit(copy_context().run, job)
                    next_check[job] = now + interval
            last_tick = period
        if send_emails and (email_delivery is None or email_delivery.done()):
            if email_delivery is not None:
                email_delivery.result()
            email_delivery = runs.submit(copy_context().run, deliver_emails, admin)

        for _ in range(CONCURRENT_RUNS - len(active_runs)):
            with db(control=True) as conn:
                run = screening_runs.claim_run(conn, worker_id)
            if not run:
                break
            active_runs.add(runs.submit(copy_context().run, run_claimed, run, submit_watch if watch_pool else None))

        # Refill free slots as calls finish, except while isolating a final attempt.
        slots = screening_runs.CONCURRENT_ASSESSMENTS - len(active_assessments)
        if slots and final_attempt not in active_assessments:
            with db(control=True) as conn:
                tasks = screening_runs.claim_assessments(conn, worker_id, slots)
            for task in tasks:
                with (bind_workspace(task["workspace_id"]), context(workspace_id=str(task["workspace_id"])),
                      background_work(task["background"])):
                    future = assessments.submit(copy_context().run, assess, task, SCREENING_GRAPH)
                active_assessments.add(future)
                if task["attempt"] == screening_runs.MAX_ATTEMPTS:
                    final_attempt = future
        sleep(1)


GC_PAUSE_LOG_SECONDS = 1
# A third of a run lease (screening_runs.LEASE_DURATION), which a paused heartbeat cannot renew.
GC_PAUSE_LIMIT_SECONDS = 10
MEMORY_REPORT_SECONDS = 600


class _Mallinfo(ctypes.Structure):
    _fields_ = [(name, ctypes.c_size_t) for name in ("arena", "ordblks", "smblks", "hblks", "hblkhd", "usmblks",
                                                     "fsmblks", "uordblks", "fordblks", "keepcost")]


def memory_report(collected=None, kinds=None):
    """Log the worker's resident memory beside what the C allocator has in use, holds free and has mapped.

    Free memory the allocator keeps across its per-thread arenas counts as resident although no object uses it, so
    a large free figure means fragmentation and a large used one means live objects. Only Linux with glibc, the
    hosted image, supplies the figures, so a local macOS worker logs nothing."""
    if sys.platform != "linux":
        return
    mallinfo = ctypes.CDLL(None).mallinfo2
    mallinfo.restype = _Mallinfo
    heap = mallinfo()
    event("worker_memory", rss_mb=int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") >> 20,
          malloc_used_mb=heap.uordblks >> 20, malloc_free_mb=heap.fordblks >> 20, malloc_mapped_mb=heap.hblkhd >> 20,
          python_blocks=sys.getallocatedblocks(), threads=threading.active_count(), collected=collected, kinds=kinds)


def collect_garbage():
    """Run a full collection and log memory on both sides of it, so the second line shows what it freed and the
    commonest kinds of object among them, which point at the code that builds the cycles. Returns the seconds it
    stopped every thread for.

    Objects in reference cycles that outlive the young generations are freed by nothing else in this worker."""
    memory_report()
    started = monotonic()
    # Saved instead of freed, so they can be counted; clearing the list and a second collection free them.
    gc.set_debug(gc.DEBUG_SAVEALL)
    try:
        gc.collect()
    finally:
        gc.set_debug(0)
    paused = monotonic() - started
    kinds = Counter(f"frame:{item.f_code.co_qualname}" if isinstance(item, FrameType)
                    else f"{type(item).__module__}.{type(item).__qualname__}" for item in gc.garbage)
    if kinds:
        started = monotonic()
        gc.garbage.clear()
        gc.collect()
        paused += monotonic() - started
    memory_report(collected=kinds.total(), kinds=" ".join(f"{kind}={count}" for kind, count in kinds.most_common(15)) or None)
    return paused


@contextmanager
def worker_garbage_collection():
    """Own this worker's garbage collection for its lifetime: keep the collector from starting full collections,
    run them on a schedule instead, and log long pauses.

    Full collections of large boards have paused every thread long enough for run leases to expire, and they came as
    often as the oldest generation grew. Reference counting frees the acyclic posting trees, and collect_garbage()
    every few minutes frees the cycles it cannot. Once a scheduled collection pauses the worker too long, only the
    memory report goes on."""
    previous_thresholds = gc.get_threshold()
    started = None
    stopped = Event()

    def log_pause(phase, info):
        nonlocal started
        if phase == "start":
            started = monotonic()
        elif started is not None and (paused := monotonic() - started) >= GC_PAUSE_LOG_SECONDS:
            event("gc_pause", level="warn", generation=info["generation"], seconds=round(paused, 1))

    def collect():
        collecting = True
        while not stopped.wait(MEMORY_REPORT_SECONDS):
            if not collecting:
                memory_report()
            elif (paused := collect_garbage()) > GC_PAUSE_LIMIT_SECONDS:
                # A heap the collection does not shrink only makes each pause longer, up to the run leases' length.
                collecting = False
                event("gc_collections_stopped", level="warn", seconds=round(paused, 1))

    thread = Thread(target=collect, name="garbage-collection", daemon=True)
    gc.callbacks.append(log_pause)
    try:
        gc.set_threshold(700, 10, 1_000_000)
        thread.start()
        yield
    finally:
        stopped.set()
        thread.join()
        gc.callbacks.remove(log_pause)
        gc.set_threshold(*previous_thresholds)


@worker_garbage_collection()
def main():
    if not model_configured():
        raise SystemExit("Set OPENAI_API_KEY to start the Rolewatch worker.")
    source_discovery_daily_usd()
    extractor_writer_daily_usd()
    workday_feed_enabled()
    web_bot_auth.signing_key()
    index_cascade.candidate_limit()
    index_cascade.title_triage_enabled()
    index_store.crawl_scopes()
    local = not pilot_enabled()
    validate_pilot_limits()
    logging.basicConfig(level=logging.WARNING)
    require_database_schema(local=local, wait_seconds=0 if local else SCHEMA_WAIT_SECONDS)
    if not local and not (email_configured() and admin_subject()):
        raise SystemExit("Set RESEND_API_KEY, ROLEWATCH_INVITE_FROM_EMAIL, ROLEWATCH_AUTH_CALLBACK_URL and "
                         "ROLEWATCH_ADMIN_SUBJECT on the hosted worker, which emails the admin about stops.")
    index_store.activate_board_facts_reader()
    send_emails = bool(os.getenv("RESEND_API_KEY", "").strip())
    # Recording outlives the loop, so the failure that ends the worker is a stop too.
    with stops.recording():
        try:
            with (worker_slot() as slot, connection_pool(max_size=WORKER_POOL_SIZE - CONCURRENT_RUNS) as connections,
                  bind_connection_pool(connections),
                  ThreadPoolExecutor(max_workers=screening_runs.CONCURRENT_ASSESSMENTS) as assessments,
                  ThreadPoolExecutor(max_workers=CONCURRENT_RUNS + BACKGROUND_TASKS) as runs,
                  ThreadPoolExecutor(max_workers=CONCURRENT_RUNS) as watch_pool,
                  stop_worker_work_on_exit() as stop_work):
                if not slot:
                    return
                worker_id = uuid4()
                queue_policy_rechecks()
                with lease_heartbeat(worker_id):
                    worker_loop(worker_id, runs, assessments, admin_subject(), send_emails, watch_pool,
                                stop_work=stop_work)
        except Exception as exc:
            event("worker_pass_failed", level="error", reason=failure_reason(exc))
            raise


if __name__ == "__main__":
    # A deploy sends SIGTERM, then SIGKILL once the draining time passes, so the worker saves what it can first.
    signal.signal(signal.SIGTERM, drain_worker)
    main()
