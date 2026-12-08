"""Dispatch scheduled searches, collection, and assessment across workspaces."""
import logging
import os
import time
from collections import defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import nullcontext
from contextvars import copy_context
from datetime import datetime, timedelta, timezone
from functools import partial
from heapq import nsmallest
from itertools import batched
from uuid import uuid4
from zoneinfo import ZoneInfoNotFoundError

from openai import APIError
from psycopg import Error as DatabaseError
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from . import graph, index_crawl, index_harvest, index_match, index_store, screening_runs
from .boards import ats_identity_key, is_jobgether_repost_board
from .collector import PartialBoardRead, collect, collect_boards, enrich_greenhouse_pay
from .config import (INDEX_WORKSPACE_ID, SEARCH_MODEL, admin_subject, index_match_mode, jev_api_key, model_configured,
                     pilot_enabled, screening_engine, validate_pilot_limits)
from .criteria import criteria_from, search_setup_error, stage_brief
from .discovery import discovery_run
from .discovery_leads import prepare_tracked_board_rechecks, verify_board_leads
from .graph import ScreeningAttempt, build_graph, screening_call_guard, screening_result, triage_titles
from .invitation_email import send_first_matches_email, send_invite_request_email
from .paid_usage import PaidUsageLimit, bind_provider_claim_check, measure_spend
from .preferred import search_companies as search_preferred_companies
from .queues import AUTOMATED, CANONICAL_JOB, INBOX_ASSESSMENT, LOCATION_SCOPE, NOT_BLOCKED, OPEN
from .schedule import due_slot, schedule_zone
from .store import (PENDING_INVITE_REQUEST, POLICY, SCREENING_DAY, WorkspaceBlocked, bind_connection_pool, bind_run_claim, bind_workspace,
                    check_run_cancelled, connection_pool, db, digest, identity_keys,
                    ingest_posting, lead_suppression, lock_board_for_write, posting_id, profile_data,
                    record_absences, record_presence, record_requisition_absences, require_database_schema,
                    saved_criteria, screening_input, search_rule, stop_worker_work_on_exit, version_posting,
                    workspace_blocked)
from .telemetry import ERROR_DETAIL_LIMIT, OPENAI_QUOTA_ERROR, context, event, failure_reason, source_failure_category, stage

CONCURRENT_RUNS = 6
WORKER_POOL_SIZE = 12
SCHEDULE_CHECK_SECONDS = 5
ASSESSMENT_INPUT_RETIRE_BATCH_SIZE = 250
JEV_SAMPLE_SIZE = 32
TITLE_TRIAGE_BATCH = 0
GREENHOUSE_PAY_DETAILS_PER_RUN = 5
BOARD_WRITE_BATCH_SIZE = 25
# Shadow index matches screen at most this many candidates per workspace and UTC day, in a dry run.
INDEX_SHADOW_DAILY_SCREENINGS = 100
INDEX_SHADOW_CONCURRENCY = 4
SCREENING_GRAPH = build_graph()


def title_brief(criteria):
    return {field: sorted(values, key=str.casefold) for field, values in stage_brief(criteria, "title_triage").items()}


def board_title_filter(source, brief):
    if type(TITLE_TRIAGE_BATCH) is not int or TITLE_TRIAGE_BATCH < 0:
        raise ValueError("TITLE_TRIAGE_BATCH must be a nonnegative integer")
    context_key = digest([SEARCH_MODEL, graph.TITLE_TRIAGE_PROMPT, brief])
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
            if os.getenv("ROLEWATCH_JEV_SHADOW") == "1":
                # Hash order samples across completed decisions.
                sample = nsmallest(JEV_SAMPLE_SIZE, (title for title in pending if title in decisions), key=digest)
                if sample:
                    source["title_triage_sample"] = {
                        "brief": brief, "total": len(pending),
                        "decisions": {title: decisions[title] for title in sample},
                    }
        if complete:
            active = {title: decisions[title] for title in titles & decisions.keys()}
            source["title_triage"] = {"context": context_key, "titles": active} if active else None
        skipped = {title for title in titles if decisions.get(title)}
        if source.get("triage_deferred"):
            skipped.update(titles - decisions.keys() - failed_titles)
        return skipped

    return titles_to_skip


