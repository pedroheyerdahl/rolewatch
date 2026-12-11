import json
import sys
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from datetime import datetime, timedelta, UTC
from subprocess import STDOUT, Popen
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from tests.search_fixtures import POSTING, expire_claims, process_next

from rolewatch import screening_runs
from rolewatch import api, description_facts, discovery_leads, exa_client, graph, store, worker
from rolewatch.posting_facts import PostingFacts
from rolewatch.queues import SCREENING_INPUT
from rolewatch.config import OPENAI_MODEL
from rolewatch.paid_usage import PaidUsageLimit, replay_provider_calls
from tests.screening_cases import DEMO_PROFILE, screening_postings


def test_worker_schedules_board_refresh_separately_from_maintenance(workspace_database, monkeypatch):
    pending = SimpleNamespace(done=lambda: False)
    executor = SimpleNamespace(submit=Mock(return_value=pending))
    monkeypatch.setattr(worker, "schedule_check_period", Mock(side_effect=[0, 1]))
    monkeypatch.setattr(worker, "time", SimpleNamespace(sleep=Mock(side_effect=[None, CancelledError()])))

    with pytest.raises(CancelledError):
        worker.worker_loop(uuid4(), executor, executor, None, False, 0)

    scheduled = [call.args[1] for call in executor.submit.call_args_list]
    assert scheduled.count(worker.maintenance_tick) == 1
    assert scheduled.count(worker.index_store.refresh_board_facts) == 1


def test_lease_heartbeat_renews_a_run_while_the_worker_loop_is_busy(workspace_database, monkeypatch):
    with store.db() as conn:
        store.enqueue_run(conn, "live")
    owner = uuid4()
    with store.db(control=True) as conn:
        screening_runs.claim_run(conn, owner)
        conn.execute("UPDATE runs SET lease_expires_at=now()+interval '1 second'")
    monkeypatch.setattr(worker, "SCHEDULE_CHECK_SECONDS", 0.05)

    with worker.lease_heartbeat(owner):
        sleep(0.5)

    with store.db(control=True) as conn:
        left = conn.execute("SELECT lease_expires_at-now() AS left FROM runs").fetchone()["left"]
    assert left > timedelta(seconds=20)


def test_run_recovery_waits_for_the_claimed_row_and_rejects_late_writes(workspace_database):
    with store.db() as conn:
        run_id = store.enqueue_run(conn, "live")
    owner = uuid4()
    with store.db(control=True) as conn:
        claim = screening_runs.claim_run(conn, owner)
        conn.execute("UPDATE runs SET lease_expires_at=now()+interval '1 second'")
    with store.bind_run_claim(claim["claim_id"]), store.db() as writing:
        store.check_run_cancelled(writing, run_id, lock=True)
        screening_runs.save_run_step(writing, run_id, "committing", "Board")
        writing.execute("SELECT pg_sleep(1)")
        worker.maintenance_tick()
        with store.db(control=True) as conn:
            assert screening_runs.claim_run(conn, uuid4()) is None

    with store.db(control=True) as conn:
        screening_runs.renew_leases(conn, owner)
    with store.bind_run_claim(claim["claim_id"]), store.db() as conn, pytest.raises(CancelledError):
        store.check_run_cancelled(conn, run_id, lock=True)
    worker.maintenance_tick()
    with store.db(control=True) as conn:
        resumed = screening_runs.claim_run(conn, uuid4())
    assert resumed["id"] == run_id and resumed["claim_id"] != claim["claim_id"]
    assert resumed["collection_started_at"] == claim["collection_started_at"]
    with store.bind_run_claim(claim["claim_id"]), store.db() as conn, pytest.raises(CancelledError):
        screening_runs.mark_run_failed(conn, run_id)


@contextmanager
def worker_process(code, log_path):
    with log_path.open("w") as out:
        process = Popen([sys.executable, "-c", code], stdout=out, stderr=STDOUT)
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)


def wait_for_database(predicate, *logs):
    deadline = monotonic() + 15
    while monotonic() < deadline:
        with store.db(control=True) as conn:
            if predicate(conn):
                return
        sleep(0.05)
    pytest.fail("\n".join(log.read_text()[-4000:] for log in logs))


def test_two_worker_processes_claim_runs_assessments_and_invite_once(disposable_database, hosted_worker_email, monkeypatch,
                                                                     tmp_path):
    from tests.db.test_workspace_isolation import new_workspace
    from tests.search_fixtures import POSTING

    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    monkeypatch.setenv("ROLEWATCH_INVITE_ONLY", "true")
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_queue_0")
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    workspaces = [new_workspace(f"user_queue_{index}") for index in range(10)]
    store.record_invite_request("visitor@example.test")
    with store.db(control=True) as conn:
        conn.execute("""CREATE TABLE deliveries(email text NOT NULL);
            CREATE TABLE worker_ready(pid integer PRIMARY KEY);
            CREATE TABLE worker_gate(open boolean NOT NULL);
            INSERT INTO worker_gate VALUES (false)""")
    for workspace in workspaces:
        with store.bind_workspace(workspace), store.db() as conn:
            store.add_source(conn, "Fixture", "lever", "https://api.lever.co/v0/postings/fixture")
            run_id = store.enqueue_run(conn, "live")
            assert store.version_posting(conn, POSTING, {"facts": [], "languages": []}, run_id)
            store.record_presence(conn, "fixture", [store.posting_id(POSTING)])

    code = """
import os
from time import sleep
from rolewatch import description_facts, store, worker
from rolewatch.posting_facts import PostingFacts

def collect(_source):
    sleep(0.25)
    return []

def send(_admin, email):
    # A separate connection can lock the invite row while the provider call is in flight.
    with store.db(control=True) as conn:
        conn.execute('SELECT email FROM rolewatch_control.invite_requests WHERE email=%s FOR UPDATE NOWAIT',(email,))
        conn.execute('INSERT INTO deliveries VALUES (%s)', (email,))
    sleep(0.3)
    return True

worker.collect = collect
worker.send_invite_request_email = send
worker.stops.send_stop_alert_email = lambda *_: True
description_facts.extract = lambda _posting, _step: (PostingFacts(), {})
with store.db(control=True) as conn:
    conn.execute('INSERT INTO worker_ready VALUES (%s)', (os.getpid(),))
while True:
    with store.db(control=True) as conn:
        if conn.execute('SELECT open FROM worker_gate').fetchone()['open']:
            break
    sleep(0.05)
worker.main()
"""
    first_log, second_log = (tmp_path / name for name in ("first.log", "second.log"))
    with worker_process(code, first_log), worker_process(code, second_log):
        wait_for_database(lambda conn: conn.execute("SELECT count(*) AS n FROM worker_ready").fetchone()["n"] == 2,
                          first_log, second_log)
        with store.db(control=True) as conn:
            conn.execute("UPDATE worker_gate SET open=true")
        wait_for_database(lambda conn: conn.execute("SELECT count(*) AS n FROM runs WHERE state='complete'")
                          .fetchone()["n"] == len(workspaces), first_log, second_log)
        claimed = []
        for log in (first_log, second_log):
            events = (json.loads(line) for line in log.read_text().splitlines() if line.startswith("{"))
            run_ids = [event["run_id"] for event in events if event["message"] == "run_claimed"]
            assert run_ids
            claimed.extend(run_ids)
        assert len(claimed) == len(set(claimed)) == len(workspaces)
        with store.db(control=True) as conn:
            assert conn.execute("SELECT DISTINCT attempts,state FROM assessments").fetchall() == [
                {"attempts": 1, "state": "complete"},
            ]
            assert conn.execute("SELECT email FROM deliveries").fetchall() == [{"email": "visitor@example.test"}]
            assert conn.execute("SELECT notification_due_at FROM rolewatch_control.invite_requests").fetchone() == {
                "notification_due_at": None,
            }


