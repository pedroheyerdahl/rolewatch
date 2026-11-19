"""Durable local worker for source runs and graph assessments."""
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from psycopg.types.json import Jsonb

from .collector import collect
from .demo import DEMO_PROFILE, DEMO_SOURCES, demo_postings
from .graph import build_graph
from .store import assessment_mode, database_url, db, digest, enqueue_run, initialize, record_status, version_posting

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


def source_run(run):
    kind = run["kind"]
    mode = assessment_mode(kind)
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
                        new = sum(version_posting(conn, posting, profile, mode, run["id"]) for posting in postings)
                        seen_ids = [digest(posting["key"])[:24] for posting in postings]
                        conn.execute(
                            """UPDATE job_sources SET on_board=false
                               WHERE source_id=%s AND on_board AND NOT (job_id = ANY(%s))""",
                            (source["id"], seen_ids),
                        )
                        with conn.cursor() as cursor:
                            cursor.executemany(
                                """INSERT INTO job_sources(job_id,source_id) VALUES (%s,%s)
                                   ON CONFLICT (job_id,source_id) DO UPDATE
                                   SET on_board=true,last_seen_at=now()""",
                                [(job_id, source["id"]) for job_id in seen_ids],
                            )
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
    with db() as conn:
        state = "partial" if any(item["state"] == "error" for item in receipts) else "complete"
        if not sources:
            state = "partial"
        conn.execute(
            """UPDATE runs SET state=%s, finished_at=now(), lease_until=NULL, error=%s WHERE id=%s""",
            (state, "No enabled sources" if not sources else None, run["id"]),
        )


def process_assessment(task, graph):
    config = {"configurable": {"thread_id": task["version"]}}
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
    if not paused:
        data.pop("review_question", None)
    with db() as conn:
        conn.execute(
            """UPDATE assessments SET state=%s,result=%s,lease_until=NULL,error=NULL
               WHERE version=%s""",
            ("review" if paused else "complete", Jsonb(data), task["version"]),
        )
        if not paused and task["review"] and task["review"]["decision"] == "decline":
            current = conn.execute(
                "SELECT current_version,status FROM jobs WHERE id=%s FOR UPDATE", (task["job_id"],),
            ).fetchone()
            if current["current_version"] == task["version"] and current["status"] == "Not applied yet":
                record_status(conn, task["job_id"], "Decided not to apply")


def scheduled_run():
    minutes = int(os.getenv("ROLEWATCH_LIVE_INTERVAL_MINUTES", "0"))
    if minutes <= 0:
        return
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(111917)")
        due = conn.execute(
            """SELECT NOT EXISTS (
                 SELECT FROM runs WHERE kind='live' AND
                 (state IN ('queued','running') OR created_at > now() - make_interval(mins => %s))
               ) AS due""", (minutes,),
        ).fetchone()["due"]
        if due:
            enqueue_run(conn, "live")


def main():
    logging.basicConfig(level=logging.INFO)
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
        while True:
            scheduled_run()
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
            elif run:
                try:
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
