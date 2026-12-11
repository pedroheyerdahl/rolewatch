"""Dispatch index-refresh searches, collection, and assessment across workspaces."""
import gc
import logging
import os
import signal
from collections import defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from contextvars import copy_context
from datetime import datetime, timedelta, UTC
from functools import partial
from threading import Event, Thread
from time import monotonic, sleep
from heapq import nsmallest
from itertools import batched
from uuid import uuid4

from openai import APIError
from psycopg import Error as DatabaseError
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from . import (closure_audit, employer, graph, index_cascade, index_crawl, index_dedup, index_harvest, index_match,
               index_retention, index_store, read_reuse, screening_runs, source_discovery, stops, workday_feed)
from .boards import ats_lead, is_jobgether_repost_board, posting_key, url_identity_key
from .collector import PartialBoardRead, collect, collect_boards, enrich_greenhouse_pay
from .config import (INDEX_WORKSPACE_ID, RESULT_SALT, admin_subject, extractor_writer_daily_usd, index_facts_daily_usd,
                     model_configured, pilot_enabled, source_discovery_daily_usd, validate_pilot_limits,
                     workday_feed_enabled)
from .criteria import criteria_from, stage_brief
from .graph import FactStore, ScreeningAttempt, build_graph, screening_call_guard, triage_titles
from .invitation_email import email_configured, send_first_matches_email, send_invite_request_email
from .paid_usage import PaidUsageLimit, bind_provider_claim_check, system_work
from .queues import AUTOMATED, CANONICAL_JOB, INBOX_ASSESSMENT, LOCATION_SCOPE, NOT_BLOCKED, OPEN, SCREENING_INPUT
from .store import (APPLICATION_STAGES, PENDING_INVITE_REQUEST, POLICY, WorkspaceBlocked, bind_connection_pool, bind_run_claim, bind_workspace,
                    check_run_cancelled, claim_posting_facts, connection_pool, current_conninfo, db, digest, drain_worker,
                    ingest_posting, lock_board_for_write, profile_data,
                    record_absences, record_presence, record_requisition_absences, remember_identities,
                    require_database_schema,
                    save_employer_pages, save_posting_facts, saved_employer_pages, saved_posting_facts,
                    refresh_due_workspaces, stop_worker_work_on_exit, worker_slot, version_posting, worker_draining)
from .telemetry import ERROR_DETAIL_LIMIT, OPENAI_QUOTA_ERROR, context, event, failure_reason, source_failure_category, stage

CONCURRENT_RUNS = 6
# Maintenance, email delivery, a crawl per scope, the Workday file, the harvest, source discovery, the closure audit,
# the embedding pass, the dedup pass and the two facts jobs.
BACKGROUND_TASKS = 10 + len(index_store.CRAWL_SCOPES)
# Each background task holds a connection, plus one spare. A run saves its matches holding the index's openings and
# its workspace at once, and each assessment holds its fact-read claim's connection while a cold read borrows a second,
# so both count twice. Add the boards and slow sites crawls' writers and known-posting reads (index_crawl), the Workday
# file's writers and the board facts refresh, and the pages the embedding pass saves at once. The lease heartbeat
# has a connection of its own.
WORKER_POOL_SIZE = (2 * CONCURRENT_RUNS + BACKGROUND_TASKS + 1 + 2 * index_crawl.INDEX_WRITERS
                    + 2 * screening_runs.CONCURRENT_ASSESSMENTS + index_match.EMBEDDING_CONCURRENCY)
# How long a worker asked to stop, as a deploy replaces it, waits for its crawls to save their reads in flight. The
# platform's draining time (RAILWAY_DEPLOYMENT_DRAINING_SECONDS) must be longer.
DRAIN_SECONDS = 90
SCHEDULE_CHECK_SECONDS = 5
FACTS_POLL_SECONDS = 60
READS_SELECTION_SECONDS = 3600
# On Railway the worker starts beside the API's pre-deploy migration, which has a 120 second timeout.
SCHEMA_WAIT_SECONDS = 180
ASSESSMENT_INPUT_RETIRE_BATCH_SIZE = 250
TITLE_TRIAGE_BATCH = 0
GREENHOUSE_PAY_DETAILS_PER_RUN = 5
BOARD_WRITE_BATCH_SIZE = 25
SCREENING_GRAPH = build_graph()