def test_worker_process_death_resumes_from_committed_run_steps(workspace_database, tmp_path):
    with store.db() as conn:
        run_id = store.enqueue_run(conn, "live")
        for name in ("finished", "interrupted"):
            store.add_source(conn, name, "lever", f"https://api.lever.co/v0/postings/{name}")
    first_log = tmp_path / "original.log"
    with worker_process("""
from datetime import timedelta
from time import sleep
from rolewatch import screening_runs, worker

def collect(source):
    if source["name"] == "interrupted":
        sleep(60)
    return []

screening_runs.LEASE_DURATION = timedelta(seconds=3)
worker.SCHEDULE_CHECK_SECONDS = 1
worker.collect = collect
worker.main()
""", first_log) as original:
        wait_for_database(lambda conn: conn.execute("SELECT 1 FROM run_steps WHERE name='finished'").fetchone(), first_log)
        original.kill()
        original.wait(timeout=5)
    second_log = tmp_path / "replacement.log"
    with worker_process("""
from rolewatch import worker

def collect(source):
    assert source["name"] == "interrupted", "Completed board was fetched again"
    return []

worker.SCHEDULE_CHECK_SECONDS = 1
worker.collect = collect
worker.main()
""", second_log):
        wait_for_database(lambda conn: conn.execute("SELECT 1 FROM runs WHERE state='complete'").fetchone(), second_log)
    with store.db() as conn:
        assert conn.execute("SELECT id,state FROM runs").fetchone() == {"id": run_id, "state": "complete"}
        assert conn.execute("SELECT name,state FROM run_steps ORDER BY position").fetchall() == [
            {"name": "finished", "state": "ok"}, {"name": "interrupted", "state": "ok"},
        ]


def test_a_slow_assessment_leaves_room_for_another_workspace(disposable_database, monkeypatch, token, hosted_worker_email,
                                                             profile):
    from tests.db.test_workspace_isolation import new_workspace
    from tests.search_fixtures import POSTING

    slow, next_workspace = (new_workspace(f"user_{name}") for name in ("slow", "next"))

    def queue(workspace):
        with store.bind_workspace(workspace), store.db() as conn:
            run_id = store.enqueue_run(conn, "live")
            assert store.version_posting(conn, POSTING, profile, run_id)
            store.record_presence(conn, "fixture", [store.posting_id(POSTING)])
            screening_runs.settle_run(conn, run_id, collected=True)

    queue(slow)
    started, release, next_started, stop = Event(), Event(), Event(), Event()

    def assess(task, _, *, attempt):
        if task["workspace_id"] == slow:
            started.set()
            assert release.wait(8)
        else:
            assert not release.is_set()
            next_started.set()

    def tick(_):
        if stop.wait(0.05):
            raise StopIteration

    monkeypatch.setattr(worker, "process_assessment", assess)
    monkeypatch.setattr(worker, "time", SimpleNamespace(sleep=tick))
    with ThreadPoolExecutor(max_workers=1) as process:
        running = process.submit(worker.main)
        try:
            assert started.wait(4)
            queue(next_workspace)
            assert next_started.wait(3)
        finally:
            stop.set()
            release.set()
        with pytest.raises(StopIteration):
            running.result(timeout=5)


def test_a_draining_worker_starts_no_work_and_exits(disposable_database, monkeypatch, token, hosted_worker_email, profile):
    from tests.db.test_workspace_isolation import new_workspace
    from tests.search_fixtures import POSTING

    workspace = new_workspace("user_drained")
    with store.bind_workspace(workspace), store.db() as conn:
        run_id = store.enqueue_run(conn, "live")
        assert store.version_posting(conn, POSTING, profile, run_id)
        store.record_presence(conn, "fixture", [store.posting_id(POSTING)])
        screening_runs.settle_run(conn, run_id, collected=True)
    monkeypatch.setattr(store, "_worker_draining", Event())
    monkeypatch.setattr(worker, "process_assessment", lambda *_args, **_kwargs: pytest.fail("A drained worker assessed"))
    store.drain_worker()
    with ThreadPoolExecutor(max_workers=1) as process:
        assert process.submit(worker.main).result(timeout=10) is None
    with store.db(control=True) as conn:
        assert conn.execute("SELECT count(*) AS n FROM rolewatch_index.crawl_runs").fetchone()["n"] == 0


def test_the_worker_searches_a_companys_headquarters_once_for_every_workspace(workspace_database, monkeypatch, exa_transport):
    from rolewatch import employer

    monkeypatch.setenv("EXA_API_KEY", "fixture")
    exa_transport.body = (b'{"results":[{"url":"https://fixture.com/contact","text":"Headquarters in Brazil"}],'
                          b'"costDollars":{"total":0.007}}')
    posting = {"key": "lever:fixture:1", "company": "Fixture", "title": "Engineer", "url": "https://jobs.lever.co/fixture/1"}
    for number in ("1", "2"):
        found, issue = employer.research({**posting, "url": posting["url"][:-1] + number}, need_employer=True,
                                         need_hiring_area=False, pages=worker.EMPLOYER_PAGES)
        assert issue is None
        assert [source["url"] for source in found] == ["https://fixture.com/contact"]
    assert len(exa_transport.requests) == 1
    with store.db(control=True) as conn:
        assert conn.execute("SELECT count(*) AS n FROM rolewatch_index.employer_pages").fetchone()["n"] == 1


def test_expired_assessment_cannot_renew_write_or_start_research(workspace_database, monkeypatch, profile, exa_transport):
    from rolewatch import employer
    from tests.search_fixtures import POSTING

    posting = {**POSTING, "url": f"https://jobs.lever.co/lease-fixture/{uuid4()}"}
    with store.db() as conn:
        run = store.enqueue_run(conn, "live")
        assert store.version_posting(conn, posting, profile, run)
        store.record_presence(conn, "fixture", [store.posting_id(posting)])
        screening_runs.settle_run(conn, run, collected=True)
    owner = uuid4()
    with store.db(control=True) as conn:
        original, = screening_runs.claim_assessments(conn, owner)
        conn.execute("UPDATE assessments SET lease_expires_at=now()+interval '1 second'")
        screening_runs.renew_leases(conn, owner)
        assert conn.execute("SELECT lease_expires_at>now()+interval '25 seconds' AS renewed "
                            "FROM assessments").fetchone()["renewed"]

    monkeypatch.setenv("EXA_API_KEY", "fixture")
    exa_transport.body = b'{"results":[],"costDollars":{"total":0.007}}'
    replacements = []

    def resume_model(_, *, context):
        with store.db() as conn:
            conn.execute("UPDATE assessments SET lease_expires_at=now()-interval '1 second'")
        worker.maintenance_tick()
        with store.db(control=True) as conn:
            replacements.extend(screening_runs.claim_assessments(conn, owner))
        employer.research(posting, need_employer=True, need_hiring_area=True)
        pytest.fail("The expired assessment started research")

    worker.assess(original, SimpleNamespace(invoke=resume_model))
    (replacement,) = replacements
    assert replacement["claim_id"] != original["claim_id"]
    assert not exa_transport.requests
    with store.db() as conn:
        assert not conn.execute("SELECT 1 FROM rolewatch_control.provider_usage").fetchone()
        screening_runs.record_assessment_result(conn, original, {"outcome": "excluded"})
        screening_runs.record_assessment_failure(conn, original, TimeoutError("stale"))
        assert conn.execute("SELECT state,attempts,result,error FROM assessments").fetchone() == {
            "state": "running", "attempts": 2, "result": None, "error": None,
        }
        screening_runs.record_assessment_result(conn, replacement, {"outcome": "strong"})
        assert conn.execute("SELECT state,result FROM assessments").fetchone() == {
            "state": "complete", "result": {"outcome": "strong"},
        }


