"""The single local worker: collects runs and assesses queued posting versions."""
import argparse
import logging
import time
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor, as_completed, wait
from contextlib import nullcontext
from contextvars import copy_context
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from openai import APIConnectionError, APIStatusError
from psycopg.types.json import Jsonb

from .auth import pilot_enabled
from .criteria import search_setup_error
from .collector import DETAIL_BOARDS, PartialBoardRead, ats_lead, collect, posting_key, retry_after_seconds
from .demo import DEMO_PROFILE, DEMO_SOURCES, demo_postings
from .discovery import discovery_run
from .exa import verify_leads
from .graph import build_graph, infer_work_location
from .queues import REAL_JOB, TO_REVIEW
from .schedule import due_slot, schedule_zone
from .store import (APPLIED_STATUSES, assessment_mode, bind_workspace, database_url, db, enqueue_run, ingest_posting,
                    initialize, posting_id, profile_data, record_presence, record_status, require_workspace_schema,
                    saved_criteria, search_rule, settle_run, watch_board)
from .telemetry import context, event, failure_reason, source_failure_category, stage

MAX_ATTEMPTS = 3
# Assessments wait on the model, so a few run at once.
CONCURRENT_ASSESSMENTS = 4
CONCURRENT_WORKSPACES = 2
CHECKPOINT_PRUNE_BATCH_SIZE = 250


def claim(conn, table: str):
    """Claim a collection or assessment. User reviews and new postings take priority."""
    if table == "runs":
        return conn.execute("""
            UPDATE runs SET state='running', collection_started_at=COALESCE(collection_started_at,now()) WHERE id=(
                SELECT id FROM runs WHERE state='queued' ORDER BY created_at,id LIMIT 1
            ) RETURNING *
        """).fetchone()
    if table != "assessments":
        raise ValueError("Unknown queue")
    return conn.execute("""
        UPDATE assessments task SET state='running',attempts=task.attempts+1,retry_at=NULL FROM (
            SELECT a.version,
                   j.duplicate_of IS NULL AND j.current_version=a.version AND j.status='Not applied yet'
                   AND EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board) AS actionable
            FROM assessments a
            JOIN jobs j ON j.id=a.job_id
            LEFT JOIN run_postings p ON p.run_id=a.run_id AND p.job_id=a.job_id
            LEFT JOIN runs r ON r.id=a.run_id
            WHERE a.state='queued' AND (a.retry_at IS NULL OR a.retry_at <= now())
            ORDER BY (a.review IS NULL),
                     COALESCE(p.disposition<>'new', EXISTS (
                         SELECT FROM assessments prior WHERE prior.job_id=a.job_id AND prior.version<>a.version
                     )),
                     r.created_at,a.version
            LIMIT 1
        ) candidate WHERE task.version=candidate.version
        RETURNING task.*,candidate.actionable
    """).fetchone()


def claim_work(conn):
    run = claim(conn, "runs")
    return run, [] if run else [
        task for _ in range(CONCURRENT_ASSESSMENTS) if (task := claim(conn, "assessments"))
    ]


