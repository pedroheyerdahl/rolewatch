"""The single local worker: collects runs and assesses queued posting versions."""
import logging
import os
import time
from collections import defaultdict
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from heapq import nsmallest
from http.client import HTTPException
from itertools import batched
from uuid import UUID

from openai import APIError
from psycopg import Error as DatabaseError
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from . import jev, screening_runs
from .boards import is_jobgether_repost_board
from .collector import PartialBoardRead, collect, collect_boards, enrich_greenhouse_pay
from .config import SEARCH_MODEL, admin_subject, screening_engine, jev_api_key, model_configured, pilot_enabled, validate_pilot_limits
from .criteria import WORK_BRIEF_FIELDS, search_setup_error
from .discovery import discovery_run
from .discovery_leads import prepare_tracked_board_rechecks, verify_board_leads
from .graph import TITLE_TRIAGE_PROMPT, build_graph, screening_call_guard, screening_result, triage_titles
from .invitation_email import send_invite_request_email
from .paid_usage import PaidUsageLimit
from .preferred import search_companies as search_preferred_companies
from .queues import AUTOMATED, CANONICAL_JOB, INBOX_ASSESSMENT, LOCATION_SCOPE, NOT_BLOCKED, OPEN
from .schedule import due_slot, schedule_zone
from .store import (PENDING_INVITE_REQUEST, WorkerOwnershipLost, bind_connection_pool, bind_workspace,
                    check_run_cancelled, connection_pool, db, digest, enqueue_run,
                    ingest_posting, initialize, lock_board_for_write, pilot_control_schema_ready, profile_data,
                    record_absences, record_presence, record_requisition_absences, require_workspace_schema,
                    saved_criteria, screening_policy, screening_profile, search_rule, version_posting, worker_ownership)
from .telemetry import (ERROR_DETAIL_LIMIT, JEV_QUOTA_ERROR, OPENAI_QUOTA_ERROR,
                        context, event, failure_reason, source_failure_category, stage)

CONCURRENT_WORKSPACES = 2
SCHEDULE_CHECK_SECONDS = 5
ASSESSMENT_INPUT_RETIRE_BATCH_SIZE = 250
JEV_SAMPLE_SIZE = 32
GREENHOUSE_PAY_DETAILS_PER_RUN = 5
BOARD_WRITE_BATCH_SIZE = 25
SCREENING_GRAPH = build_graph()


def board_title_filter(source, brief):
    use_jev = screening_engine() == "jev"
    context_key = digest([jev.MODEL, jev.TITLE_INSTRUCTIONS, brief] if use_jev else [SEARCH_MODEL, TITLE_TRIAGE_PROMPT, brief])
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
                if use_jev:
                    key = jev_api_key()
                    for batch in batched(pending, 32):
                        excluded = jev.excluded_titles(jev.title_choices(batch, brief, key))
                        decisions.update({title: title in excluded for title in batch})
                else:
                    excluded = triage_titles(pending, brief)
                    decisions.update({title: title in excluded for title in pending})
            except PaidUsageLimit as error:
                source["triage_deferred"] = error.reason
            except (APIError, ValueError, OSError, HTTPException) as error:
                reason = failure_reason(error)
                if reason in (OPENAI_QUOTA_ERROR, JEV_QUOTA_ERROR):
                    source["triage_billing_blocked"] = reason
                event("title_triage_unavailable", level="warn", reason=reason)
            else:
                if not use_jev and os.getenv("ROLEWATCH_JEV_SHADOW") == "1":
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