def test_a_block_during_screening_requeues_without_spending_an_attempt(workspace_database, profile):
    from tests.search_fixtures import POSTING

    with store.db() as conn:
        run_id = store.enqueue_run(conn, "live")
        assert store.version_posting(conn, POSTING, profile, run_id)
        store.record_presence(conn, "fixture", [store.posting_id(POSTING)])
        screening_runs.settle_run(conn, run_id, collected=True)
    owner = uuid4()
    with store.db(control=True) as conn:
        task, = screening_runs.claim_assessments(conn, owner)

    def block(_, *, context):
        with store.db(control=True) as conn:
            conn.execute("UPDATE rolewatch_control.workspaces SET blocked_at=now()")
        return {"result": {"outcome": "strong"}}

    worker.assess(task, SimpleNamespace(invoke=block))
    with store.db(control=True) as conn:
        assert conn.execute("SELECT state,attempts,result FROM assessments").fetchone() == {
            "state": "queued", "attempts": 0, "result": None,
        }
        assert not screening_runs.claim_assessments(conn, owner)
        conn.execute("UPDATE rolewatch_control.workspaces SET blocked_at=NULL")
        restarted, = screening_runs.claim_assessments(conn, owner)
        assert restarted["attempt"] == 1


ROUTE_DUTY = "Own production agent workflows."
REMOTE_US = "This remote role hires only in the United States."
EMPTY_READING = {"work_options": [], "application_requirements": [],
                 "employment": {"employment_types": [], "local_payroll_only": None}, "pay": [],
                 "employer_hq_country": None, "required_languages": [], "role_level": None,
                 "duties_and_skills": {"statements": []}, "primary_work": [{"quote": ROUTE_DUTY}]}


def remote_option(quote, hiring_area):
    return {"mode": "remote", "area_quote": None, "hiring_area": hiring_area, "worksites": [], "attendance": None,
            "zone_words": None, "quote": quote}


@pytest.mark.parametrize(("path", "steps", "outcome", "state"), [
    ("board_pay", ["description_location", "description_facts"], "excluded", "complete"),
    ("board_location", ["description_location", "description_facts"], "excluded", "complete"),
    ("description_location", ["description_location", "description_facts"], "excluded", "complete"),
    ("retain", ["description_location", "description_facts", "screening_fit"], "plausible", "complete"),
    ("retain_cached_location", ["description_facts", "screening_fit"], "plausible", "complete"),
    ("other_work", ["description_location", "description_facts", "screening_fit"], "excluded", "complete"),
    ("research", ["description_location", "description_facts", "eligibility_research", "research_facts",
                  "screening_fit"], "plausible", "complete"),
    ("daily_limit", ["description_location", "description_facts", "screening_fit"], None, "queued"),
    ("lifetime_limit", ["description_location", "description_facts", "screening_fit"], "needs_review", "complete"),
    ("description_error", ["description_location", "description_facts"], None, "queued"),
    ("fit_interrupted", ["description_location", "description_facts", "screening_fit"], None, "queued"),
])
def test_funnel_screening_route(workspace_database, monkeypatch, path, steps, outcome, state):  # noqa: C901
    """Each stage of the funnel through the worker: what it calls, what it saves, and how a failure is retried."""
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    # The replayed location reply stands in for the model on any text, so the description is not silent.
    monkeypatch.setattr(description_facts, "location_silent", lambda _posting: False)
    if path == "research":
        monkeypatch.setenv("EXA_API_KEY", "stub")
    raw = {"workplaceType": "remote"}
    if path == "board_pay":
        raw["salaryRange"] = {"min": 85000, "max": 85000, "currency": "USD", "interval": "per-year-salary"}
    if path == "board_location":
        raw["categories"] = {"location": "Singapore"}
    description = ROUTE_DUTY + ("\n" + REMOTE_US if path == "description_location" else "")
    # A posting with no board or form reader, so research reads the employer's own site.
    posting = {"key": f"{'web' if path == 'research' else 'lever'}:fixture:route", "title": "AI Engineer",
               "company": "Fixture", "url": "https://fixture.com/jobs/route", "location": "Remote",
               "description": description, "salary": "Not disclosed", "raw": raw}
    with store.db() as conn:
        run_id = store.enqueue_run(conn, "rescreen")
        assert store.version_posting(conn, posting, DEMO_PROFILE, run_id)
        store.record_presence(conn, "fixture", [store.posting_id(posting)])
        screening_runs.settle_run(conn, run_id, collected=True)

    if path == "retain_cached_location":
        from rolewatch.ai_steps import digests
        step = description_facts.LOCATION_STEP
        store.save_posting_facts(digests((step,))[step], description_facts.read_key(posting), PostingFacts())

    limit = PaidUsageLimit("OpenAI daily allowance used", datetime.now(UTC).date(), reason="shared_openai")
    seen = []

    def observe(provider, step, request, _maximum, _live_call):
        seen.append(step)
        if step == "description_location":
            work_options = [remote_option(REMOTE_US, ["United States"])] if path == "description_location" else []
            parsed = {"work_options": work_options}
        elif step == "description_facts":
            if path == "description_error" and seen.count(step) == 1:
                raise OSError("Luna connection lost")
            parsed = EMPTY_READING
        elif step == "eligibility_research":
            assert provider == "exa"
            parsed = {"results": [{"url": "https://fixture.com/careers", "text": "Remote anywhere in Brazil."}]}
        elif step == "research_facts":
            parsed = {"headquarters": None,
                      "work_options": [{**remote_option("Remote anywhere in Brazil.", ["Brazil"]), "source": 0}]}
        else:
            assert step == "screening_fit"
            if path == "daily_limit" and seen.count(step) == 1:
                raise limit
            if path == "lifetime_limit":
                raise PaidUsageLimit("Lifetime allowance used", None, reason="account_lifetime")
            if path == "fit_interrupted" and seen.count(step) == 1:
                raise CancelledError
            other = path == "other_work"
            parsed = {"outcome": "excluded" if other else "plausible", "reason": "The role's primary work was read.",
                      "evidence": [{"quote": ROUTE_DUTY, "fact_ids": ["agents"]}], "uncertainties": [],
                      "primary_work": "other" if other else "target", "requirements_fit": "gaps",
                      "central_duty": ROUTE_DUTY, "profile_question": None}
        return {"parsed": parsed, "parsing_error": None, "input_tokens": 100, "output_tokens": 10,
                "dollars": 0, "latency_ms": 1, "raw": None, "raw_parsed_model": False, "raised": False}

    def assess_next():
        with store.db(control=True) as conn:
            task, = screening_runs.claim_assessments(conn, uuid4())
        with replay_provider_calls(observe, providers=("openai", "exa")):
            worker.assess(task, graph.build_graph())
        return task

    task = assess_next()
    with store.db() as conn:
        if path == "fit_interrupted":
            conn.execute("UPDATE assessments SET lease_expires_at=now() WHERE version=%s AND state='running'",
                         (task["version"],))
            assert screening_runs.requeue_expired_assessments(conn) == 1
        saved = conn.execute("""SELECT state,result,retry_at,attempts,claim_id,error FROM assessments
                             WHERE version=%s""", (task["version"],)).fetchone()
    assert seen == steps, saved["error"]
    assert (saved["state"], saved["claim_id"]) == (state, None), saved["error"]
    if outcome is None:
        assert saved["result"] is None
        if path == "daily_limit":
            # A shared daily allowance defers the opening without spending an attempt.
            assert saved["attempts"] == 0 and saved["retry_at"] == limit.retry_at
        else:
            assert saved["attempts"] == 1
        with store.db() as conn:
            conn.execute("UPDATE assessments SET retry_at=now() WHERE version=%s", (task["version"],))
        retry = assess_next()
        assert retry["version"] == task["version"] and retry["claim_id"] != task["claim_id"]
        # The description read is saved for every workspace, so only a failed read is made again.
        assert seen == [*steps, *(["description_facts"] if path == "description_error" else []), "screening_fit"]
        with store.db() as conn:
            saved = conn.execute("SELECT state,result FROM assessments").fetchone()
        assert saved["state"] == "complete"
        outcome = "plausible"
    result = saved["result"]
    assert result["outcome"] == outcome
    finished_fit = result["screening_stage"] == "fit" and path != "lifetime_limit"
    assert result.get("screening_model") == (OPENAI_MODEL if finished_fit else None)
    expected = {
        "board_pay": ("salary_minimum", "board_facts"),
        "board_location": ("residence", "board_facts"),
        "description_location": ("residence", "description_facts"),
    }.get(path)
    if expected:
        assert (result["screening_criterion"], result["screening_stage"]) == expected
        # A pay exclusion ends `check` before the location rules run.
        assert result["location_scope"] == ("excluded" if expected[0] == "residence" else "unknown")
    if path == "research":
        assert result["location_scope"] == "eligible"
        assert result["work_location"]["evidence"]["source_url"] == "https://fixture.com/careers"
    if path == "lifetime_limit":
        assert result["screening_issues"] == ["account_lifetime"]
        assert result["reason"] == "Full screening could not finish within the lifetime provider allowance."