def board_title_filter(source, brief):
    if type(TITLE_TRIAGE_BATCH) is not int or TITLE_TRIAGE_BATCH < 0:
        raise ValueError("TITLE_TRIAGE_BATCH must be a nonnegative integer")
    context_key = digest([RESULT_SALT, graph.TITLE_TRIAGE_PROMPT, brief])
    saved = source["title_triage"] or {}
    decisions = dict(saved["titles"]) if saved.get("context") == context_key else {}
    attempted = False
    failed_titles = set()

    def titles_to_skip(titles, *, complete=True):
        nonlocal attempted
        titles = set(filter(None, titles))
        pending = sorted(titles - decisions.keys())
        if pending and not attempted:
            attempted = True
            usage = {"model_calls": 0, "input_tokens": 0, "output_tokens": 0, "failed_batches": 0}
            source["title_triage_usage"] = usage
            for batch in batched(pending, TITLE_TRIAGE_BATCH or len(pending)):
                try:
                    excluded, batch_usage = triage_titles(batch, brief)
                except PaidUsageLimit as error:
                    source["triage_deferred"] = error.reason
                    break
                except (APIError, ValueError, TimeoutError) as error:
                    if isinstance(error, (APIError, TimeoutError)):
                        usage["model_calls"] += 1
                    reason = failure_reason(error)
                else:
                    for field, amount in batch_usage.items():
                        usage[field] += amount
                    if excluded is not None:
                        decisions.update({title: title in excluded for title in batch})
                        source["title_triage"] = {"context": context_key, "titles": decisions}
                        continue
                    reason = "validation_error"
                usage["failed_batches"] += 1
                failed_titles.update(batch)
                event("title_triage_unavailable", level="warn", reason=reason)
                if reason == OPENAI_QUOTA_ERROR:
                    source["triage_billing_blocked"] = True
                    break
        if complete:
            active = {title: decisions[title] for title in titles & decisions.keys()}
            source["title_triage"] = {"context": context_key, "titles": active} if active else None
        skipped = {title for title in titles if decisions.get(title)}
        if source.get("triage_deferred"):
            skipped.update(titles - decisions.keys() - failed_titles)
        return skipped

    return titles_to_skip


def save_board_step(conn, run_id, source, step):
    if "title_triage_usage" in source:
        step["payload"] = {"title_triage_usage": source["title_triage_usage"]}
    screening_runs.save_run_step(conn, run_id, **step)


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
            if not screening_runs.reserve_greenhouse_pay_read(conn, run_id, GREENHOUSE_PAY_DETAILS_PER_RUN):
                break
        try:
            enriched[posting["key"]] = enrich_greenhouse_pay(source, posting)
        except (OSError, ValueError) as error:
            reason = failure_reason(error)
            event("greenhouse_pay_unavailable", level="warn", reason=reason)
            if reason == "rate_limited":
                break
    return [enriched.get(posting["key"], posting) for posting in postings]