def source_run(run, *, tracked_board_keys=None):
    def check_cancelled():
        with db() as conn:
            check_run_cancelled(conn, run["id"])

    known = defaultdict(list)
    workday_keys = defaultdict(set, tracked_board_keys or {})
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
    # Resume finished boards after interruption. Incomplete boards are read again.
    finished = {receipt["id"] for receipt in receipts}
    brief = {key: criteria[key] for key in WORK_BRIEF_FIELDS}
    filters = {}
    checks = []
    saved_triage = {source['id']: source['title_triage'] for source in sources}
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
            triage_issue = source.get("triage_billing_blocked") or source.get("triage_deferred")
            if triage_issue:
                if failure is None:
                    receipt.update(state="partial", category=triage_issue)
                else:
                    receipt["triage_issue"] = triage_issue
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
                screening_runs.record_run_progress(conn, run["id"], receipts=receipts + [receipt],
                                                   seen=len(postings), inbox_changed=bool(closed))
        except CancelledError:
            raise
        except Exception as exc:
            reason = failure_reason(exc)
            receipt.update(state="error", seen=0, error=f"{type(exc).__name__}: {str(exc)[:ERROR_DETAIL_LIMIT]}",
                           category=source_failure_category(reason))
            with db() as conn:
                check_run_cancelled(conn, run["id"], lock=True)
                screening_runs.record_run_progress(conn, run["id"], receipts=receipts + [receipt])
        event("collection_completed", level="error" if reason else "info", run_id=str(run["id"]), stage="collection",
              reason=reason,
              kind=source.get("kind") if source.get("kind") in {"greenhouse", "lever", "ashby", "workable", "workday", "smartrecruiters"} else "other",
              outcome=receipt["state"], seen=receipt["seen"],
              duration_ms=duration_ms)
        receipts.append(receipt)


RESCREEN_BATCH_SIZE = 25


def process_rescreen(run_id):
    # A save may have seen this run as queued just before it was claimed.
    # Take its committed settings, then release the profile lock before touching jobs.
    with db() as conn:
        profile = profile_data(conn, lock=True)
    after = ""
    seen = 0
    last_schedule_check = schedule_check_period()
    while True:
        with db() as conn:
            after, count = screening_runs.prepare_rescreen_batch(conn, run_id, profile, after, RESCREEN_BATCH_SIZE)
            seen += count
            if count < RESCREEN_BATCH_SIZE:
                screening_runs.finish_rescreen(conn, run_id, seen)
                return
        period = schedule_check_period()
        if period != last_schedule_check:
            if check_schedule():
                # Release the worker for a due slot. On resume, existing versions are reused.
                with db() as conn:
                    screening_runs.requeue_rescreen(conn, run_id)
                return
            last_schedule_check = period


def process_run(run):
    if run["kind"] == "rescreen":
        process_rescreen(run["id"])
        return
    with stage("collection"):
        source_run(run, tracked_board_keys=prepare_tracked_board_rechecks(run["id"]))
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
    with stage("settle_run"):
        run_id = run["id"]
        policy = screening_policy()
        open_assessments = f"""
            FROM jobs j JOIN assessments a ON a.job_id=j.id AND a.version=j.current_version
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
                    ORDER BY j.id LIMIT 100
                """, (policy,)).fetchall())
        job_ids = [job["id"] for job in jobs]
        for offset in range(0, len(job_ids), BOARD_WRITE_BATCH_SIZE):
            with db() as conn:
                check_run_cancelled(conn, run_id, lock=True)
                profile = profile_data(conn, lock=True)
                batch = conn.execute(f"""
                    SELECT j.posting {open_assessments} AND j.id=ANY(%s)
                      AND (a.state='cancelled' OR (%s AND {old_policy_match}))
                """, (job_ids[offset:offset + BOARD_WRITE_BATCH_SIZE], run["kind"] == "search", policy)).fetchall()
                queued = sum(version_posting(conn, job["posting"], profile, run_id) for job in batch)
                if queued:
                    screening_runs.record_run_progress(conn, run_id, new_versions=queued)
        with db() as conn:
            check_run_cancelled(conn, run_id, lock=True)
            screening_runs.settle_run(conn, run_id, collected=True)