@contextmanager
def screening_replay(monkeypatch, postings, *, headers=None):
    def assess_fit(_envelope, _facts):
        card = graph.result("strong", "The role matches the search brief.")
        return {**card, "primary_work": "unclear"}, None, 0

    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.setattr(description_facts, "extract", lambda _posting, _step: (PostingFacts(), {}))
    # The stand-in reads any text, so no description is silent here.
    monkeypatch.setattr(description_facts, "location_silent", lambda _posting: False)
    monkeypatch.setattr(graph, "assess_fit", assess_fit)
    monkeypatch.setattr(worker, "collect", lambda _: postings)
    monkeypatch.setattr(worker, "discovery_run", lambda _: None)
    monkeypatch.setattr(worker, "triage_titles", lambda *_: (set(), {}))
    with TestClient(api.app, headers=headers) as client, ThreadPoolExecutor(max_workers=1) as pool:
        with store.db() as conn:
            store.save_profile(conn, DEMO_PROFILE)
            store.add_source(conn, "Example", "lever", "https://api.lever.co/v0/postings/example")
        worker.maintenance_tick()
        yield client, pool


def test_worker_requeues_an_assessment_when_screening_policy_changes(workspace_database, monkeypatch):
    job_id = store.posting_id(POSTING)
    with screening_replay(monkeypatch, []) as (_, pool):
        with store.db() as conn, monkeypatch.context() as old:
            old.setattr(store, "POLICY", "previous-policy")
            run_id = store.enqueue_run(conn, "rescreen")
            assert store.version_posting(conn, POSTING, DEMO_PROFILE, run_id)
            store.record_presence(conn, "fixture", [job_id])
            prior = conn.execute(f"SELECT version,{SCREENING_INPUT} AS input FROM assessments a WHERE job_id=%s",
                                 (job_id,)).fetchone()
            # Board facts read under an earlier policy may be stale. The upgrade reads them again from the job.
            conn.execute("""UPDATE assessments SET input=jsonb_set(input,'{posting,board_facts}','{}')
                            WHERE job_id=%s""", (job_id,))
            screening_runs.settle_run(conn, run_id, collected=True)

        assert process_next(pool)
        with store.db() as conn:
            assessments = conn.execute(f"""SELECT a.*, {SCREENING_INPUT} AS input, j.current_version,
                j.previous_assessment_version FROM assessments a JOIN jobs j ON j.id=a.job_id WHERE a.job_id=%s""",
                                       (job_id,)).fetchall()
            saved = next(a for a in assessments if a["version"] == prior["version"])
            queued = next(a for a in assessments if a["version"] != prior["version"])
            assert saved["state"] == "superseded"
            assert queued["state"] == "queued" and queued["run_id"] == run_id
            assert queued["current_version"] == store.assessment_version(
                prior["input"]["posting"], prior["input"]["profile"], store.POLICY,
            ) == queued["version"]
            assert queued["input"]["policy"] == store.POLICY
            assert queued["result"] is None

        assert process_next(pool)
        with store.db() as conn:
            assert conn.execute("SELECT state FROM assessments WHERE version=%s",
                                (queued["version"],)).fetchone()["state"] == "complete"
            assert conn.execute("SELECT state FROM runs WHERE id=%s", (run_id,)).fetchone()["state"] == "complete"