def save_board_step(conn, run_id, source, step):
    payload = {key: source[key] for key in ("title_triage_usage", "title_triage_sample") if key in source}
    if payload:
        step["payload"] = payload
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


def source_run(run, *, tracked_board_keys=None):
    def check_cancelled():
        with db() as conn:
            check_run_cancelled(conn, run["id"])

    known = defaultdict(list)
    workday_keys = defaultdict(set, tracked_board_keys or {})
    with db() as conn:
        criteria = criteria_from(profile_data(conn))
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

        finished = {row["step_id"] for row in conn.execute(
            "SELECT step_id FROM run_steps WHERE run_id=%s", (run["id"],))}
    brief = title_brief(criteria)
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


def index_candidates(conn, opening_ids):
    """Each ranked opening's current posting, identity keys, and source board, in rank order."""
    rows = {row["id"]: row for row in conn.execute("""
        SELECT o.id, o.identity_keys, v.posting, s.url AS source_url FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_versions v ON v.opening_id=o.id AND v.version=o.current_version
        JOIN rolewatch_index.sources s ON s.id=v.source_id
        WHERE o.id=ANY(%s)""", (opening_ids,))}
    return [rows[opening_id] for opening_id in opening_ids if opening_id in rows]


def ingest_index_candidates(run_id, candidates, dropped):
    """Send candidates to the inbox the way a watched board does, reusing any job the workspace has."""
    for batch in batched(candidates, BOARD_WRITE_BATCH_SIZE):
        with db() as conn:
            check_run_cancelled(conn, run_id, lock=True)
            profile = profile_data(conn, lock=True)
            new, seen = 0, []
            for candidate in batch:
                posting = candidate["posting"]
                job_id, queued, _ = ingest_posting(conn, posting, profile, run_id, allow_new=posting["title"] not in dropped,
                                                   known_keys=candidate["identity_keys"])
                new += queued
                if job_id:
                    record_presence(conn, digest(candidate["source_url"])[:20], [job_id])
                    seen.append(job_id)
            screening_runs.record_run_progress(conn, run_id, new_versions=new, inbox_changed=bool(seen))


def dry_run_candidate(candidate, profile, dropped):
    """What entering the workspace would do to a candidate, without writing to it."""
    posting = candidate["posting"]
    keys = sorted({*identity_keys(posting), *candidate["identity_keys"]})
    with db() as conn:
        if lead_suppression(conn, posting.get("url", ""), posting.get("company", "")):
            return {"decision": "blocked_employer"}
        job = conn.execute("""SELECT j.id,a.result FROM jobs j LEFT JOIN assessments a ON a.version=j.current_version
                              WHERE j.duplicate_of IS NULL AND (j.identity_keys && %s OR j.id=%s)
                              ORDER BY j.id LIMIT 1""", (keys, posting_id(posting))).fetchone()
    if job:
        return {"decision": "in_workspace", "job_id": job["id"], **index_match.screening_summary(job["result"])}
    if posting["title"] in dropped:
        return {"decision": "title_dropped"}
    return {"decision": "screen", "input": screening_input(posting, profile)[1]}


def dry_run_screening(envelope):
    try:
        with index_match.index_ledger():
            output = SCREENING_GRAPH.invoke({"input": envelope})
    except CancelledError:
        raise
    except Exception as exc:
        return {"decision": "screening_failed", "reason": failure_reason(exc)}
    return {"decision": "screened", **index_match.screening_summary(screening_result(output))}