def process_assessment(task, graph):
    saved = task["input"]
    data = None
    issues = []
    if screening_engine() == "jev":
        prefilter = jev.assess_posting(saved["posting"], saved["profile"], jev_api_key())
        data = prefilter["result"]
        issues.extend(prefilter.get("screening_issues", ()))
        data.setdefault("screening_stage", "assessment")
        data["screening_model"] = jev.MODEL
    # Complete retained openings through the same graph that owns recommendations,
    # profile questions, and first-party eligibility research.
    if data is None or data["outcome"] != "excluded":
        try:
            output = graph.invoke({"input": saved})
        except (PaidUsageLimit, APIError, OSError, HTTPException, ValueError) as error:
            if data is None:
                raise
            reason = error.reason if isinstance(error, PaidUsageLimit) else failure_reason(error)
            issues.append(reason)
            event("screening_completion_unavailable", level="warn", reason=reason)
        else:
            data = screening_result(output)
            data.update({key: output[key] for key in ("profile_facts", "model_calls", "input_tokens", "output_tokens") if key in output})
            issues.extend(output.get("screening_issues", ()))
    with db() as conn:
        screening_runs.record_assessment_result(conn, task, data, issues=issues)


def assess(task, graph):
    if not task["actionable"]:
        with db() as conn:
            screening_runs.supersede_assessment(conn, task)
        return
    if task["attempts"] < task["attempt"]:
        with db() as conn:
            if not screening_runs.start_final_attempt(conn, task):
                return
    recheck_run_id = task["run_id"] if task["recheck"] else None
    token = screening_call_guard.set(
        partial(screening_runs.reserve_screening_call, task["version"], recheck_run_id=recheck_run_id),
    )
    try:
        with context(run_id=str(task["run_id"]) if task["run_id"] else None, assessment_id=task["version"]):
            with stage("assessment", attempt=task["attempt"]):
                if task["input"].get("policy") != screening_policy():
                    with db() as conn:
                        screening_runs.supersede_assessment(conn, task, requeue=True)
                    return
                process_assessment(task, graph)
    except CancelledError:
        return
    except Exception as exc:
        with db() as conn:
            screening_runs.record_assessment_failure(conn, task, exc)
    finally:
        screening_call_guard.reset(token)


def assess_batch(pool, tasks):
    # Assessment threads need their own copy of the selected workspace context.
    pending = [pool.submit(copy_context().run, assess, task, SCREENING_GRAPH) for task in tasks]
    # Recovery must wait for outstanding tasks in this batch to stop writing.
    wait(pending)
    for future in pending:
        future.result()


@dataclass
class WorkerState:
    next_maintenance: float = 0
    retry_at: float = 0
    ready: bool = False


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


def maintain_workspace(state: WorkerState, tick: float):
    if tick < state.next_maintenance:
        return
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
    state.next_maintenance = tick + 30


def schedule_check_period() -> int:
    # Align polling with wall-clock boundaries so a new slot gets the first look.
    return int(datetime.now(timezone.utc).timestamp()) // SCHEDULE_CHECK_SECONDS


def check_schedule(*, hosted=False, now=None) -> bool:
    with db() as conn:
        if hosted:
            # One locked workspace must not delay schedule checks for the others.
            conn.execute("SET LOCAL lock_timeout = '100ms'")
            require_workspace_schema(conn)
        if screening_runs.refresh_scheduled_queue(conn):
            return True

        rule = search_rule(conn)
        checked_at = now if now is not None else datetime.now(timezone.utc)
        slot = due_slot(checked_at, rule) if rule else None
        if slot is None:
            return False

        # Re-read under the same lock used by saves. Ordinary polls leave settings unlocked.
        rule = search_rule(conn, lock=True)
        if rule is None or search_setup_error(saved_criteria(conn)):
            return False
        conn.execute("SELECT pg_advisory_xact_lock(111917)")
        queued_at = now if now is not None else datetime.now(timezone.utc)
        if due_slot(queued_at, rule) != slot:
            return False
        midnight = slot.astimezone(schedule_zone(rule)).replace(hour=0, minute=0, second=0, microsecond=0)
        due = conn.execute("""
            SELECT NOT EXISTS (SELECT FROM runs WHERE kind IN ('live','search')
                AND state IN ('queued','running'))
            AND NOT EXISTS (SELECT FROM runs WHERE kind IN ('live','search')
                AND COALESCE(collection_started_at, created_at) >= %s) AS due,
                EXISTS (SELECT FROM runs WHERE kind='search'
                    AND (state<>'cancelled' OR cancelled_after_collection)
                    AND COALESCE(collection_started_at, created_at) >= %s) AS searched_today
        """, (slot, midnight)).fetchone()
        if not due["due"]:
            return False
        # Public discovery runs once a day. Later slots only refresh the watched boards.
        kind = "live" if due["searched_today"] else "search"
        run_id = enqueue_run(conn, kind, created_at=queued_at, start_deadline=slot + timedelta(minutes=1))
        event("run_queued", run_id=str(run_id), kind=kind, outcome="scheduled",
              queue_age_ms=round((queued_at - slot).total_seconds() * 1000))
        return True