def source_run(run):
    kind = run["kind"]
    mode = assessment_mode(kind)
    known = defaultdict(list)
    with db() as conn:
        profile = DEMO_PROFILE if kind == "demo" else profile_data(conn)
        sources = DEMO_SOURCES if kind == "demo" else conn.execute("SELECT * FROM sources WHERE watched ORDER BY name").fetchall()
        if kind != "demo":
            for row in conn.execute("""SELECT s.id,j.url FROM sources s
                JOIN job_sources p ON p.source_id=s.id AND p.on_board
                JOIN jobs j ON j.id=p.job_id
                WHERE s.watched AND s.kind IN ('workday','smartrecruiters')
                  AND j.status='Not applied yet' AND j.duplicate_of IS NULL"""):
                known[row["id"]].append(row["url"])

    receipts = list(run["sources"])
    # Resume finished boards after interruption. Each board commits its receipt and queue together.
    finished = {receipt["id"] for receipt in receipts}
    collect_board = demo_postings if kind == "demo" else collect
    # Limit submissions per group to avoid retaining a whole catalog in memory.
    pending = [source for source in sources if source["id"] not in finished]
    for start in range(0, len(pending), 4):
        with ThreadPoolExecutor(max_workers=4) as pool:
            fetching = {
                pool.submit(collect_board, source, **({"known_urls": known[source["id"]]} if known[source["id"]] else {})):
                (source, time.monotonic()) for source in pending[start:start + 4]
            }
            for future in as_completed(fetching):
                source, started = fetching[future]
                receipt = {"id": source["id"], "name": source["name"], "state": "ok", "seen": 0, "error": None}
                reason = None
                try:
                    try:
                        postings = future.result()
                    except PartialBoardRead as exc:
                        postings = exc.postings
                        receipt.update(state="partial", error=str(exc)[:300],
                                       category=source_failure_category(failure_reason(exc)))
                    receipt["seen"] = len(postings)
                    with db() as conn:
                        # Removal and collection serialize on the board before changing its presence.
                        if kind != "demo" and conn.execute(
                            "SELECT id FROM sources WHERE id=%s AND watched FOR UPDATE", (source["id"],),
                        ).fetchone() is None:
                            continue
                        new = 0
                        seen_ids = []
                        listed_urls = ({posting["url"] for posting in postings}
                                       if receipt["state"] == "ok" else None)
                        for posting in postings:
                            job_id, queued, _ = ingest_posting(conn, posting, profile, mode, run["id"], listed_urls=listed_urls)
                            new += queued
                            if job_id:
                                seen_ids.append(job_id)
                        record_presence(conn, source["id"], seen_ids, complete=receipt["state"] == "ok")
                        conn.execute(
                            "UPDATE runs SET sources=%s, seen=seen+%s, new_versions=new_versions+%s WHERE id=%s",
                            (Jsonb(receipts + [receipt]), len(postings), new, run["id"]),
                        )
                except Exception as exc:
                    reason = failure_reason(exc)
                    receipt.update(state="error", seen=0, error=f"{type(exc).__name__}: {str(exc)[:300]}",
                                   category=source_failure_category(reason))
                    with db() as conn:
                        conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb(receipts + [receipt]), run["id"]))
                event("collection_completed", level="error" if reason else "info", run_id=str(run["id"]), stage="collection",
                      reason=reason,
                      kind=source.get("kind") if source.get("kind") in {"greenhouse", "lever", "ashby", "workable", "workday", "smartrecruiters"} else "other",
                      outcome=receipt["state"], seen=receipt["seen"],
                      duration_ms=round((time.monotonic() - started) * 1000))
                receipts.append(receipt)


def process_run(run):
    if run["kind"] == "links":
        with stage("verify_leads"):
            verify_leads(run["id"])
    else:
        with stage("collection"):
            source_run(run)
    if run["kind"] == "search":
        with db() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id=%s", (run["id"],)).fetchone()
        with stage("discovery"):
            discovery_run(run)
    with stage("settle_run"), db() as conn:
        settle_run(conn, run["id"], collected=True)


def screening_stage(output):
    if "assessment" in output:
        return "assessment"
    return "eligibility"


def process_assessment(task, graph):
    config = {"configurable": {"thread_id": task["version"]}}
    snapshot = graph.get_state(config)
    paused = any(item.interrupts for item in snapshot.tasks)
    if paused:
        output = graph.invoke(Command(resume=task["review"]), config) if task["review"] else snapshot.values
    elif snapshot.next:
        # Resume from the checkpoint before the node that was interrupted or failed.
        output = graph.invoke(None, config)
    elif snapshot.values.get("result"):
        output = snapshot.values
    else:
        output = graph.invoke({"input": task["input"]}, config)
    paused = any(item.interrupts for item in graph.get_state(config).tasks)
    data = {**output["result"], "screening_stage": screening_stage(output)}
    for key in ("profile_facts", "model_calls", "input_tokens", "output_tokens"):
        if key in output:
            data[key] = output[key]
    # The question belongs to an open review only.
    data.pop("review_question", None)
    if paused:
        data["review_question"] = output["review_question"]
    with db() as conn:
        # A paused assessment can predate the saved location while the user finishes reviewing it.
        conn.execute("""UPDATE assessments SET state=%s, error=NULL,
                         result=(CASE WHEN result ? 'work_location' THEN jsonb_build_object('work_location', result->'work_location')
                                      ELSE '{}'::jsonb END) || %s WHERE version=%s""",
                     ("review" if paused else "complete", Jsonb(data), task["version"]))
        if not paused and task["review"] and task["review"]["decision"] == "decline":
            current = conn.execute(
                "SELECT current_version,status FROM jobs WHERE id=%s FOR UPDATE", (task["job_id"],),
            ).fetchone()
            if current["current_version"] == task["version"] and current["status"] == "Not applied yet":
                record_status(conn, task["job_id"], "Decided not to apply")
        if not paused and data["outcome"] in ("strong", "plausible"):
            # An employer with one matching role is worth checking on every search. Discovery
            # already resolved the board; a public job URL does not always name it.
            for lead in conn.execute("SELECT DISTINCT board FROM discovery_leads WHERE board IS NOT NULL AND job_id=%s", (task["job_id"],)).fetchall():
                watch_board(conn, **lead["board"])
        if task["run_id"]:
            settle_run(conn, task["run_id"])


