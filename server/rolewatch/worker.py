"""Durable local worker for source runs and graph assessments."""
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from zoneinfo import ZoneInfo

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from psycopg.types.json import Jsonb

from .collector import collect
from .demo import DEMO_PROFILE, DEMO_SOURCES, demo_postings
from .exa import discovery_run
from .graph import GROUNDING_FAILURE, build_graph
from .store import (assessment_mode, database_url, db, digest, enqueue_run, initialize,
                    employer_suppression, posting_id, record_presence, record_status,
                    settle_run, version_posting)

LOG = logging.getLogger("rolewatch.worker")


def claim(conn, table: str):
    if table not in ("runs", "assessments"):
        raise ValueError("Unknown queue")
    identity = "id" if table == "runs" else "version"
    order = "created_at,id" if table == "runs" else "version"
    extra = ", attempts=attempts+1" if table == "assessments" else ""
    return conn.execute(f"""
        WITH candidate AS (
          SELECT {identity} FROM {table}
          WHERE state='queued' OR (state='running' AND lease_until < now())
          ORDER BY {order} FOR UPDATE SKIP LOCKED LIMIT 1
        )
        UPDATE {table} t SET state='running', lease_until=now() + interval '15 minutes'{extra}
        FROM candidate c WHERE t.{identity}=c.{identity} RETURNING t.*
    """).fetchone()


def source_run(run, *, finalize=True):
    kind = run["kind"]
    mode = assessment_mode("live" if kind == "search" else kind)
    with db() as conn:
        profile = DEMO_PROFILE if kind == "demo" else conn.execute("SELECT data FROM profile").fetchone()["data"]
        sources = DEMO_SOURCES if kind == "demo" else conn.execute(
            "SELECT * FROM sources WHERE enabled ORDER BY name"
        ).fetchall()

    receipts = list(run["sources"])
    # Resume finished boards after interruption. Each board commits its receipt and queue together.
    finished = {receipt["id"] for receipt in receipts}
    collect_board = demo_postings if kind == "demo" else collect
    # Limit submissions per group to avoid retaining a whole catalog in memory.
    pending = [source for source in sources if source["id"] not in finished]
    for start in range(0, len(pending), 4):
        with ThreadPoolExecutor(max_workers=4) as pool:
            fetching = {pool.submit(collect_board, source): source for source in pending[start:start + 4]}
            for future in as_completed(fetching):
                source = fetching[future]
                receipt = {"id": source["id"], "name": source["name"], "state": "ok", "seen": 0, "error": None}
                try:
                    postings = future.result()
                    receipt["seen"] = len(postings)
                    with db() as conn:
                        new = 0
                        seen_ids = []
                        for posting in postings:
                            if kind != "demo" and employer_suppression(conn, posting) in ("known", "excluded"):
                                continue
                            new += version_posting(conn, posting, profile, mode, run["id"])
                            seen_ids.append(posting_id(posting))
                        record_presence(conn, source["id"], seen_ids, complete=True)
                        conn.execute(
                            """UPDATE runs SET sources=%s, seen=seen+%s, new_versions=new_versions+%s,
                               lease_until=now()+interval '15 minutes' WHERE id=%s""",
                            (Jsonb(receipts + [receipt]), len(postings), new, run["id"]),
                        )
                except Exception as exc:
                    LOG.exception("Could not collect %s", source["name"])
                    receipt.update(state="error", seen=0, error=f"{type(exc).__name__}: {str(exc)[:300]}")
                    with db() as conn:
                        conn.execute("UPDATE runs SET sources=%s, lease_until=now()+interval '15 minutes' WHERE id=%s",
                                     (Jsonb(receipts + [receipt]), run["id"]))
                receipts.append(receipt)
    if finalize:
        with db() as conn:
            settle_run(conn, run["id"])