def source_run(run, *, tracked_board_keys=None):  # noqa: C901
    def check_cancelled():
        with db() as conn:
            check_run_cancelled(conn, run["id"])

    known = defaultdict(list)
    workday_keys = defaultdict(set, tracked_board_keys or {})
    workday_urls = defaultdict(list)
    with db() as conn:
        criteria = criteria_from(profile_data(conn))
        sources = conn.execute("SELECT * FROM sources WHERE watched ORDER BY name").fetchall()
        for row in conn.execute("""SELECT s.id,s.kind,j.url,j.status,j.identity_keys,j.posting->>'key' AS key
            FROM sources s
            JOIN job_sources p ON p.source_id=s.id
            JOIN jobs j ON j.id=p.job_id
            WHERE s.watched AND s.kind IN ('workday','smartrecruiters') AND j.duplicate_of IS NULL
              AND (j.status='Not applied yet' AND p.on_board
                   -- An application's saved page decides its status even before a sighting links it.
                   OR s.kind='workday' AND (p.on_board OR j.status=ANY(%s)))""", (list(APPLICATION_STAGES),)):
            if row["status"] == "Not applied yet":
                known[row["id"]].append(row["url"])
            if row["kind"] == "workday":
                workday_urls[row["id"]].append(row["url"])
                workday_keys[row["id"]].add(row["key"])
                workday_keys[row["id"]].update(key.removeprefix("ats:") for key in row["identity_keys"] or ()
                                               if key.startswith("ats:workday:"))

        finished = {row["step_id"] for row in conn.execute(
            "SELECT step_id FROM run_steps WHERE run_id=%s", (run["id"],))}
    brief = {field: sorted(values, key=str.casefold) for field, values in stage_brief(criteria, "title_triage").items()}
    filters = {}
    checks = []
    saved_triage = {source['id']: source['title_triage'] for source in sources}
    for source in sources:
        source_id = source["id"]
        if source_id in finished or is_jobgether_repost_board(source["url"]):
            continue
        options = {"known_urls": known[source_id]} if known[source_id] else {}
        if workday_urls[source_id]:
            options["saved_urls"] = workday_urls[source_id]
        if brief["titles"] or brief["skills"]:
            filters[source_id] = board_title_filter(source, brief)
            if source["kind"] == "workday":
                options.update(skip_titles=filters[source_id], known_keys=workday_keys[source_id])
        checks.append((source, options))
    for source, duration_ms, postings, failure in collect_boards(checks, collect, check_cancelled=check_cancelled):
        check_cancelled()
        step = {"step_id": source["id"], "name": source["name"], "state": "ok", "seen": 0, "error": None}
        reason = None
        try:
            if failure is not None:
                if not postings and not isinstance(failure, PartialBoardRead):
                    raise failure
                step.update(state="partial", error=str(failure)[:ERROR_DETAIL_LIMIT],
                               category=source_failure_category(failure_reason(failure)))
            step["seen"] = len(postings)
            title_filter = filters.get(source["id"])
            complete = failure is None
            skipped = (title_filter((posting["title"] for posting in postings), complete=complete)
                       if title_filter and source["kind"] != "workday" else set())
            if source["kind"] == "greenhouse" and postings:
                postings = enrich_board_pay(run["id"], source, postings, skipped)
            triage_issue = OPENAI_QUOTA_ERROR if source.get("triage_billing_blocked") else source.get("triage_deferred")
            if triage_issue:
                if failure is None:
                    step.update(state="partial", category=triage_issue)
                else:
                    step["triage_issue"] = triage_issue
            seen_ids = []
            listed_urls = {posting["url"] for posting in postings} if complete else None
            board_active = True
            for offset in range(0, len(postings), BOARD_WRITE_BATCH_SIZE):
                with db() as conn:
                    if not lock_board_for_write(conn, run["id"], source["id"]):
                        board_active = False
                        break
                    profile = profile_data(conn, lock=True)
                    batch_ids = []
                    new = 0
                    for posting in postings[offset:offset + BOARD_WRITE_BATCH_SIZE]:
                        job_id, queued, _ = ingest_posting(
                            conn, posting, profile, run["id"], listed_urls=listed_urls,
                            allow_new=posting["title"] not in skipped,
                        )
                        new += queued
                        if job_id:
                            batch_ids.append(job_id)
                    # Make each committed posting visible to a preference change before the next batch.
                    record_presence(conn, source["id"], batch_ids)
                    screening_runs.record_run_progress(conn, run["id"], new_versions=new, inbox_changed=bool(batch_ids))
                    seen_ids.extend(batch_ids)
            if not board_active:
                continue
            with db() as conn:
                if not lock_board_for_write(conn, run["id"], source["id"]):
                    continue
                if source["title_triage"] != saved_triage[source["id"]]:
                    conn.execute("UPDATE sources SET title_triage=%s WHERE id=%s",
                                 (Jsonb(source["title_triage"]), source["id"]))
                closed = 0
                if complete:
                    closed = record_absences(conn, source["id"], seen_ids)
                elif isinstance(failure, PartialBoardRead) and failure.closed_requisitions:
                    closed = record_requisition_absences(conn, source, failure.closed_requisitions)
                screening_runs.record_run_progress(conn, run["id"], seen=len(postings), inbox_changed=bool(closed))
                save_board_step(conn, run["id"], source, step)
        except CancelledError:
            raise
        except Exception as exc:
            reason = failure_reason(exc)
            step.update(state="error", seen=0, error=f"{type(exc).__name__}: {str(exc)[:ERROR_DETAIL_LIMIT]}",
                           category=source_failure_category(reason))
            with db() as conn:
                check_run_cancelled(conn, run["id"], lock=True)
                save_board_step(conn, run["id"], source, step)
        event("collection_completed", level="error" if reason else "info", run_id=str(run["id"]), stage="collection",
              reason=reason,
              kind=source.get("kind") if source.get("kind") in {"greenhouse", "lever", "ashby", "workable", "workday", "smartrecruiters"} else "other",
              outcome=step["state"], seen=step["seen"],
              duration_ms=duration_ms)