def assessment_retry_delay(exc, attempt):
    delay = 15 if attempt == 1 else 60
    if isinstance(exc, (APIConnectionError, TimeoutError)):
        return delay
    if isinstance(exc, APIStatusError) and (exc.status_code in (408, 429) or 500 <= exc.status_code < 600):
        headers = exc.response.headers
        try:
            delay_ms = float(headers.get("Retry-After-Ms", ""))
        except ValueError:
            pass
        else:
            if 0 <= delay_ms < float("inf"):
                return delay_ms / 1000
        return retry_after_seconds(headers.get("Retry-After", ""), default=delay)
    return None


def assess(task, graph):
    if not task["actionable"]:
        with db() as conn:
            conn.execute("UPDATE assessments SET state='superseded',review=NULL,error=NULL WHERE version=%s",
                         (task["version"],))
            if task["run_id"]:
                settle_run(conn, task["run_id"])
        return
    try:
        with context(run_id=str(task["run_id"]) if task["run_id"] else None, assessment_id=task["version"]):
            with stage("assessment", attempt=task["attempts"]):
                process_assessment(task, graph)
    except Exception as exc:
        retry = task["attempts"] < MAX_ATTEMPTS
        delay = assessment_retry_delay(exc, task["attempts"]) if retry else None
        with db() as conn:
            conn.execute(
                "UPDATE assessments SET state=%s,error=%s,retry_at=now()+%s*interval '1 second' WHERE version=%s",
                ("queued" if retry else "error", f"{type(exc).__name__}: {str(exc)[:300]}", delay, task["version"]),
            )
            if task["run_id"]:
                settle_run(conn, task["run_id"])


def assess_batch(pool, tasks, graph):
    # Assessment threads need their own copy of the selected workspace context.
    pending = [pool.submit(copy_context().run, assess, task, graph) for task in tasks]
    # Recovery must wait for outstanding tasks in this batch to stop writing.
    wait(pending)
    for future in pending:
        future.result()