def process_assessment(task, graph):
    config = {"configurable": {"thread_id": task["version"]}}
    snapshot = graph.get_state(config)
    retry_grounding = task["attempts"] > 1 and (snapshot.values.get("result") or {}).get("reason") == GROUNDING_FAILURE
    if retry_grounding:
        graph.checkpointer.delete_thread(task["version"])
        snapshot = graph.get_state(config)
    paused = any(getattr(item, "interrupts", ()) for item in snapshot.tasks)
    if paused:
        output = graph.invoke(Command(resume=task["review"]), config) if task["review"] else snapshot.values
    elif snapshot.next:
        output = graph.invoke(None, config)
    elif snapshot.values.get("result"):
        output = snapshot.values
    else:
        output = graph.invoke({"input": task["input"]}, config)
    paused = any(getattr(item, "interrupts", ()) for item in graph.get_state(config).tasks)
    data = {**output["result"]}
    for key in ("profile_facts", "verification", "review_question", "model_calls", "input_tokens", "output_tokens"):
        if key in output:
            data[key] = output[key]
    if retry_grounding:
        for key in ("model_calls", "input_tokens", "output_tokens"):
            data[key] = data.get(key, 0) + (task["result"] or {}).get(key, 0)
    if not paused:
        data.pop("review_question", None)
    error = data["reason"] if data["outcome"] == "error" else None
    state = "error" if error else ("review" if paused else "complete")
    with db() as conn:
        conn.execute(
            """UPDATE assessments SET state=%s,result=%s,lease_until=NULL,error=%s
               WHERE version=%s""",
            (state, Jsonb(data), error, task["version"]),
        )
        if not paused and task["review"] and task["review"]["decision"] == "decline":
            current = conn.execute(
                "SELECT current_version,status FROM jobs WHERE id=%s FOR UPDATE", (task["job_id"],),
            ).fetchone()
            if current["current_version"] == task["version"] and current["status"] == "Not applied yet":
                record_status(conn, task["job_id"], "Decided not to apply")
        if task.get("run_id"):
            settle_run(conn, task["run_id"])


def scheduled_run(now, started_at, times):
    minutes = int(os.getenv("ROLEWATCH_LIVE_INTERVAL_MINUTES", "0"))
    if not times and minutes <= 0:
        return
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    slot = max((datetime.combine(now.date(), at, tzinfo=now.tzinfo) for at in times if at <= now.time()), default=None)
    if times and (slot is None or slot < started_at):
        return
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(111917)")
        due = conn.execute("""
            SELECT NOT EXISTS (SELECT FROM runs WHERE kind IN ('live','search','discovery')
                AND state IN ('queued','running','screening')) AND NOT EXISTS (
                SELECT FROM runs WHERE kind IN ('live','search') AND GREATEST(created_at, finished_at)
                >= COALESCE(%s::timestamptz, now() - make_interval(mins => %s))) AS due,
                EXISTS (SELECT FROM runs WHERE kind='search' AND created_at >= %s) AS searched_today
        """, (slot, minutes, midnight)).fetchone()
        if due["due"]:
            use_exa = times and os.getenv("EXA_API_KEY", "").strip() and not due["searched_today"]
            enqueue_run(conn, "search" if use_exa else "live")


def main():
    logging.basicConfig(level=logging.INFO)
    timezone = ZoneInfo("America/Sao_Paulo")
    started_at = datetime.now(timezone)
    times = [datetime.strptime(value.strip(), "%H:%M").time()
             for value in os.getenv("ROLEWATCH_SEARCH_TIMES", "").split(",") if value.strip()]
    initialize()
    with db() as ownership, PostgresSaver.from_conn_string(database_url()) as saver:
        acquired = ownership.execute("SELECT pg_try_advisory_lock(111918) AS acquired").fetchone()
        if not acquired["acquired"]:
            raise RuntimeError("Another Rolewatch worker owns this database")
        # The session lock survives commits and is released if this worker exits.
        # A replacement can reclaim abandoned work immediately.
        ownership.execute("UPDATE runs SET state='queued',lease_until=NULL WHERE state='running'")
        ownership.execute("UPDATE assessments SET state='queued',lease_until=NULL WHERE state='running'")
        ownership.commit()
        saver.setup()
        graph = build_graph(saver)
        next_schedule_check = 0
        while True:
            if time.monotonic() >= next_schedule_check:
                scheduled_run(datetime.now(timezone), started_at, times)
                next_schedule_check = time.monotonic() + 30
            with db() as conn:
                task = claim(conn, "assessments")
                run = None if task else claim(conn, "runs")
            if task:
                try:
                    process_assessment(task, graph)
                except Exception as exc:
                    LOG.exception("Assessment failed for %s", task["version"])
                    with db() as conn:
                        conn.execute(
                            "UPDATE assessments SET state='error',error=%s,lease_until=NULL WHERE version=%s",
                            (f"{type(exc).__name__}: assessment failed. Review or retry.", task["version"]),
                        )
                        if task.get("run_id"):
                            settle_run(conn, task["run_id"])
            elif run:
                try:
                    if run["kind"] == "discovery":
                        discovery_run(run)
                    elif run["kind"] == "search":
                        source_run(run, finalize=False)
                        with db() as conn:
                            current = conn.execute("SELECT * FROM runs WHERE id=%s", (run["id"],)).fetchone()
                        discovery_run(current, finalize=False)
                        with db() as conn:
                            settle_run(conn, run["id"])
                    else:
                        source_run(run)
                except Exception:
                    LOG.exception("Run failed for %s", run["id"])
                    with db() as conn:
                        conn.execute("UPDATE runs SET state='error', error='Run could not finish', finished_at=now(), "
                                     "lease_until=NULL WHERE id=%s", (run["id"],))
            else:
                time.sleep(1)


if __name__ == "__main__":
    main()