def path_comparison(conn, run_id, candidates):
    """Which openings discovery found in this run, and which of them the match also found."""
    found = conn.execute("""SELECT DISTINCT j.id,j.identity_keys,j.posting->>'key' AS key FROM discovery_leads l
                            JOIN jobs j ON j.id=l.job_id WHERE l.run_id=%s""", (run_id,)).fetchall()
    keys = {job["id"]: {*(job["identity_keys"] or ()), ats_identity_key(job["key"])} for job in found}
    matched = [{"opening_id": candidate["id"], "keys": set(candidate["identity_keys"])} for candidate in candidates]
    indexed = conn.execute("SELECT identity_keys FROM rolewatch_index.openings WHERE identity_keys && %s",
                           (sorted(set().union(*keys.values())),)).fetchall() if keys else []
    indexed_keys = set().union(*(row["identity_keys"] for row in indexed))
    both = {job_id for job_id, aliases in keys.items() if any(aliases & row["keys"] for row in matched)}
    return {
        "discovery_jobs": sorted(keys),
        "both": sorted(both),
        "discovery_only": {"ranked_out": sorted(job_id for job_id in keys.keys() - both if keys[job_id] & indexed_keys),
                           "not_in_index": sorted(job_id for job_id in keys.keys() - both
                                                  if not keys[job_id] & indexed_keys)},
        "match_only": [row["opening_id"] for row in matched
                       if not any(row["keys"] & aliases for aliases in keys.values())],
    }


def index_match_run(run, mode, discovery_spend):
    """Match a full search from the index. Live sends candidates to the inbox. Shadow only records a comparison."""
    run_id = run["id"]
    with db() as conn:
        if conn.execute("SELECT 1 FROM index_matches WHERE run_id=%s", (run_id,)).fetchone():
            return
        profile = profile_data(conn)
        last = conn.execute("""SELECT matched_through,title_triage FROM index_matches
                               ORDER BY created_at DESC LIMIT 1""").fetchone() or {}
        screened_today = conn.execute(f"""SELECT COALESCE(sum((report#>>'{{match,screened}}')::int),0) AS n
                                          FROM index_matches WHERE created_at>={SCREENING_DAY}""").fetchone()["n"]
    with db() as conn:
        until = index_store.embedded_through(conn)
    criteria = criteria_from(profile)
    since = last.get("matched_through")
    source = {"title_triage": last.get("title_triage")}
    with measure_spend() as match_spend:
        opening_ids = index_match.match(stage_brief(criteria, "index_match"), since, until)
        with db() as conn:
            candidates = index_candidates(conn, opening_ids)
        brief = title_brief(criteria)
        dropped = set()
        if candidates and (brief["titles"] or brief["skills"]):
            # Index titles share the board path's batches, cap, failure handling, and cache key.
            with index_match.index_ledger() if mode == "shadow" else nullcontext():
                dropped = board_title_filter(source, brief)(candidate["posting"]["title"] for candidate in candidates)
    with measure_spend() as screening_spend:
        if mode == "live":
            ingest_index_candidates(run_id, candidates, dropped)
            outcomes = [{"decision": "ingested"} for _ in candidates]
        else:
            outcomes = [dry_run_candidate(candidate, profile, dropped) for candidate in candidates]
            queued = [index for index, outcome in enumerate(outcomes) if outcome["decision"] == "screen"]
            allowed = queued[:max(0, INDEX_SHADOW_DAILY_SCREENINGS - screened_today)]
            with ThreadPoolExecutor(max_workers=INDEX_SHADOW_CONCURRENCY) as pool:
                screened = [pool.submit(copy_context().run, dry_run_screening, outcomes[index]["input"])
                            for index in allowed]
                for index, future in zip(allowed, screened, strict=True):
                    outcomes[index] = future.result()
            for outcome in outcomes:
                if outcome.pop("input", None) is not None:
                    outcome["decision"] = "not_screened"
    with db() as conn:
        report = {
            "window": {"since": since and since.isoformat(), "until": until.isoformat()},
            "discovery": {"spend_usd": {key: float(value) for key, value in discovery_spend.items()}},
            "match": {
                "candidates": [{"opening_id": candidate["id"], "title": candidate["posting"]["title"], **outcome}
                               for candidate, outcome in zip(candidates, outcomes, strict=True)],
                "screened": sum(outcome["decision"] in ("screened", "screening_failed") for outcome in outcomes),
                "title_triage": {key: source[key] for key in ("title_triage_usage", "triage_deferred") if key in source},
                "spend_usd": {"matching": {key: float(value) for key, value in match_spend.items()},
                              "screening": {key: float(value) for key, value in screening_spend.items()}},
            },
            "paths": path_comparison(conn, run_id, candidates),
        }
        conn.execute("""INSERT INTO index_matches (run_id,mode,matched_through,title_triage,report)
                        VALUES (%s,%s,%s,%s,%s)""",
                     (run_id, mode, until, Jsonb(source["title_triage"]), Jsonb(report)))