RESCREEN_BATCH_SIZE = 25


def process_rescreen(run):
    run_id = run["id"]
    # A save may have seen this run as queued just before it was claimed.
    # Take its committed settings, then release the profile lock before touching jobs.
    with db() as conn:
        profile = profile_data(conn, lock=True)
    after = ""
    seen = 0
    while True:
        with db() as conn:
            after, count = screening_runs.prepare_rescreen_batch(conn, run_id, profile, after, RESCREEN_BATCH_SIZE)
            seen += count
            if count < RESCREEN_BATCH_SIZE:
                screening_runs.finish_rescreen(conn, run_id, seen)
                return
            if conn.execute("""SELECT 1 FROM runs WHERE state='queued'
                AND collection_started_at IS NULL AND scheduled_for IS NOT NULL LIMIT 1""").fetchone():
                # On resume, reuse the versions already written by this rescreen.
                screening_runs.requeue_claimed_run(conn, run)
                return


def tracked_application_keys(run_id):
    """Link applications to the watched board of their saved page, so the refresh can confirm when a listing closes.

    Returns each watched board's tracked requisition keys, from the saved link and every requisition the application
    is known by (a replacement can sit on another board), so title triage never skips them. The index tracks every
    other application's opening."""
    with db() as conn:
        check_run_cancelled(conn, run_id, lock=True)
        watched, boards = {}, defaultdict(set)
        for row in conn.execute("SELECT id,kind,url FROM sources WHERE watched"):
            watched[row["url"]] = row["id"]
            # Workday keys name the tenant, not the career site, so sites of one tenant share a prefix.
            boards[posting_key(row["kind"], row["url"], "").casefold()].add(row["id"])
        keys, links = defaultdict(set), set()
        for job in conn.execute("SELECT id,url,identity_keys FROM jobs WHERE duplicate_of IS NULL AND status=ANY(%s)",
                                (list(APPLICATION_STAGES),)).fetchall():
            known = job["identity_keys"] or ()
            tracked = {alias.removeprefix("ats:") for alias in known if alias.startswith("ats:")}
            if lead := ats_lead(job["url"]):
                tracked.add(posting_key(lead[0]["kind"], lead[0]["url"], lead[1]))
                # The saved identity keeps the requisition as the URL writes it; the lead's may be cut for routing.
                if (identity := url_identity_key(job["url"])) and identity not in known:
                    remember_identities(conn, job["id"], [identity])
                    tracked.add(identity.removeprefix("ats:"))
                # Only the saved page's board links the job: the refresh can read that page even when the board
                # lists it by ID alone, so its absence there is a real closure.
                if (source_id := watched.get(lead[0]["url"])) is not None:
                    links.add((job["id"], source_id))
            for key in tracked:
                for board, source_ids in boards.items():
                    if key.casefold().startswith(board):
                        for source_id in source_ids:
                            keys[source_id].add(key)
        if links:
            conn.cursor().executemany("""INSERT INTO job_sources(job_id,source_id,on_board) VALUES (%s,%s,false)
                                         ON CONFLICT (workspace_id,job_id,source_id) DO NOTHING""", sorted(links))
        return keys