def prepare_workspace(*, hosted=False):
    if not hosted:
        initialize()
    with db() as conn:
        if hosted:
            require_workspace_schema(conn)
        screening_runs.recover_work(conn)


def work_once(pool):
    with db() as conn:
        run, tasks = screening_runs.claim_work(conn)
    token = screening_call_guard.set(screening_runs.reserve_screening_call)
    try:
        if tasks:
            assess_batch(pool, tasks)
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
                        screening_runs.mark_run_failed(conn, run["id"])
    finally:
        screening_call_guard.reset(token)
    return bool(run or tasks)


def workspace_turn(workspace_id: UUID, state: WorkerState, pool, tick: float) -> bool:
    try:
        with bind_workspace(workspace_id), context(workspace_id=str(workspace_id)):
            if not state.ready:
                prepare_workspace(hosted=True)
                state.ready = True
            maintain_workspace(state, tick)
            return work_once(pool)
    except Exception:
        event("worker_pass_failed", level="error", workspace_id=str(workspace_id), reason="workspace_pass_failed")
        state.ready = False
        state.retry_at = tick + 30
        return False


def deliver_invite_request_email(admin: str):
    try:
        # Keep worker ownership fenced until the provider result is committed.
        with db() as conn:
            request = conn.execute(f"""
                SELECT r.email, a.email AS admin_email
                FROM rolewatch_control.invite_requests r
                JOIN rolewatch_control.workspaces a
                  ON a.auth_subject=%s AND a.blocked_at IS NULL AND a.email IS NOT NULL
                WHERE r.notification_due_at <= now() AND {PENDING_INVITE_REQUEST}
                ORDER BY r.notification_due_at, r.email
                LIMIT 1
            """, (admin,)).fetchone()
            if request is None:
                return
            sent = send_invite_request_email(request["admin_email"], request["email"])
            conn.execute("""
                UPDATE rolewatch_control.invite_requests
                SET notification_due_at=CASE WHEN %s THEN NULL ELSE clock_timestamp() + interval '5 minutes' END
                WHERE email=%s
            """, (sent, request["email"]))
    except DatabaseError:
        event("invite_request_email_failed", level="warn", reason="database_error")