def test_admin_allowance_releases_saved_screening_without_releasing_provider_hold(disposable_database, monkeypatch, token):
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    monkeypatch.delenv("ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT", raising=False)
    store.allow_workspace_email("alice@example.test")
    workspace, _ = store.provision_workspace("user_alice", "alice@example.test")
    postings = [job for job in screening_postings() if job["key"] in ("agent", "data")]
    with (store.bind_workspace(workspace),
          screening_replay(monkeypatch, postings, headers=token()) as (client, pool)):
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        assert process_next(pool)
        with store.db() as conn:
            day = conn.execute(f"SELECT {store.SCREENING_DAY} AS day").fetchone()["day"]
            # One posting reads both description groups and starts the fit step. The other reaches the account limit.
            conn.execute("INSERT INTO screening_usage(day,used) VALUES (%s,2497)", (day,))
        provider_limit = PaidUsageLimit("Shared OpenAI allowance used", day, reason="shared_openai")
        reset_at = provider_limit.retry_at
        provider_limit.retry_at += timedelta(minutes=5)
        invoke = Mock(side_effect=[provider_limit, {"raw": None}, {"raw": None}])
        evaluate = graph.assess_fit

        def screen(envelope, facts):
            graph.invoke_screening(graph.FitAssessment, "", {}, step="screening_fit", model=graph.FIT_MODEL)
            return evaluate(envelope, facts)

        monkeypatch.setattr(graph, "structured_model", lambda *_, **__: None)
        monkeypatch.setattr(graph, "invoke_openai", invoke)
        monkeypatch.setattr(graph, "assess_fit", screen)

        assert process_next(pool)
        assert not process_next(pool)
        run, = client.get("/api/runs").json()
        assert (run["phase"], run["screening_budget_deferred"]) == ("screening", 2)
        assert run["screening_daily_call_limit"] == 2500
        assert set(run["screening_budget_reasons"]) == {"account_screening", "shared_openai"}
        assert datetime.fromisoformat(run["screening_resumes_at"]) == reset_at
        with store.db() as conn:
            assert conn.execute("SELECT retry_at,attempts FROM assessments ORDER BY retry_at").fetchall() == [
                {"retry_at": reset_at, "attempts": 0},
                {"retry_at": provider_limit.retry_at, "attempts": 0},
            ]

        monkeypatch.setenv("ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT", "10000")
        worker.maintenance_tick()
        assert process_next(pool)
        run, = client.get("/api/runs").json()
        assert run["screening_daily_call_limit"] == 10_000
        assert run["screening_budget_deferred"] == 1
        assert run["screening_budget_reasons"] == ["shared_openai"]
        assert run["screening_resumes_at"] == provider_limit.retry_at.isoformat()

        with store.db() as conn:
            assert conn.execute("SELECT used FROM screening_usage WHERE day=%s", (day,)).fetchone()["used"] == 2503
            conn.execute("UPDATE screening_usage SET day=day-1")
            conn.execute("UPDATE assessments SET retry_at=now() WHERE retry_at=%s", (provider_limit.retry_at,))
        assert process_next(pool)
        run, = client.get("/api/runs").json()
        assert (run["screening_budget_deferred"], run["screening_budget_reasons"], run["screening_resumes_at"]) == (0, [], None)
        assert run["phase"] == "ready"
        with store.db() as conn:
            assert not conn.execute("SELECT 1 FROM assessments WHERE budget_deferred OR retry_at IS NOT NULL").fetchone()
        assert invoke.call_count == 3


def test_search_limits_rechecks_without_delaying_new_postings(workspace_database, monkeypatch):
    sample = next(job for job in screening_postings() if job["key"] == "agent")
    postings = [{**sample, "key": str(i), "url": f"{sample['url']}/{i}", "description": f"{sample['description']} Team {i}."}
                for i in range(screening_runs.CONCURRENT_ASSESSMENTS + 2)]
    with screening_replay(monkeypatch, postings) as (client, pool):
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        while process_next(pool):
            pass
        postings[:] = [{**job, "description": job["description"] + " Duties have changed."} for job in postings]
        postings.append(sample)
        evaluate = graph.assess_fit
        screened = []

        def screen(envelope, facts):
            graph.reserve_screening_call()
            screened.append(envelope["posting"]["key"])
            return evaluate(envelope, facts)

        monkeypatch.setattr(graph, "assess_fit", screen)
        # A recheck reads both groups of its changed description, then runs the fit step.
        monkeypatch.setattr(screening_runs, "DAILY_RUN_RECHECK_CALLS", 3)
        run_id = client.post("/api/runs", json={"kind": "search"}).json()["id"]
        assert process_next(pool)
        assert process_next(pool)
        assert screened == [sample["key"]]

        with store.db() as conn:
            last = conn.execute("""SELECT job_id FROM assessments WHERE run_id=%s AND state='queued'
                                   ORDER BY version DESC LIMIT 1""", (run_id,)).fetchone()["job_id"]
        assert client.patch(f"/api/jobs/{last}/application", json={"status": "Submitted"}).status_code == 200

        assert process_next(pool)
        assert process_next(pool)  # Discard the now-submitted job's obsolete recheck.
        assert not process_next(pool)  # Even the rechecks outside the claimed batch were deferred.
        assert len(screened) == 2
        run = next(row for row in client.get("/api/runs").json() if row["id"] == run_id)
        assert run["screening_budget_deferred"] == screening_runs.CONCURRENT_ASSESSMENTS and run["screening_budget_reasons"] == ["run_rechecks"]
        summary = client.get("/api/runs/latest?include_onboarding=true").json()
        assert not summary["search_running"]
        assert summary["search_in_progress"]

        next_run = client.post("/api/runs", json={"kind": "search"}).json()
        assert next_run["id"] != run_id
        assert process_next(pool)
        with store.db() as conn:
            conn.execute("UPDATE runs SET recheck_usage_day=recheck_usage_day-1 WHERE id=%s", (run_id,))
            conn.execute("UPDATE assessments SET retry_at=now() WHERE run_id=%s AND state='queued'", (run_id,))
        assert client.post("/api/runs", json={"kind": "search"}).json()["id"] == run_id
        assert process_next(pool)
        assert len(screened) == 3


def test_interrupted_research_restarts_without_reading_the_description_again(workspace_database, monkeypatch):
    from rolewatch import employer
    from rolewatch.posting_facts import Claim, Fact, WorkOption

    posting = next(job for job in screening_postings() if job["key"] == "agent")
    posting = {**posting, "url": "https://jobs.ashbyhq.com/northstar/fixture"}
    quote = "We hire remotely within Brazil."
    source = {"url": "https://northstar.example/careers", "text": quote}
    found = PostingFacts(work_options=Fact(claims=[Claim(value=WorkOption(mode="remote", hiring_area=["BR"]),
                                                         source="research", ref=source["url"], quote=quote)]))
    with screening_replay(monkeypatch, [posting]) as (client, pool):
        reads = Mock(side_effect=lambda _posting, _step: (PostingFacts(), {}))
        monkeypatch.setattr(description_facts, "extract", reads)
        fit = Mock(side_effect=graph.assess_fit)
        monkeypatch.setattr(graph, "assess_fit", fit)
        monkeypatch.setenv("EXA_API_KEY", "fixture")
        monkeypatch.setattr(employer, "_research", lambda *_: (source,))
        research = Mock(side_effect=[KeyboardInterrupt(), found])
        monkeypatch.setattr(employer, "research_facts", research)
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        assert process_next(pool)

        with pytest.raises(KeyboardInterrupt):
            process_next(pool)
        fit.assert_not_called()
        with store.db() as conn:
            assert conn.execute("SELECT state,attempts,result FROM assessments").fetchone() == {
                "state": "running", "attempts": 1, "result": None,
            }
            conn.execute("UPDATE assessments SET lease_expires_at=now() WHERE state='running'")
        worker.maintenance_tick()
        assert process_next(pool)
        # The saved description read serves the retry, so only research and the fit step run again.
        assert (reads.call_count, research.call_count, fit.call_count) == (2, 2, 1)
        with store.db() as conn:
            saved = conn.execute("SELECT state,attempts,result FROM assessments").fetchone()
        assert (saved["state"], saved["attempts"], saved["result"]["model_calls"]) == ("complete", 2, 1)
        assert saved["result"]["location_scope"] == "eligible"
        assert saved["result"]["work_location"]["evidence"]["quote"] == quote