def scheduled_run(conn, now, rule):
    """Queue the most recent due search, including a missed one-time search."""
    slot = due_slot(now, rule)
    if slot is None:
        return
    slot = slot.astimezone(timezone.utc)
    recurring = rule["mode"] != "once"
    if recurring:
        cutoff = now.astimezone(timezone.utc) - timedelta(days=1)
        if rule.get("anchor"):
            cutoff = max(cutoff, datetime.fromisoformat(rule["anchor"]))
        if slot < cutoff:
            return
    day = slot if recurring else now
    midnight = day.astimezone(schedule_zone(rule)).replace(hour=0, minute=0, second=0, microsecond=0)
    conn.execute("SELECT pg_advisory_xact_lock(111917)")
    due = conn.execute("""
        SELECT NOT EXISTS (SELECT FROM runs WHERE kind IN ('live','search')
            AND (state IN ('queued','running') OR COALESCE(collection_started_at, created_at) >= %s)) AS due,
            EXISTS (SELECT FROM runs WHERE kind='search'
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
    assessments = conn.execute("UPDATE assessments SET state='queued' WHERE state='running'").rowcount
    event("worker_recovered", recovered_runs=runs, recovered_assessments=assessments)
    # Employers the candidate applied to demonstrably post wanted roles.
    for job in conn.execute("""SELECT id,url,company,status FROM jobs
        WHERE duplicate_of IS NULL AND status<>'Not applied yet'""").fetchall():
        lead = ats_lead(job["url"])
        if not lead:
            continue
        board, req = lead
        if board["kind"] in DETAIL_BOARDS:
            native_id = posting_id({"key": posting_key(board["kind"], board["url"], req)})
            if native_id != job["id"]:
                conn.execute("INSERT INTO known_jobs(id) VALUES (%s) ON CONFLICT DO NOTHING", (native_id,))
        if job["status"] in APPLIED_STATUSES:
            watch_board(conn, **{**board, "name": job["company"]})
    for lead in conn.execute("""SELECT DISTINCT l.board FROM discovery_leads l JOIN jobs j ON j.id=l.job_id
                                 WHERE l.board IS NOT NULL AND j.status IN ('Submitted','Interviewing','Offer','Rejected')""").fetchall():
        watch_board(conn, **lead["board"])


@dataclass
class WorkerState:
    next_check: float = 0
    retry_at: float = 0
    ready: bool = False


def prune_completed_checkpoints(conn):
    # A completed assessment has its final result in assessments. Other states may still resume.
    conn.execute("""
        WITH finished AS (
            SELECT a.version FROM assessments a
            WHERE a.state='complete' AND a.result IS NOT NULL
              AND EXISTS (SELECT FROM checkpoints c WHERE c.thread_id=a.version)
            ORDER BY a.version
            LIMIT %s
            FOR UPDATE OF a SKIP LOCKED
        ), deleted_writes AS (
            DELETE FROM checkpoint_writes w USING finished f WHERE w.thread_id=f.version
        ), deleted_blobs AS (
            DELETE FROM checkpoint_blobs b USING finished f WHERE b.thread_id=f.version
        )
        DELETE FROM checkpoints c USING finished f WHERE c.thread_id=f.version
    """, (CHECKPOINT_PRUNE_BATCH_SIZE,))


def check_schedule(state: WorkerState, now: datetime, tick: float):
    if tick < state.next_check:
        return
    with db() as conn:
        prune_completed_checkpoints(conn)
        backlog = conn.execute("""SELECT count(*) AS queued_runs,
            (SELECT count(*) FROM assessments WHERE state='queued') AS queued_assessments,
            (SELECT max(finished_at) FROM runs WHERE kind='search' AND state='complete') AS last_successful_search_at,
            EXTRACT(EPOCH FROM now()-min(created_at))*1000 AS oldest_run_ms
            FROM runs WHERE state='queued'
        """).fetchone()
        last_success = backlog["last_successful_search_at"]
        event("worker_heartbeat", queued_runs=backlog["queued_runs"], queued_assessments=backlog["queued_assessments"],
              last_successful_search_at=last_success.isoformat() if last_success else None,
              queue_age_ms=round(backlog["oldest_run_ms"]) if backlog["oldest_run_ms"] is not None else None)
        rule = search_rule(conn, lock=True)
        if rule and search_setup_error(saved_criteria(conn)) is None:
            scheduled_run(conn, now, rule)
    state.next_check = tick + 30


def prepare_workspace(saver, *, hosted=False):
    if not hosted:
        initialize()
    with db() as conn:
        if hosted:
            require_workspace_schema(conn)
        recover_work(conn)
    saver.setup()


def work_once(pool, graph=None):
    with db() as conn:
        run, tasks = claim_work(conn)
    if tasks:
        if graph is None:
            with PostgresSaver.from_conn_string(database_url()) as saver:
                assess_batch(pool, tasks, build_graph(saver))
        else:
            assess_batch(pool, tasks, graph)
    elif run:
        with context(run_id=str(run["id"])):
            event("run_claimed", kind=run["kind"],
                  queue_age_ms=max(0, round((datetime.now(run["created_at"].tzinfo) - run["created_at"]).total_seconds() * 1000)))
            try:
                with stage("run", kind=run["kind"]):
                    process_run(run)
            except Exception:
                with db() as conn:
                    conn.execute("UPDATE runs SET state='error', error='Run could not finish', finished_at=now() "
                                 "WHERE id=%s", (run["id"],))
    return bool(run or tasks)


def workspace_turn(workspace_id: UUID, state: WorkerState, pool, now: datetime, tick: float) -> bool:
    try:
        with bind_workspace(workspace_id), context(workspace_id=str(workspace_id)):
            if not state.ready:
                with PostgresSaver.from_conn_string(database_url()) as saver:
                    prepare_workspace(saver, hosted=True)
                state.ready = True
            check_schedule(state, now, tick)
            return work_once(pool)
    except Exception:
        event("worker_pass_failed", level="error", workspace_id=str(workspace_id), reason="workspace_pass_failed")
        state.ready = False
        state.retry_at = tick + 30
        return False


class PilotDispatcher:
    def __init__(self, assessments: ThreadPoolExecutor, workspaces: ThreadPoolExecutor):
        self.assessments = assessments
        self.workspaces = workspaces
        self.states: dict[UUID, WorkerState] = {}
        self.active: dict[UUID, Future[bool]] = {}
        self.last: UUID | None = None

    def dispatch(self, now: datetime, tick: float) -> tuple[Future[bool], ...]:
        for workspace_id, future in list(self.active.items()):
            if future.done():
                future.result()
                self.active.pop(workspace_id)
        if len(self.active) >= CONCURRENT_WORKSPACES:
            return tuple(self.active.values())

        with db() as conn:
            if not conn.execute("SELECT to_regclass('rolewatch_control.workspaces') AS registry").fetchone()["registry"]:
                return tuple(self.active.values())
            workspace_ids = {row["id"] for row in conn.execute("SELECT id FROM rolewatch_control.workspaces")}

        # Resume after the last workspace served so a busy queue can't monopolize a slot.
        for workspace_id in sorted(workspace_ids, key=lambda item: (self.last is not None and item <= self.last, item)):
            if len(self.active) >= CONCURRENT_WORKSPACES:
                break
            if workspace_id in self.active:
                continue
            state = self.states.setdefault(workspace_id, WorkerState())
            if tick >= state.retry_at:
                self.active[workspace_id] = self.workspaces.submit(
                    workspace_turn, workspace_id, state, self.assessments, now, tick,
                )
                self.last = workspace_id
        return tuple(self.active.values())


def backfill_work_locations():
    """Extract missing geography for saved assessments currently in the inbox."""
    with db() as conn:
        jobs = conn.execute(f"""SELECT a.version, j.posting FROM jobs j JOIN assessments a ON a.version=j.current_version
            WHERE {REAL_JOB} AND ({TO_REVIEW}) AND a.state IN ('complete','review')
              AND a.result IS NOT NULL AND NOT (a.result ? 'work_location') ORDER BY a.version""").fetchall()
    updated = 0
    for job in jobs:
        location = infer_work_location(job["posting"])
        with db() as conn:
            updated += conn.execute("""UPDATE assessments a SET result=a.result || %s
                FROM jobs j WHERE j.id=a.job_id AND j.current_version=a.version AND a.version=%s
                  AND a.state IN ('complete','review') AND NOT (a.result ? 'work_location')""",
                (Jsonb({"work_location": location}), job["version"])).rowcount
    return updated


def main():
    logging.basicConfig(level=logging.WARNING)
    with db() as ownership, ThreadPoolExecutor(max_workers=CONCURRENT_ASSESSMENTS) as pool:
        # The session lock outlives commits and dies with this process.
        if not ownership.execute("SELECT pg_try_advisory_lock(111918) AS acquired").fetchone()["acquired"]:
            raise RuntimeError("Another Rolewatch worker owns this database")
        ownership.commit()
        if pilot_enabled():
            with ThreadPoolExecutor(max_workers=CONCURRENT_WORKSPACES) as workspaces:
                dispatcher = PilotDispatcher(pool, workspaces)
                while True:
                    dispatcher.dispatch(datetime.now(timezone.utc), time.monotonic())
                    time.sleep(1)
        else:
            with PostgresSaver.from_conn_string(database_url()) as saver:
                prepare_workspace(saver)
                graph = build_graph(saver)
                state = WorkerState()
                while True:
                    check_schedule(state, datetime.now(timezone.utc), time.monotonic())
                    if not work_once(pool, graph):
                        time.sleep(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--backfill-work-locations", action="store_true", help="Extract geography for saved inbox jobs once")
    parser.add_argument("--workspace", type=UUID, help="Workspace ID on a WorkOS deployment")
    args = parser.parse_args()
    if args.backfill_work_locations:
        if pilot_enabled() and args.workspace is None:
            parser.error("--workspace is required on a WorkOS deployment")
        with bind_workspace(args.workspace) if args.workspace else nullcontext():
            print(f"Processed {backfill_work_locations()} saved inbox locations")
    else:
        main()