def process_run(run):
    if run["kind"] == "rescreen":
        process_rescreen(run)
        return
    with stage("collection"):
        source_run(run, tracked_board_keys=tracked_application_keys(run["id"]))
    with db() as conn:
        matched = conn.execute("SELECT 1 FROM run_steps WHERE run_id=%s AND step_id='index_match' AND state='ok'",
                               (run["id"],)).fetchone()
    try:
        if not matched:  # A resumed run keeps the matching it already committed.
            with stage("index_match"):
                index_cascade.live_run(run, board_title_filter)
    except (APIError, PaidUsageLimit, TimeoutError, index_cascade.ProfileChanged) as error:
        with db() as conn:
            check_run_cancelled(conn, run["id"], lock=True)
            screening_runs.save_run_step(conn, run["id"], "index_match", "Index matching", state="error",
                                         error=failure_reason(error))
    with stage("settle_run"):
        run_id = run["id"]
        # Look up the one current assessment by its key. A flat join can scan the workspace once per job.
        open_assessments = f"""
            FROM jobs j JOIN LATERAL (
                SELECT * FROM assessments a
                WHERE (a.workspace_id,a.version)=(j.workspace_id,j.current_version) AND a.job_id=j.id
                LIMIT 1
            ) a ON true
            WHERE {CANONICAL_JOB} AND {OPEN} AND {NOT_BLOCKED}
        """
        old_policy_match = f"""
            {INBOX_ASSESSMENT} AND {AUTOMATED}
            AND {LOCATION_SCOPE} IS DISTINCT FROM 'excluded' AND a.input->>'policy' IS DISTINCT FROM %s
        """
        with db() as conn:
            check_run_cancelled(conn, run_id, lock=True)
            jobs = conn.execute(f"SELECT j.id {open_assessments} AND a.state='cancelled'").fetchall()
            if run["kind"] == "search":
                jobs.extend(conn.execute(f"""
                    SELECT j.id {open_assessments} AND {old_policy_match}
                    ORDER BY CASE WHEN {SCREENING_INPUT}#>'{{profile,criteria,work_arrangements}}' = '["remote"]'::jsonb
                                       AND (j.posting->>'workplace' IN ('hybrid','onsite')
                                            OR a.result#>>'{{work_location,arrangement}}' IN ('hybrid','onsite'))
                                  THEN 0 ELSE 1 END, j.id
                    LIMIT 100
                """, (POLICY,)).fetchall())
        job_ids = [job["id"] for job in jobs]
        for offset in range(0, len(job_ids), BOARD_WRITE_BATCH_SIZE):
            with db() as conn:
                check_run_cancelled(conn, run_id, lock=True)
                profile = profile_data(conn, lock=True)
                batch = conn.execute(f"""
                    SELECT j.posting {open_assessments} AND j.id=ANY(%s)
                      AND (a.state='cancelled' OR (%s AND {old_policy_match}))
                """, (job_ids[offset:offset + BOARD_WRITE_BATCH_SIZE], run["kind"] == "search", POLICY)).fetchall()
                queued = sum(version_posting(conn, job["posting"], profile, run_id) for job in batch)
                if queued:
                    screening_runs.record_run_progress(conn, run_id, new_versions=queued)
        with db() as conn:
            check_run_cancelled(conn, run_id, lock=True)
            screening_runs.settle_run(conn, run_id, collected=True)


def process_assessment(task, graph, *, attempt):
    output = graph.invoke({"input": task["input"]}, context=attempt)
    with db() as conn:
        screening_runs.record_assessment_result(conn, task, output["result"], issues=output.get("screening_issues", ()))


EMPLOYER_PAGES = employer.PageStore(
    lambda key: saved_employer_pages(key, employer.EMPLOYER_PAGES_DAYS), save_employer_pages,
    lambda key: claim_posting_facts("employer_pages", key))


def assess(task, graph):
    if task["attempts"] < task["attempt"]:
        with db() as conn:
            if not screening_runs.start_final_attempt(conn, task):
                return
    token = screening_call_guard.set(
        partial(screening_runs.reserve_screening_call, task),
    )
    attempt = ScreeningAttempt(final=task["attempt"] == screening_runs.MAX_ATTEMPTS,
                               saved_facts=FactStore(saved_posting_facts, save_posting_facts, claim_posting_facts,
                                                     read_reuse.carry_posting),
                               research=partial(employer.research, pages=EMPLOYER_PAGES))
    try:
        with db() as conn:
            if not screening_runs.prepare_assessment(conn, task):
                return
        with (bind_provider_claim_check(partial(screening_runs.check_assessment_claim, task=task)),
              system_work() if task["run_kind"] == "rescreen" else nullcontext(),
              context(run_id=str(task["run_id"]) if task["run_id"] else None, assessment_id=task["version"]),
              stage("assessment", attempt=task["attempt"])):
            process_assessment(task, graph, attempt=attempt)
    except CancelledError:
        return
    except Exception as exc:
        with db() as conn:
            screening_runs.record_assessment_failure(
                conn, task, exc, issues=attempt.issues, draft_result=attempt.draft_result,
            )
    finally:
        screening_call_guard.reset(token)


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
        UPDATE assessments a SET input=NULL FROM obsolete o WHERE a.version=o.version
    """, (ASSESSMENT_INPUT_RETIRE_BATCH_SIZE,)).rowcount


def maintain_workspace():
    with db() as conn:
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
          assessment_inputs_retired=assessment_inputs_retired)


def schedule_check_period() -> int:
    # Align polling with wall-clock boundaries so a new slot gets the first look.
    return int(datetime.now(UTC).timestamp()) // SCHEDULE_CHECK_SECONDS


def queue_refresh_match(refreshed_at) -> bool:
    """Queue this account's search for the index refresh at `refreshed_at`, and pick its screening up again."""
    with db() as conn:
        # One locked workspace must not delay the other accounts' searches.
        conn.execute("SET LOCAL lock_timeout = '100ms'")
        run_id = screening_runs.queue_match(conn, refreshed_at=refreshed_at)
        if run_id is None:
            return False
        screening_runs.resume_waiting_screening(conn)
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
        screening_runs.release_screening_deferrals(conn)
        # A reply no re-screen used for a month belongs to a profile or posting that has moved on. Blocked workspaces
        # get no maintenance, so expiry runs for every workspace here.
        conn.execute("DELETE FROM screening_replies WHERE used_at < now() - interval '30 days'")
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