@pytest.mark.parametrize(("kind", "category"), [
    ("search", "exa_billing"), ("search", "account_lifetime"), ("rescreen", "exa_billing"),
])
def test_exa_billing_limit_in_eligibility_keeps_match_and_marks_run_partial(
    workspace_database, monkeypatch, exa_transport, kind, category,
):
    posting = next(job for job in screening_postings() if job["key"] == "agent")
    posting = {**posting, "url": "https://jobs.ashbyhq.com/northstar/fixture"}
    with screening_replay(monkeypatch, [posting]) as (client, pool):
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        assert process_next(pool)
        if kind == "rescreen":
            assert process_next(pool)
            criteria = client.get("/api/criteria").json()
            assert client.put("/api/criteria", json={
                **criteria, "salary_minimum": (criteria["salary_minimum"] or 0) + 5000,
            }).status_code == 200
            assert process_next(pool)
        monkeypatch.setenv("EXA_API_KEY", "fixture")
        if category == "account_lifetime":
            reserve = Mock(side_effect=PaidUsageLimit("Lifetime budget reached", None, reason=category))
            monkeypatch.setattr(exa_client, "reserve_call", reserve)
        else:
            exa_transport.error = HTTPError("https://api.exa.ai/search", 402, "Billing details", {}, None)
        assert process_next(pool)
        if category == "account_lifetime":
            reserve.assert_called_once()
            assert not exa_transport.requests

        run, = [run for run in client.get("/api/runs").json() if run["kind"] == kind]
        assert (run["phase"], run["matches"]) == ("partial", 1)
        assert run["error"] == "Some sources or assessments failed."
        assert run["source_checks"] == int(kind == "search")
        assert run["source_failures"] == [{"name": "Screening follow-up", "stage": "screening",
                                           "category": category, "error": None}]


def test_cancelled_budget_deferred_screening_can_be_requeued(workspace_database, monkeypatch):
    def defer(_envelope, _facts):
        screening_runs.reserve_screening_call()

    posting = next(job for job in screening_postings() if job["key"] == "agent")
    with screening_replay(monkeypatch, [posting]) as (client, pool):
        run = client.post("/api/runs", json={"kind": "search"})
        assert run.status_code == 202
        assert process_next(pool)
        with monkeypatch.context() as limited:
            limited.setattr(screening_runs, "DAILY_SCREENING_CALLS", 1)
            screening_runs.reserve_screening_call()
            limited.setattr(graph, "assess_fit", defer)
            assert process_next(pool)
        with store.db() as conn:
            saved = conn.execute("SELECT version,state,budget_deferred,retry_at FROM assessments").fetchone()
            assert saved["state"] == "queued" and saved["budget_deferred"]
            assert saved["retry_at"] > datetime.now(UTC)
        assert client.post(f"/api/runs/{run.json()['id']}/cancel").status_code == 200

        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        while process_next(pool):
            pass
        with store.db() as conn:
            assert conn.execute("SELECT version,state FROM assessments").fetchall() == [
                {"version": saved["version"], "state": "complete"}
            ]


@pytest.mark.parametrize("settles", [True, False])
def test_screening_bounds_retries_when_another_paid_call_holds_the_budget(workspace_database, monkeypatch, settles):
    posting = next(job for job in screening_postings() if job["key"] == "agent")
    with screening_replay(monkeypatch, [posting]) as (client, pool):
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        assert process_next(pool)
        temporary_limit = PaidUsageLimit("Budget is reserved", None, reason="account_lifetime_pending")
        with monkeypatch.context() as pending:
            pending.setattr(graph, "assess_fit", Mock(side_effect=temporary_limit))
            assert process_next(pool)
            with store.db() as conn:
                assessment = conn.execute("SELECT state,attempts,retry_at,budget_deferred FROM assessments").fetchone()
                assert assessment["state"] == "queued"
                assert assessment["attempts"] == 1 and not assessment["budget_deferred"]
                assert assessment["retry_at"] > datetime.now(UTC)
                conn.execute("UPDATE assessments SET retry_at=now()")
            if not settles:
                for _ in range(1, screening_runs.MAX_ATTEMPTS):
                    assert process_next(pool)
                    with store.db() as conn:
                        conn.execute("UPDATE assessments SET retry_at=now() WHERE state='queued'")
                assert not process_next(pool)

        if settles:
            assert process_next(pool)
        run, = client.get("/api/runs").json()
        assert (run["phase"], run["matches"]) == (("ready", 1) if settles else ("partial", 0))
        with store.db() as conn:
            saved = conn.execute("SELECT state,result FROM assessments").fetchone()
        # An opening that passed every check stays visible for review when the fit step never finishes.
        assert (saved["state"], saved["result"]["outcome"]) == ("complete", "strong" if settles else "needs_review")


def test_worker_retires_obsolete_inputs_and_restores_input_when_requeued(workspace_database, monkeypatch):
    posting = next(job for job in screening_postings() if job["key"] == "agent")
    with screening_replay(monkeypatch, [posting]) as (client, pool):
        run = client.post("/api/runs", json={"kind": "search"})
        assert run.status_code == 202
        assert process_next(pool)
        assert client.post(f"/api/runs/{run.json()['id']}/cancel").status_code == 200
        with store.db() as conn:
            old = conn.execute("SELECT version,job_id,run_id,input FROM assessments").fetchone()
            conn.execute("UPDATE jobs SET previous_assessment_version=%s WHERE id=%s",
                         (old["version"], old["job_id"]))
            new_run = store.enqueue_run(conn, "live")
            changed = {**posting, "description": f"{posting['description']} Revised requirements."}
            assert store.version_posting(conn, changed, store.profile_data(conn), new_run)

        worker.maintain_workspace()
        with store.db() as conn:
            assert conn.execute("SELECT input FROM assessments WHERE version=%s",
                                (old["version"],)).fetchone()["input"] == old["input"]
            conn.execute("UPDATE jobs SET previous_assessment_version=NULL WHERE id=%s", (old["job_id"],))

        worker.maintain_workspace()
        with store.db() as conn:
            assert conn.execute("SELECT run_id,state,input FROM assessments WHERE version=%s",
                                (old["version"],)).fetchone() == {
                "run_id": old["run_id"], "state": "cancelled", "input": None,
            }
            assert store.version_posting(conn, posting, store.profile_data(conn), new_run)
            assert conn.execute("SELECT state,input FROM assessments WHERE version=%s",
                                (old["version"],)).fetchone() == {"state": "queued", "input": old["input"]}