def process_run(run):
    if run["kind"] == "rescreen":
        process_rescreen(run)
        return
    with stage("collection"):
        source_run(run, tracked_board_keys=prepare_tracked_board_rechecks(run["id"]))
    with measure_spend() as discovery_spend:
        with stage("preferred_discovery"):
            search_preferred_companies(run)
        if run["kind"] == "search":
            with stage("discovery"):
                discovery_run(run["id"])
        else:
            verify_board_leads(run["id"])
    mode = index_match_mode() if run["kind"] == "search" else "off"
    if mode == "live":
        with stage("index_match"):
            index_match_run(run, mode, discovery_spend)
    with stage("settle_run"):
        run_id = run["id"]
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
                    ORDER BY CASE WHEN a.input#>'{{profile,criteria,work_arrangements}}' = '["remote"]'::jsonb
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
    if mode == "shadow":
        # After settling, so the dry run neither delays the run nor can fail it.
        with stage("index_match"):
            try:
                index_match_run(run, mode, discovery_spend)
            except CancelledError:
                raise
            except Exception as exc:
                event("index_match_failed", level="error", reason=failure_reason(exc))


def process_assessment(task, graph, *, attempt):
    state = {"input": task["input"]}
    if (saved := task.get("result")) and saved.get("screening_completion_pending"):
        state["early_card"] = saved
        state["screening_issues"] = saved.get("screening_issues", [])
    output = graph.invoke(state, context=attempt)
    data = screening_result(output)
    for key in ("profile_facts", "model_calls", "input_tokens", "output_tokens"):
        if key in output:
            data[key] = output[key]
    with db() as conn:
        screening_runs.record_assessment_result(
            conn, task, data, issues=output.get("screening_issues", ()), deferral=output.get("screening_deferral"),
        )