def run_claimed(run):
    with (bind_workspace(run["workspace_id"]), bind_run_claim(run["claim_id"]),
          bind_provider_claim_check(partial(check_run_cancelled, run_id=run["id"], lock=True)),
          context(workspace_id=str(run["workspace_id"]), run_id=str(run["id"]))):
        event("run_claimed", kind=run["kind"],
              queue_age_ms=max(0, round((datetime.now(UTC) - run["created_at"]).total_seconds() * 1000)))
        if run["first_claim"] and run["scheduled_for"] is not None:
            waited = run["collection_started_at"] - run["scheduled_for"]
            if waited >= timedelta(minutes=1):
                event("scheduled_run_delayed", level="warn", kind=run["kind"],
                      queue_age_ms=round(waited.total_seconds() * 1000))
        token = screening_call_guard.set(partial(screening_runs.reserve_screening_call, run_id=run["id"]))
        try:
            with db() as conn:
                check_run_cancelled(conn, run["id"])
            with stage("run", kind=run["kind"]):
                process_run(run)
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
            screening_call_guard.reset(token)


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


def worker_loop(worker_id, runs, assessments, admin, send_emails, facts_budget):  # noqa: C901
    active_runs = set()
    active_assessments = set()
    maintenance = email_delivery = workday_file = harvest = closure_audit_run = retention = discovery = final_attempt = draining_since = None
    crawls = dict.fromkeys(index_store.crawl_scopes())
    facts = board_facts_refresh = embedding = dedup = None
    retry_reads, embedded, deduped = False, 0, 0
    last_tick = last_facts_poll = last_reads_selection = last_embedding_hour = last_dedup_hour = None
    while True:
        if worker_draining():
            # Start nothing new. Crawls end their reads in flight, save them and stop, and the next worker resumes.
            draining_since = draining_since or monotonic()
            saved = all(crawl is None or crawl.done() for crawl in crawls.values())
            if saved or monotonic() - draining_since >= DRAIN_SECONDS:
                event("worker_drained", outcome="saved" if saved else "timed_out")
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
        period = schedule_check_period()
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
            facts_poll = period * SCHEDULE_CHECK_SECONDS // FACTS_POLL_SECONDS
            # Reads start on their own schedule, not after crawls, which take many hours. A collected batch chains
            # the next one at once, so the hourly selection mostly picks up a new UTC day's budget and new postings.
            if facts_poll != last_facts_poll and (facts is None or facts.done()):
                if facts is not None:
                    retry_reads = facts.result()
                reads_selection = period * SCHEDULE_CHECK_SECONDS // READS_SELECTION_SECONDS
                facts = runs.submit(copy_context().run, index_crawl.poll_index_facts, facts_budget,
                                    select=retry_reads or reads_selection != last_reads_selection)
                last_facts_poll, last_reads_selection = facts_poll, reads_selection
            # Embeddings fill in on their own schedule too: every hour, and at once again while a pass embedded some.
            embedding_hour = period * SCHEDULE_CHECK_SECONDS // READS_SELECTION_SECONDS
            if embedding is None or embedding.done():
                if embedding is not None:
                    embedded = embedding.result()
                if embedded or embedding_hour != last_embedding_hour:
                    embedding = runs.submit(copy_context().run, index_crawl.embed_tick)
                    last_embedding_hour = embedding_hour
            # Dedup compares new openings on its own schedule too, chaining passes while a backlog remains.
            if dedup is None or dedup.done():
                if dedup is not None:
                    deduped = dedup.result()
                if deduped or embedding_hour != last_dedup_hour:
                    dedup = runs.submit(copy_context().run, index_dedup.dedup_tick)
                    last_dedup_hour = embedding_hour
            if workday_file is None or workday_file.done():
                if workday_file is not None:
                    workday_file.result()
                workday_file = runs.submit(copy_context().run, workday_feed.feed_tick)
            if harvest is None or harvest.done():
                if harvest is not None:
                    harvest.result()
                harvest = runs.submit(copy_context().run, index_harvest.harvest_tick)
            if closure_audit_run is None or closure_audit_run.done():
                if closure_audit_run is not None:
                    closure_audit_run.result()
                closure_audit_run = runs.submit(copy_context().run, closure_audit.audit_tick)
            if retention is None or retention.done():
                if retention is not None:
                    retention.result()
                retention = runs.submit(copy_context().run, index_retention.retention_tick)
            if discovery is None or discovery.done():
                if discovery is not None:
                    discovery.result()
                discovery = runs.submit(copy_context().run, source_discovery.discovery_tick)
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
            active_runs.add(runs.submit(copy_context().run, run_claimed, run))

        # Refill free slots as calls finish, except while isolating a final attempt.
        slots = screening_runs.CONCURRENT_ASSESSMENTS - len(active_assessments)
        if slots and final_attempt not in active_assessments:
            with db(control=True) as conn:
                tasks = screening_runs.claim_assessments(conn, worker_id, slots)
            for task in tasks:
                with bind_workspace(task["workspace_id"]), context(workspace_id=str(task["workspace_id"])):
                    future = assessments.submit(copy_context().run, assess, task, SCREENING_GRAPH)
                active_assessments.add(future)
                if task["attempt"] == screening_runs.MAX_ATTEMPTS:
                    final_attempt = future
        sleep(1)