@pytest.mark.parametrize("late", [False, True])
def test_experience_answer_can_improve_multiple_inbox_assessments(workspace_database, monkeypatch, late):
    posting = next(job for job in screening_postings() if job["key"] == "data")
    other = {**posting, "key": "another-data", "company": "Another employer",
             "url": "https://example.test/jobs/another-data"}
    job_id = store.posting_id(posting)
    other_id = store.posting_id(other)
    experience = "maintaining production APIs"
    question = {"experience": experience, "quote": posting["description"].splitlines()[0],
                "fact_id": graph.experience_fact_id(experience)}
    other_experience = "Maintaining  production APIs"
    other_question = {**question, "experience": other_experience, "fact_id": graph.experience_fact_id(other_experience)}

    def assess_fit(envelope, facts):
        if any(fact["text"] == "Experience with maintaining production APIs." for fact in facts):
            card = graph.result("strong", "The profile confirms the required experience.")
            return {**card, "primary_work": "target", "requirements_fit": "met"}, None, 0
        card = graph.result("needs_review", "The role requires production API maintenance.")
        card.update(primary_work="target", requirements_fit="unknown",
                    profile_question=question if envelope["posting"]["key"] == posting["key"] else other_question)
        return card, None, 0

    with screening_replay(monkeypatch, [posting, other]) as (client, pool):
        monkeypatch.setattr(graph, "assess_fit", assess_fit)
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        assert process_next(pool)
        if late:
            with store.db() as conn:
                conn.execute("UPDATE assessments SET retry_at=now()+interval '1 hour' WHERE job_id=%s", (other_id,))
        while process_next(pool):
            pass

        browse_path = "/api/jobs/browse?queue=review"
        inbox = client.get(browse_path).json()["jobs"]
        assert {job["id"] for job in inbox} == ({job_id} if late else {job_id, other_id})
        assert all(job["outcome"] == "needs_review" for job in inbox)
        detail = client.get(f"/api/jobs/{job_id}").json()
        assert detail["profile_question"] == question
        assert client.get(f"/api/jobs/{other_id}").json()["profile_question"] == (None if late else other_question)
        answer_url = f"/api/jobs/{job_id}/review"
        answer = {"decision": "yes", "version": detail["version"]}
        assert client.post(answer_url, json=answer).status_code == 200
        assert client.get(f"/api/jobs/{job_id}").json()["previous_assessment"]
        assert client.post(answer_url, json=answer).status_code == 409
        if late:
            with store.db() as conn:
                conn.execute("UPDATE assessments SET retry_at=NULL WHERE job_id=%s", (other_id,))
        while process_next(pool):
            pass

        inbox = client.get(browse_path).json()["jobs"]
        assert {job["id"]: job["outcome"] for job in inbox} == {job_id: "strong", other_id: "strong"}


@pytest.mark.parametrize(("board", "raw_location", "proof"), [
    ("ashby", {"location": "Singapore", "workplaceType": "Hybrid", "isRemote": True}, "Hybrid\nSingapore"),
    ("greenhouse", {"location": {"name": "Remote US"}}, "Remote US"),
])
def test_search_moves_saved_location_conflict_out_of_the_inbox(workspace_database, monkeypatch, board, raw_location, proof):
    from rolewatch.collector import _normalize

    board_url, job_url = {
        "ashby": ("https://api.ashbyhq.com/posting-api/job-board/example", "https://jobs.ashbyhq.com/example/engineer"),
        "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/example/jobs",
                       "https://job-boards.greenhouse.io/example/jobs/8201469003"),
    }[board]
    posting = _normalize({"kind": board, "url": board_url, "name": "Example"}, {
        **raw_location, "jobUrl": job_url, "title": "Software Engineer",
        "descriptionPlain": "Build production agent systems.", "content": "Build production agent systems.",
    })
    profile = {**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "work_arrangements": ["remote"]}}
    job_id = store.posting_id(posting)
    inbox_path = "/api/jobs/browse?queue=review"
    with screening_replay(monkeypatch, []) as (client, pool):
        with store.db() as conn, monkeypatch.context() as old:
            old.setattr(store, "POLICY", "previous-policy")
            store.save_profile(conn, profile)
            run_id = store.enqueue_run(conn, "search")
            assert store.version_posting(conn, posting, profile, run_id)
            store.record_presence(conn, "previous-discovery", [job_id])
            conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s", (Jsonb({
                "outcome": "strong", "primary_work": "target", "requirements_fit": "met", "location_scope": "unknown",
            }), job_id))
            conn.execute("UPDATE runs SET state='complete',finished_at=now() WHERE id=%s", (run_id,))

        assert [job_id] == [job["id"] for job in client.get(inbox_path).json()["jobs"]]
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        while process_next(pool):
            pass

        assert client.get(inbox_path).json()["jobs"] == []
        excluded, = client.get("/api/jobs/browse?queue=screened_out").json()["jobs"]
        assert excluded["id"] == job_id and excluded["fit"]["location"] == "excluded"
        detail = client.get(f"/api/jobs/{job_id}").json()
        assert detail["evidence"][0]["quote"] == proof


def test_search_preserves_review_acceptance_and_application_history(workspace_database, monkeypatch):
    postings = [job for job in screening_postings() if job["key"] in ("agent", "ambiguous")]
    ids = {job["key"]: store.posting_id(job) for job in postings}

    with screening_replay(monkeypatch, postings) as (client, pool):
        def drain():
            while process_next(pool):
                pass

        def detail(key):
            return client.get(f"/api/jobs/{ids[key]}").json()

        with monkeypatch.context() as old:
            old.setattr(store, "POLICY", "previous-policy")
            old.setattr(worker, "POLICY", store.POLICY)
            search = client.post("/api/runs", json={"kind": "search"})
            assert search.status_code == 202
            run_id = search.json()["id"]
            drain()
        # Leave an automatic check in the same run while the user keeps a reviewed job.
        with store.db() as conn:
            conn.execute("UPDATE assessments SET state='queued' WHERE job_id=%s", (ids["agent"],))
            conn.execute("""UPDATE assessments SET state='review',attempts=%s,result=result || %s WHERE job_id=%s""",
                         (screening_runs.MAX_ATTEMPTS, Jsonb({"outcome": "needs_review",
                          "review_question": "Can you meet the location requirement?"}), ids["ambiguous"]))
            conn.execute("UPDATE runs SET state='screening',finished_at=NULL WHERE id=%s", (run_id,))
        waiting = detail("ambiguous")
        assert waiting["review_pending"] and waiting["review_question"]
        assert ids["ambiguous"] in [job["id"] for job in client.get("/api/jobs/browse?queue=review").json()["jobs"]]
        assert client.put(f"/api/runs/{run_id}/screening", json={"paused": True}).status_code == 200
        response = client.post(f"/api/jobs/{ids['ambiguous']}/review", json={
            "decision": "accept", "version": waiting["version"],
        })
        assert response.status_code == 200
        assert not client.get("/api/runs/latest").json()["watching"]
        assert not process_next(pool)
        assert client.post(f"/api/runs/{run_id}/cancel").status_code == 200
        accepted = detail("ambiguous")
        assert accepted["outcome"] == "plausible" and not accepted["review_question"]

        assert client.put(f"/api/jobs/{ids['agent']}/application", json={"status": "Submitted"}).status_code == 200
        submitted_at = detail("agent")["status_changed_at"]
        assert submitted_at
        legacy = {**postings[0], "key": "web:example.test:legacy", "location": "San Francisco, United States"}
        legacy_id = store.posting_id(legacy)
        with store.db() as conn, monkeypatch.context() as old:
            old.setattr(store, "POLICY", "previous-policy")
            assert store.version_posting(conn, legacy, DEMO_PROFILE, run_id)
            store.record_presence(conn, "web:legacy", [legacy_id])
            conn.execute("UPDATE assessments SET state='complete', result=%s WHERE job_id=%s",
                         (Jsonb({"outcome": "strong", "location_scope": "unknown"}), legacy_id))
        old_version = client.get(f"/api/jobs/{legacy_id}").json()["version"]
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        drain()
        assert client.get("/api/runs").json()[0]["new_versions"] == 1
        rechecked = client.get(f"/api/jobs/{legacy_id}").json()
        assert rechecked["version"] != old_version and rechecked["location"] == legacy["location"]
        assert detail("ambiguous")["version"] == accepted["version"]
        tracked = detail("agent")
        assert (tracked["status"], tracked["status_changed_at"]) == ("Submitted", submitted_at)