def assess(task, graph):
    if task["attempts"] < task["attempt"]:
        with db() as conn:
            if not screening_runs.start_final_attempt(conn, task):
                return
    token = screening_call_guard.set(
        partial(screening_runs.reserve_screening_call, task),
    )
    attempt = ScreeningAttempt(partial(screening_runs.save_screening_checkpoint, task))
    try:
        with db() as conn:
            if not screening_runs.prepare_assessment(conn, task):
                return
        with (bind_provider_claim_check(partial(screening_runs.check_assessment_claim, task=task)),
              context(run_id=str(task["run_id"]) if task["run_id"] else None, assessment_id=task["version"]),
              stage("assessment", attempt=task["attempt"])):
            process_assessment(task, graph, attempt=attempt)
    except CancelledError:
        return
    except Exception as exc:
        with db() as conn:
            screening_runs.record_assessment_failure(
                conn, task, exc, issues=attempt.issues, draft_result=attempt.failed_confirmation,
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
    return int(datetime.now(timezone.utc).timestamp()) // SCHEDULE_CHECK_SECONDS


def queue_scheduled_run(slot, *, now=None) -> bool:
    with db() as conn:
        # One locked workspace must not delay schedule checks for the others.
        conn.execute("SET LOCAL lock_timeout = '100ms'")
        # Re-read a due rule under the same lock used by saves.
        rule = search_rule(conn, lock=True)
        if rule is None or workspace_blocked(conn) or search_setup_error(saved_criteria(conn)):
            return False
        queued_at = now if now is not None else datetime.now(timezone.utc)
        if due_slot(queued_at, rule) != slot:
            return False
        midnight = slot.astimezone(schedule_zone(rule)).replace(hour=0, minute=0, second=0, microsecond=0)
        searched_today = conn.execute("""
            SELECT EXISTS (SELECT FROM runs WHERE kind='search'
                AND (state<>'cancelled' OR cancelled_after_collection)
                AND COALESCE(scheduled_for,collection_started_at,created_at) >= %s) AS searched_today
        """, (midnight,)).fetchone()["searched_today"]
        # Public discovery runs once a day. Later slots refresh the watched boards.
        kind = "live" if searched_today else "search"
        queued = conn.execute("""
            INSERT INTO runs (id,kind,created_at,scheduled_for) VALUES (gen_random_uuid(),%s,%s,%s)
            ON CONFLICT (workspace_id,scheduled_for) WHERE scheduled_for IS NOT NULL DO NOTHING RETURNING id
        """, (kind, queued_at, slot)).fetchone()
        if queued is None:
            return False
        run_id = queued["id"]
        event("run_queued", run_id=str(run_id), kind=kind, outcome="scheduled",
              queue_age_ms=round((queued_at - slot).total_seconds() * 1000))
        return True


def maintenance_tick():
    with db(control=True) as conn:
        recovered = screening_runs.requeue_expired_runs(conn)
        interrupted = conn.execute("""
            SELECT DISTINCT workspace_id FROM assessments
            WHERE state='running' AND lease_expires_at<=statement_timestamp()
        """).fetchall()
        schedules = conn.execute("""
            SELECT p.workspace_id,p.data->'search_schedule' AS rule FROM profile p
            JOIN rolewatch_control.workspaces w ON w.id=p.workspace_id
            WHERE w.blocked_at IS NULL AND p.data ? 'search_schedule'
        """).fetchall()

    for run in recovered:
        event("worker_recovered", workspace_id=str(run["workspace_id"]), run_id=str(run["id"]), recovered_runs=1)

    now = datetime.now(timezone.utc)
    for schedule in schedules:
        workspace_id = schedule["workspace_id"]
        try:
            rule = schedule["rule"]
            if rule and (slot := due_slot(now, rule)) is not None:
                with bind_workspace(workspace_id), context(workspace_id=str(workspace_id)):
                    queue_scheduled_run(slot, now=now)
        except LockNotAvailable:
            continue
        except ZoneInfoNotFoundError:
            event("worker_pass_failed", level="error", workspace_id=str(workspace_id), reason="schedule_check_failed")

    for row in interrupted:
        workspace_id = row["workspace_id"]
        with bind_workspace(workspace_id), context(workspace_id=str(workspace_id)):
            with db() as conn:
                count = screening_runs.requeue_expired_assessments(conn)
            if count:
                event("worker_recovered", recovered_assessments=count)

    with db(control=True) as conn:
        screening_runs.release_screening_deferrals(conn)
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
              queue_age_ms=max(0, round((datetime.now(timezone.utc) - run["created_at"]).total_seconds() * 1000)))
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
        except Exception:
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
                    ORDER BY r.notification_due_at,r.email LIMIT 1 FOR UPDATE OF r SKIP LOCKED
                )
                UPDATE rolewatch_control.invite_requests r
                SET notification_due_at=clock_timestamp()+interval '5 minutes'
                FROM due WHERE r.email=due.email
                RETURNING r.email,due.admin_email,r.notification_due_at
            """, (admin,)).fetchone()
        # On a retry Resend receives the same idempotency key, including after a worker interruption.
        if request and send_invite_request_email(request["admin_email"], request["email"]):
            with db(control=True) as conn:
                conn.execute("""
                    UPDATE rolewatch_control.invite_requests SET notification_due_at=NULL
                    WHERE email=%s AND notification_due_at=%s
                """, (request["email"], request["notification_due_at"]))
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
                    ORDER BY first_matches_email_due_at,id LIMIT 1 FOR UPDATE SKIP LOCKED
                )
                UPDATE rolewatch_control.workspaces w
                SET first_matches_email_due_at=clock_timestamp()+interval '5 minutes'
                FROM due WHERE w.id=due.id
                RETURNING w.id,w.email,w.locale,w.first_matches_email_due_at
            """).fetchone()
        # A retry sends the same idempotency key, so Resend delivers the email once.
        if due and send_first_matches_email(due["email"], due["locale"]):
            with db(control=True) as conn:
                conn.execute("""
                    UPDATE rolewatch_control.workspaces
                    SET first_matches_email_due_at=NULL,first_matches_emailed_at=clock_timestamp()
                    WHERE id=%s AND first_matches_email_due_at=%s
                """, (due["id"], due["first_matches_email_due_at"]))
    except DatabaseError:
        event("first_matches_email_failed", level="warn", reason="database_error")