class PilotDispatcher:
    def __init__(self, assessments: ThreadPoolExecutor, workspaces: ThreadPoolExecutor):
        self.assessments = assessments
        self.workspaces = workspaces
        self.states: dict[UUID, WorkerState] = {}
        self.active: dict[UUID, Future[bool]] = {}
        self.last: UUID | None = None
        self.control_ready = False
        self.last_schedule_check: int | None = None
        self.scheduled: set[UUID] = set()
        self.invite_email_admin = admin_subject() if os.getenv("RESEND_API_KEY", "").strip() else None
        self.invite_delivery: Future[None] | None = None

    def dispatch(self, tick: float) -> tuple[Future[bool], ...]:
        for workspace_id, future in list(self.active.items()):
            if not future.done():
                continue
            future.result()
            self.active.pop(workspace_id)
        if not self.control_ready:
            with db() as conn:
                if not pilot_control_schema_ready(conn):
                    return tuple(self.active.values())
            self.control_ready = True
        if self.invite_email_admin and (self.invite_delivery is None or self.invite_delivery.done()):
            if self.invite_delivery is not None:
                self.invite_delivery.result()
            self.invite_delivery = self.workspaces.submit(
                copy_context().run, deliver_invite_request_email, self.invite_email_admin,
            )
        period = schedule_check_period()
        check_schedules = period != self.last_schedule_check
        if not check_schedules and len(self.active) >= CONCURRENT_WORKSPACES:
            return tuple(self.active.values())

        with db() as conn:
            workspace_ids = {row["id"] for row in conn.execute("""
                SELECT id
                FROM rolewatch_control.workspaces
                WHERE blocked_at IS NULL
            """)}

        if check_schedules:
            self.scheduled.intersection_update(workspace_ids)
            for workspace_id in workspace_ids:
                try:
                    with bind_workspace(workspace_id), context(workspace_id=str(workspace_id)):
                        if check_schedule(hosted=True):
                            self.scheduled.add(workspace_id)
                        else:
                            self.scheduled.discard(workspace_id)
                except LockNotAvailable:
                    continue
                except WorkerOwnershipLost:
                    raise
                except Exception:
                    event("worker_pass_failed", level="error", workspace_id=str(workspace_id),
                          reason="schedule_check_failed")
            self.last_schedule_check = period

        # Give a due search first use of free capacity, then rotate through workspaces.
        ordered = sorted(workspace_ids, key=lambda item: (
            item not in self.scheduled, self.last is not None and item <= self.last, item,
        ))
        for workspace_id in ordered:
            if len(self.active) >= CONCURRENT_WORKSPACES:
                break
            if workspace_id in self.active:
                continue
            state = self.states.setdefault(workspace_id, WorkerState())
            if tick >= state.retry_at:
                self.active[workspace_id] = self.workspaces.submit(
                    copy_context().run, workspace_turn, workspace_id, state, self.assessments, tick,
                )
                self.scheduled.discard(workspace_id)
                self.last = workspace_id
        return tuple(self.active.values())


def main():
    if not model_configured():
        raise SystemExit("Set OPENAI_API_KEY to start the Rolewatch worker.")
    if screening_engine() == "jev" and not jev_api_key():
        raise SystemExit("Set AI_GATEWAY_API_KEY to start the Rolewatch worker in Jev mode.")
    hosted = pilot_enabled()
    if hosted:
        validate_pilot_limits()
    logging.basicConfig(level=logging.WARNING)
    with ThreadPoolExecutor(max_workers=screening_runs.CONCURRENT_ASSESSMENTS) as pool:
        while True:
            try:
                with (worker_ownership() as ownership,
                      connection_pool() as connections, bind_connection_pool(connections)):
                    if hosted:
                        with ThreadPoolExecutor(max_workers=CONCURRENT_WORKSPACES + 1) as workspaces:
                            dispatcher = PilotDispatcher(pool, workspaces)
                            while True:
                                ownership.execute("SELECT 1")
                                dispatcher.dispatch(time.monotonic())
                                time.sleep(1)
                    else:
                        prepare_workspace()
                        state = WorkerState()
                        last_schedule_check = None
                        while True:
                            tick = time.monotonic()
                            period = schedule_check_period()
                            if period != last_schedule_check:
                                check_schedule()
                                last_schedule_check = period
                            maintain_workspace(state, tick)
                            if not work_once(pool):
                                time.sleep(1)
            except Exception as exc:
                if hosted:
                    raise
                reason = "worker_ownership_lost" if isinstance(exc, WorkerOwnershipLost) else failure_reason(exc)
                event("worker_pass_failed", level="error", reason=reason)
                time.sleep(5)


if __name__ == "__main__":
    main()
