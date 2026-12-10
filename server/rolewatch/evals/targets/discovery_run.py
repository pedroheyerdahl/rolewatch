"""Measure discovery and its downstream screening in a new database per brief."""
import json
import os
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import copy_context
from ipaddress import ip_address
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock
from time import sleep
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from ... import config, discovery, discovery_leads, screening_runs, store, worker
from ...criteria import criteria_from, search_setup_error
from ...paid_usage import provider_observer
from ...queues import JOBS, LOCATION_SCOPE, TO_REVIEW
from ..recordings import CaseStopped, write_json
from ..scorecard import completed
from .screening import FACT_STEPS, FIT_STEPS, SEARCH_STEPS


CAPTURE_ROOT = Path(__file__).resolve().parents[4] / "data/evals/discovery-planner"
# The owner compares eligible yield across the discovery arms.
HAS_IMPACT_GATE = False

STEPS = ("discovery_planner", "discovery_search", "offer_lookup", "page_fetch", "page_reader",
         *FACT_STEPS, *FIT_STEPS, *SEARCH_STEPS)
_MIGRATION_LOCK = Lock()
# Each case's pool can hold 2 * CONCURRENT_ASSESSMENTS + 1 connections, plus one for its admin session, and the CLI runs
# up to 24 cases at once. Cap the databases open together so they fit PostgreSQL's default 100 connections.
_POOL_CONNECTIONS = 2 * screening_runs.CONCURRENT_ASSESSMENTS + 2
_OPEN_DATABASES = BoundedSemaphore(max(1, 100 // _POOL_CONNECTIONS))


def cases(args):
    if args.mode != "cache" or args.max_usd is None or args.dataset is None:
        raise ValueError("Discovery run requires --dataset, a shared --cache, and --max-usd.")
    if not (config.model_configured() and config.exa_configured()):
        raise ValueError("Set OPENAI_API_KEY and EXA_API_KEY for discovery run.")
    if not os.environ.get("ROLEWATCH_EVAL_DB_URL"):
        raise ValueError("Set ROLEWATCH_EVAL_DB_URL to a local PostgreSQL server that can create databases.")
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    for case in dataset["cases"]:
        criteria = criteria_from({"criteria": case["input"]["criteria"]})
        if error := search_setup_error(criteria):
            raise ValueError(error)
        yield {**case, "input": {"criteria": criteria}, "expected": case.get("expected", {}),
               "steps": STEPS, "providers": ("openai", "exa")}


@contextmanager
def disposable_database():
    with _OPEN_DATABASES:
        yield from _disposable_database()


def _disposable_database():
    admin_url = os.environ["ROLEWATCH_EVAL_DB_URL"]
    database_name = f"rolewatch_eval_{uuid4().hex}"
    name = sql.Identifier(database_name)
    with psycopg.connect(admin_url, autocommit=True) as admin:
        if (address := admin.info.hostaddr) and not ip_address(address).is_loopback:
            raise ValueError("Discovery run requires a dedicated local PostgreSQL server.")
        # Baseline migration can grant a cluster-wide role even in a temporary database.
        if admin.execute("""SELECT 1 FROM pg_roles
            WHERE rolname='rolewatch_workspace' AND NOT pg_has_role(session_user, oid, 'SET')
        """).fetchone():
            raise ValueError("Discovery run cannot grant access to an existing workspace role. "
                             "Use a dedicated local PostgreSQL server.")
        admin.execute(sql.SQL("CREATE DATABASE {}").format(name))
        try:
            url = make_conninfo(admin_url, dbname=database_name, options="-c jit=off")
            # Every assessment holds a connection for its fact-read claim and borrows another, and one renews the lease.
            with (store.connection_pool(max_size=_POOL_CONNECTIONS - 1, conninfo=url) as pool,
                  store.bind_connection_pool(pool), store.bind_workspace(config.LOCAL_WORKSPACE_ID)):
                # Migrations can create the workspace role shared by every database on this server.
                with _MIGRATION_LOCK:
                    store.migrate(provision_local=True)
                yield
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(name))


@contextmanager
def capture_planner(case, stopped):
    observer = provider_observer.get()
    group = uuid4().hex
    captures = []

    def observe(provider, step, request, maximum, call):
        if step == "discovery_planner":
            case_id = f"{group}-{len(captures):02}"
            payload = json.loads(request["payload"])
            saved = {"id": case_id, "group": case["group"], "split": "development", "run_complete": False,
                     "input": {"criteria": case["input"]["criteria"], "payload": payload}}
            path = CAPTURE_ROOT / group / f"{case_id}.json"
            write_json(path, saved)
            captures.append((path, saved))
        try:
            return observer(provider, step, request, maximum, call)
        except CaseStopped:
            stopped.set()
            raise

    token = provider_observer.set(observe)
    try:
        yield captures
    finally:
        provider_observer.reset(token)


def screen_openings(run_id, stopped):
    with store.db() as conn:
        screening_runs.settle_run(conn, run_id, collected=True)
    worker_id = uuid4()
    with ThreadPoolExecutor(max_workers=screening_runs.CONCURRENT_ASSESSMENTS) as pool:
        while not stopped.is_set():
            with store.db(control=True) as conn:
                tasks = screening_runs.claim_assessments(conn, worker_id)
                if not tasks:
                    delay = conn.execute("""
                        SELECT extract(epoch FROM min(a.retry_at) - now()) AS delay
                        FROM assessments a JOIN runs r ON r.id=a.run_id
                        WHERE a.run_id=%s AND r.state='screening' AND a.state='queued'
                          AND NOT a.budget_deferred AND a.retry_at>now()
                    """, (run_id,)).fetchone()["delay"]
            if not tasks:
                if delay is None:
                    return
                sleep(float(delay))
                continue
            pending = [pool.submit(copy_context().run, worker.assess, task, worker.SCREENING_GRAPH) for task in tasks]
            while pending:
                done, pending = wait(pending, timeout=5)
                for future in done:
                    future.result()
                if pending:
                    with store.db(control=True) as conn:
                        screening_runs.renew_leases(conn, worker_id)


def run(case):
    criteria = case["input"]["criteria"]
    with disposable_database():
        with store.db() as conn:
            store.save_profile(conn, {**store.profile_data(conn), "criteria": criteria})
            run_id = store.enqueue_run(conn, "search")
        stopped = Event()
        with capture_planner(case, stopped) as captures:
            discovery.discovery_run(run_id)
            screen_openings(run_id, stopped)
        with store.db() as conn:
            openings = conn.execute(f"""
                SELECT j.url, j.title, j.company, ({TO_REVIEW}) AS visible, {LOCATION_SCOPE} AS location_scope
                {JOBS}
                WHERE j.id IN (SELECT COALESCE(found.duplicate_of, found.id)
                    FROM discovery_leads l JOIN jobs found ON found.id=l.job_id
                    WHERE l.run_id=%s AND l.state='verified')
                ORDER BY j.url
            """, (run_id,)).fetchall()
            steps = conn.execute("SELECT step_id,state,error,payload FROM run_steps WHERE run_id=%s ORDER BY position",
                                 (run_id,)).fetchall()
            run_state = conn.execute("SELECT state FROM runs WHERE id=%s", (run_id,)).fetchone()["state"]
            verified_urls = None
            if run_state == "complete":
                leads = conn.execute("SELECT url FROM discovery_leads WHERE run_id=%s AND state='verified'", (run_id,))
                verified_urls = {row["url"] for row in leads}
        if verified_urls is not None:
            for path, saved in captures:
                saved["run_complete"] = True
                saved["expected"] = {"verified_leads": [lead["id"] for lead in saved["input"]["payload"]["leads"]
                                                       if lead["url"] in verified_urls]}
                write_json(path, saved)

    return {"openings": openings, "planner_requests": len(captures), "run_state": run_state,
            "searches_used": sum(len(step["payload"].get("searches", ())) for step in steps
                                 if step["step_id"].startswith("agent:step:")),
            "inspections_used": next((step["payload"].get("inspected", 0) for step in steps
                                      if step["step_id"] == discovery_leads._PAGE_INSPECTIONS), 0),
            "source_issues": [step["step_id"] for step in steps if step["state"] in {"error", "partial"}],
            "empty_bad_replies": sum(bool(step["error"]) for step in steps
                                     if step["step_id"].startswith("agent:step:") and step["state"] == "ok")}


def score(_case, output):
    openings = output["openings"]
    status = ({"current": "complete"} if output["run_state"] == "complete" else
              {"current": "unavailable", "status": "incomplete", "error": output["run_state"]})
    return {**output, **status,
            "verified_openings": len(openings), "visible_openings": sum(bool(row["visible"]) for row in openings),
            "eligible_openings": sum(row["location_scope"] == "eligible" for row in openings),
            "visible_eligible_openings": sum(bool(row["visible"]) and row["location_scope"] == "eligible"
                                             for row in openings)}


def summary(rows):
    fields = ("searches_used", "inspections_used", "verified_openings", "visible_openings", "eligible_openings",
              "visible_eligible_openings")
    comparable = [row for row in rows if completed(row)]
    return {"primary_errors": 0, "secondary_errors": 0, "primary_denominator": 0, "secondary_denominator": 0,
            "yield": {field: sum(row[field] for row in comparable) for field in fields} if comparable else {}}


def markdown_details(report, _amount, whole):
    lines = []
    lines.extend(["", "| Brief | Searches | Inspections | Verified | Visible | Location eligible | Visible and eligible | Wall clock ms |",
                  "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"])
    for row in report["items"]:
        if "verified_openings" in row:
            lines.append(f"| {row['id']} | {row['searches_used']} | {row['inspections_used']} | "
                         f"{row['verified_openings']} | {row['visible_openings']} | {row['eligible_openings']} | "
                         f"{row['visible_eligible_openings']} | {whole(row['elapsed_ms'])} |")
    return lines