def deliver_emails(invite_admin):
    if invite_admin:
        deliver_invite_request_email(invite_admin)
    deliver_first_matches_email()


def worker_loop(worker_id, runs, assessments, invite_admin, send_emails):
    active_runs = set()
    active_assessments = set()
    maintenance = email_delivery = crawl = harvest = final_attempt = None
    last_tick = None
    while True:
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
            with db(control=True) as conn:
                screening_runs.renew_leases(conn, worker_id)
                index_store.renew_crawl_lease(conn, worker_id)
            if maintenance is None:
                maintenance = runs.submit(copy_context().run, maintenance_tick)
            if crawl is None or crawl.done():
                if crawl is not None:
                    crawl.result()
                crawl = runs.submit(copy_context().run, index_crawl.crawl_tick, worker_id)
            if harvest is None or harvest.done():
                if harvest is not None:
                    harvest.result()
                harvest = runs.submit(copy_context().run, index_harvest.harvest_tick)
            last_tick = period
        if send_emails and (email_delivery is None or email_delivery.done()):
            if email_delivery is not None:
                email_delivery.result()
            email_delivery = runs.submit(copy_context().run, deliver_emails, invite_admin)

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
        time.sleep(1)


def main():
    if not model_configured():
        raise SystemExit("Set OPENAI_API_KEY to start the Rolewatch worker.")
    if screening_engine() == "jev" and not jev_api_key():
        raise SystemExit("Set AI_GATEWAY_API_KEY to start the Rolewatch worker in Jev mode.")
    index_match_mode()
    local = not pilot_enabled()
    if not local:
        validate_pilot_limits()
    logging.basicConfig(level=logging.WARNING)
    require_database_schema(local=local)
    send_emails = bool(os.getenv("RESEND_API_KEY", "").strip())
    try:
        with (connection_pool(max_size=WORKER_POOL_SIZE) as connections, bind_connection_pool(connections),
              ThreadPoolExecutor(max_workers=screening_runs.CONCURRENT_ASSESSMENTS) as assessments,
              ThreadPoolExecutor(max_workers=CONCURRENT_RUNS + 4) as runs,
              stop_worker_work_on_exit()):
            worker_loop(uuid4(), runs, assessments, admin_subject(), send_emails)
    except Exception as exc:
        event("worker_pass_failed", level="error", reason=failure_reason(exc))
        raise


if __name__ == "__main__":
    main()