GC_PAUSE_LOG_SECONDS = 1


@contextmanager
def worker_garbage_collection():
    """Limit full collections during crawls and log long pauses for the lifetime of this worker.

    Full collections of large boards have paused every thread long enough for run leases to expire.
    Reference counting frees the acyclic posting trees, so the oldest generation can be collected rarely.
    """
    previous_thresholds = gc.get_threshold()
    started = None

    def log_pause(phase, info):
        nonlocal started
        if phase == "start":
            started = monotonic()
        elif started is not None and (paused := monotonic() - started) >= GC_PAUSE_LOG_SECONDS:
            event("gc_pause", level="warn", generation=info["generation"], seconds=round(paused, 1))

    gc.callbacks.append(log_pause)
    try:
        gc.set_threshold(700, 10, 1_000_000)
        yield
    finally:
        gc.callbacks.remove(log_pause)
        gc.set_threshold(*previous_thresholds)


@worker_garbage_collection()
def main():
    if not model_configured():
        raise SystemExit("Set OPENAI_API_KEY to start the Rolewatch worker.")
    source_discovery_daily_usd()
    extractor_writer_daily_usd()
    workday_feed_enabled()
    index_cascade.candidate_limit()
    index_cascade.title_triage_enabled()
    index_store.crawl_scopes()
    local = not pilot_enabled()
    if not local:
        validate_pilot_limits()
    facts_budget = index_facts_daily_usd()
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
            with (worker_slot() as slot, connection_pool(max_size=WORKER_POOL_SIZE) as connections,
                  bind_connection_pool(connections),
                  ThreadPoolExecutor(max_workers=screening_runs.CONCURRENT_ASSESSMENTS) as assessments,
                  ThreadPoolExecutor(max_workers=CONCURRENT_RUNS + BACKGROUND_TASKS) as runs,
                  stop_worker_work_on_exit()):
                if not slot:
                    return
                worker_id = uuid4()
                with lease_heartbeat(worker_id):
                    worker_loop(worker_id, runs, assessments, admin_subject(), send_emails, facts_budget)
        except Exception as exc:
            event("worker_pass_failed", level="error", reason=failure_reason(exc))
            raise


if __name__ == "__main__":
    # A deploy sends SIGTERM, then SIGKILL once the draining time passes, so the worker saves what it can first.
    signal.signal(signal.SIGTERM, drain_worker)
    main()