@pytest.mark.parametrize("verify_leads", [False, True], ids=["watched-board", "verified-leads"])
def test_preferences_save_between_board_batches_queues_earlier_jobs(workspace_database, monkeypatch, verify_leads):
    from rolewatch.criteria import SearchCriteria
    from tests.search_fixtures import POSTING

    criteria = SearchCriteria(residence="BR", skills=["Build systems"]).model_dump()
    postings = [
        {**POSTING, "key": f"fixture:batch-{index}", "url": f"https://jobs.lever.co/batch-fixture/{index}",
         "raw": {"id": str(index)}}
        for index in range(2)
    ]
    with store.db() as conn:
        store.save_profile(conn, {"facts": [], "languages": [], "criteria": criteria})
        board = store.add_source(conn, "Batch board", "lever", "https://api.lever.co/v0/postings/batch-fixture")
        run_id = store.enqueue_run(conn, "live")
        conn.execute("UPDATE runs SET state='running' WHERE id=%s", (run_id,))
        run = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()
        leads = []
        if verify_leads:
            for index, posting in enumerate(postings):
                conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state)
                                VALUES (%s,%s,%s,'','test',%s,%s,'pending')""",
                             (run_id, posting["url"], posting["title"], Jsonb(board), str(index)))
                leads.append({"url": posting["url"], "requisition": str(index)})

    if verify_leads:
        module = discovery_leads
        monkeypatch.setattr(module, "BOARD_LEAD_BATCH_SIZE", 1)
        process = lambda: module._record_board_results(run_id, board, leads, postings, failure=None, ats_redirects={})
    else:
        module = worker
        monkeypatch.setattr(module, "BOARD_WRITE_BATCH_SIZE", 1)
        monkeypatch.setattr(module, "board_title_filter", lambda *_: lambda *_args, **_kwargs: set())
        monkeypatch.setattr(module, "collect_boards", lambda checks, *_args, **_kwargs: [
            (checks[0][0], 1, postings, None),
        ])
        process = lambda: module.source_run(run)

    first_batch, resume = Event(), Event()
    worker_db = module.db
    record_progress = screening_runs.record_run_progress
    committed_batch = False

    def note_progress(conn, current_run, **kwargs):
        nonlocal committed_batch
        record_progress(conn, current_run, **kwargs)
        if kwargs.get("new_versions") and not first_batch.is_set():
            committed_batch = True

    @contextmanager
    def pause_after_commit(*args, **kwargs):
        nonlocal committed_batch
        with worker_db(*args, **kwargs) as conn:
            yield conn
        if committed_batch:
            committed_batch = False
            first_batch.set()
            assert resume.wait(10)

    monkeypatch.setattr(screening_runs, "record_run_progress", note_progress)
    monkeypatch.setattr(module, "db", pause_after_commit)
    with TestClient(api.app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        processing = pool.submit(copy_context().run, process)
        try:
            assert first_batch.wait(3), "The first batch did not commit independently"
            assert client.put("/api/criteria", json={**criteria, "salary_minimum": 90000}).status_code == 200
            with store.db() as conn:
                assert conn.execute("SELECT 1 FROM runs WHERE kind='rescreen' AND state='queued'").fetchone()
                jobs = conn.execute("SELECT id FROM jobs").fetchall()
                assert jobs == [{"id": store.posting_id(postings[0])}]
        finally:
            resume.set()
        processing.result(timeout=10)

    with store.db() as conn:
        second = conn.execute(f"""SELECT {SCREENING_INPUT} AS input FROM jobs j
                                  JOIN assessments a ON a.version=j.current_version WHERE j.id=%s""",
                              (store.posting_id(postings[1]),)).fetchone()
        assert second["input"]["profile"]["criteria"]["salary_minimum"] == 90000
        assert conn.execute("SELECT new_versions FROM runs WHERE id=%s", (run_id,)).fetchone() == {"new_versions": 2}
        assert conn.execute("SELECT count(*) AS count FROM job_sources WHERE on_board").fetchone()["count"] == 2


def test_board_batch_replay_keeps_committed_progress_and_closes_only_after_full_read(workspace_database, monkeypatch):
    from rolewatch.criteria import SearchCriteria
    from tests.search_fixtures import POSTING

    criteria = SearchCriteria(residence="BR", skills=["Build systems"]).model_dump()
    postings = [
        {**POSTING, "key": f"fixture:replay-{index}", "url": f"https://example.test/replay/{index}"}
        for index in range(2)
    ]
    old = {**POSTING, "key": "fixture:old", "url": "https://example.test/old"}
    with store.db() as conn:
        profile = {"facts": [], "languages": [], "criteria": criteria}
        store.save_profile(conn, profile)
        board = store.add_source(conn, "Batch board", "lever", "https://api.lever.co/v0/postings/batch-fixture")
        previous_run = store.enqueue_run(conn, "live")
        store.version_posting(conn, old, profile, previous_run)
        store.record_presence(conn, board["id"], [store.posting_id(old)])
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (previous_run,))
        run_id = store.enqueue_run(conn, "live")
        conn.execute("UPDATE runs SET state='running' WHERE id=%s", (run_id,))
        run = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()

    monkeypatch.setattr(worker, "BOARD_WRITE_BATCH_SIZE", 1)
    monkeypatch.setattr(worker, "board_title_filter", lambda *_: lambda *_args, **_kwargs: set())
    monkeypatch.setattr(worker, "collect_boards", lambda checks, *_args, **_kwargs: [
        (checks[0][0], 1, postings, None),
    ])
    ingest_posting = worker.ingest_posting
    calls = 0

    def interrupt_second_posting(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        return ingest_posting(*args, **kwargs)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(worker, "ingest_posting", interrupt_second_posting)
        with pytest.raises(KeyboardInterrupt):
            worker.source_run(run)

    with store.db() as conn:
        assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (store.posting_id(old),)).fetchone() == {
            "on_board": True,
        }
        assert conn.execute("SELECT seen,new_versions FROM runs WHERE id=%s", (run_id,)).fetchone() == {
            "seen": 0, "new_versions": 1,
        }
        assert not conn.execute("SELECT 1 FROM run_steps WHERE run_id=%s", (run_id,)).fetchone()
        expire_claims(conn)
        run = screening_runs.claim_run(conn, uuid4())
    worker.source_run(run)
    with store.db() as conn:
        assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (store.posting_id(old),)).fetchone() == {
            "on_board": False,
        }
        progress = conn.execute("SELECT seen,new_versions FROM runs WHERE id=%s", (run_id,)).fetchone()
        assert (progress["seen"], progress["new_versions"]) == (2, 2)
        assert conn.execute("SELECT state FROM run_steps WHERE run_id=%s", (run_id,)).fetchall() == [{"state": "ok"}]
