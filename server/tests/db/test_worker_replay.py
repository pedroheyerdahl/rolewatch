import gc
import json
import sys
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from contextvars import copy_context
from datetime import datetime, UTC
from functools import partial
from subprocess import STDOUT, Popen
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import QueryCanceled
from psycopg.types.json import Jsonb

from tests.search_fixtures import (POSTING, cancel_search, claim_test_assessments, ingest_fixture, list_in_index,
                                   match_runs, new_workspace, process_next, record_presence, start_search,
                                   version_posting)

from rolewatch import paid_usage, screening_runs
from rolewatch import (api, application_facts, description_facts, exa_client, graph, index_match, index_text,
                       index_work, job_store, store, title_triage, worker, workspace_store)
from rolewatch.boards.application import Form
from rolewatch.posting_facts import PostingFacts
from rolewatch.queues import SCREENING_INPUT, SCREENING_TEXT
from rolewatch.config import OPENAI_MODEL
from rolewatch.paid_usage import INFERENCE_CEILING, PaidUsageLimit, replay_provider_calls
from tests.screening_cases import DEMO_PROFILE, screening_postings


def test_recovery_requeues_only_the_claims_of_an_owner_that_is_gone(workspace_database):
    with store.db() as conn:
        run_id = workspace_store.enqueue_run(conn, "search")
    with store.own_work() as owner:
        with store.db(control=True) as conn:
            claim = screening_runs.claim_run(conn, owner)
        # However long its process pauses, a live owner keeps its claim.
        worker.maintenance_tick()
        with store.bind_run_claim(claim["claim_id"]), store.db() as conn:
            store.check_run_cancelled(conn, run_id)
        worker.check_owner_alive(owner)
    # A worker whose session ends, as in a database restart, stops rather than claim work nobody owns.
    with pytest.raises(RuntimeError, match="lost its database session"):
        worker.check_owner_alive(owner)
    worker.maintenance_tick()
    with store.db(control=True) as conn:
        resumed = screening_runs.claim_run(conn, uuid4())
    assert resumed["id"] == run_id and resumed["claim_id"] != claim["claim_id"]


def test_a_worker_that_waits_too_long_for_a_connection_tries_again(workspace_database, monkeypatch):
    with store.db() as conn:
        run_id = workspace_store.enqueue_run(conn, "live")
    monkeypatch.setattr(store, "_worker_draining", Event())
    claimed = []
    monkeypatch.setattr(worker, "run_claimed", lambda run: claimed.append(run["id"]))
    with (store.own_work() as owner, store.connection_pool(max_size=1) as pool, store.bind_connection_pool(pool),
          ThreadPoolExecutor(max_workers=1) as runs):
        pool.timeout = .1
        busy = [pool.getconn()]

        def next_pass(_seconds):
            if busy:
                pool.putconn(busy.pop())
            else:
                store.drain_worker()

        monkeypatch.setattr(worker, "sleep", next_pass)
        worker.worker_loop(owner, [], runs, None, stop_work=lambda: None)
    assert claimed == [run_id]


def test_run_recovery_waits_for_the_claimed_row_and_rejects_late_writes(workspace_database):
    with store.db() as conn:
        run_id = workspace_store.enqueue_run(conn, "search")
    with store.db(control=True) as conn:
        claim = screening_runs.claim_run(conn, uuid4())  # An owner no session holds, as after its worker died.
    with store.bind_run_claim(claim["claim_id"]), store.db() as writing:
        store.check_run_cancelled(writing, run_id, lock=True)
        screening_runs.save_run_step(writing, run_id, "committing", "Board")
        worker.maintenance_tick()
        with store.db(control=True) as conn:
            assert screening_runs.claim_run(conn, uuid4()) is None

    worker.maintenance_tick()
    with store.bind_run_claim(claim["claim_id"]), store.db() as conn, pytest.raises(CancelledError):
        store.check_run_cancelled(conn, run_id, lock=True)
    worker.maintenance_tick()
    with store.db(control=True) as conn:
        resumed = screening_runs.claim_run(conn, uuid4())
    assert resumed["id"] == run_id and resumed["claim_id"] != claim["claim_id"]
    assert resumed["collection_started_at"] == claim["collection_started_at"]
    with store.bind_run_claim(claim["claim_id"]), store.db() as conn, pytest.raises(CancelledError):
        screening_runs.mark_run_failed(conn, run_id)
    with store.bind_run_claim(claim["claim_id"]), store.db() as conn, pytest.raises(CancelledError):
        screening_runs.claim_replays(conn, claim, set(), 1)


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


def test_two_worker_processes_claim_runs_assessments_and_emails_once(disposable_database, hosted_worker_email, monkeypatch,
                                                                     tmp_path):
    from tests.search_fixtures import POSTING

    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_queue_0")
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    workspaces = [new_workspace(f"user_queue_{index}") for index in range(10)]
    with store.db(control=True) as conn:
        conn.execute("""CREATE TABLE deliveries(email text NOT NULL);
            CREATE TABLE worker_ready(pid integer PRIMARY KEY);
            CREATE TABLE worker_gate(open boolean NOT NULL);
            INSERT INTO worker_gate VALUES (false)""")
        # Only this account has a first-matches email to send.
        conn.execute("""UPDATE rolewatch_control.workspaces
            SET first_matches_emailed_at=CASE WHEN id<>%(id)s THEN now() END,
                first_matches_email_due_at=CASE WHEN id=%(id)s THEN now() END""", {"id": workspaces[0]})
    for workspace in workspaces:
        with store.bind_workspace(workspace), store.db() as conn:
            run_id = workspace_store.enqueue_run(conn, "search")
            assert version_posting(conn, POSTING, {"facts": [], "languages": []}, run_id)
            record_presence(conn, [job_store.posting_id(POSTING)])

    code = """
import os
from time import sleep
from rolewatch import description_facts, graph, store, worker
from rolewatch.posting_facts import PostingFacts

def collect(_source):
    sleep(0.25)
    return []

def send(email, _locale):
    # A separate connection can lock the account while the provider call is in flight, once the runs beside it save.
    with store.db(control=True) as conn:
        conn.execute("SET LOCAL lock_timeout='5s'")
        conn.execute('SELECT id FROM rolewatch_control.workspaces WHERE email=%s FOR UPDATE',(email,))
        conn.execute('INSERT INTO deliveries VALUES (%s)', (email,))
    sleep(0.3)
    return True

# The slot lets one worker run at a time; the claims must still hold when two overlap, as after a lost session.
worker.worker_slot = store.own_work
worker.index_crawl.collect = collect
worker.send_first_matches_email = send
worker.stops.send_stop_alert_email = lambda *_: True
description_facts.extract = lambda _posting, _step: (PostingFacts(), {})
graph.assess_preference = lambda _envelope: (50, 0)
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
        # The emails go out on their own schedule, which the runs don't wait for.
        wait_for_database(lambda conn: conn.execute(
            "SELECT first_matches_emailed_at IS NOT NULL AS emailed FROM rolewatch_control.workspaces WHERE id=%s",
            (workspaces[0],)).fetchone()["emailed"], first_log, second_log)
        with store.db(control=True) as conn:
            assert conn.execute("SELECT DISTINCT attempts,state FROM assessments").fetchall() == [
                {"attempts": 1, "state": "complete"},
            ]
            assert conn.execute("SELECT email FROM deliveries").fetchall() == [{"email": "queue_0@example.test"}]


def test_a_slow_assessment_leaves_room_for_another_workspace(disposable_database, monkeypatch, token, hosted_worker_email,
                                                             profile):
    from tests.search_fixtures import POSTING

    slow, next_workspace = (new_workspace(f"user_{name}") for name in ("slow", "next"))

    def queue(workspace):
        with store.bind_workspace(workspace), store.db() as conn:
            run_id = workspace_store.enqueue_run(conn, "search")
            assert version_posting(conn, POSTING, profile, run_id)
            record_presence(conn, [job_store.posting_id(POSTING)])
            screening_runs.settle_run(conn, run_id, collected=True)

    queue(slow)
    started, release, next_started, stop = Event(), Event(), Event(), Event()

    def assess(_, *, context):
        if store.current_workspace_id() == slow:
            started.set()
            assert release.wait(8)
        else:
            assert not release.is_set()
            next_started.set()
        return {"result": {"outcome": "strong"}}

    def tick(_):
        if stop.wait(0.05):
            raise StopIteration

    monkeypatch.setattr(worker, "SCREENING_GRAPH", SimpleNamespace(invoke=assess))
    monkeypatch.setattr(worker, "sleep", tick)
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
    from tests.search_fixtures import POSTING

    workspace = new_workspace("user_drained")
    with store.bind_workspace(workspace), store.db() as conn:
        run_id = workspace_store.enqueue_run(conn, "search")
        assert version_posting(conn, POSTING, profile, run_id)
        record_presence(conn, [job_store.posting_id(POSTING)])
        screening_runs.settle_run(conn, run_id, collected=True)
    monkeypatch.setattr(store, "_worker_draining", Event())
    monkeypatch.setattr(worker, "assess", lambda *_args: pytest.fail("A drained worker assessed"))
    store.drain_worker()
    gc_state = gc.callbacks.copy(), gc.get_threshold()
    with ThreadPoolExecutor(max_workers=1) as process:
        for _ in range(2):
            assert process.submit(worker.main).result(timeout=10) is None
            assert (gc.callbacks, gc.get_threshold()) == gc_state
    with store.db(control=True) as conn:
        assert conn.execute("SELECT count(*) AS n FROM rolewatch_index.crawl_runs").fetchone()["n"] == 0


@pytest.mark.parametrize("release_fails", [False, True])
def test_sigterm_reports_the_search_handoff(workspace_database, monkeypatch, tmp_path, release_fails):
    monkeypatch.setenv("ROLEWATCH_CRAWL_SCOPES", "")
    with store.db() as conn:
        run_id = workspace_store.enqueue_run(conn, "search")
    first_log = tmp_path / "worker.log"
    claimed = tmp_path / "claimed"
    with worker_process(f"""
import signal
from pathlib import Path
from time import sleep
from rolewatch import screening_runs, store, worker

def collect(run):
    with store.db() as conn:
        screening_runs.save_run_step(conn, run['id'], 'collect', 'Board', state='running')
    Path({str(claimed)!r}).touch()
    while True:
        store.check_worker_stopping()
        sleep(.05)

def fail_release(*_):
    raise RuntimeError('injected claim release failure')

signal.signal(signal.SIGTERM, store.drain_worker)
if {release_fails!r}:
    screening_runs.requeue_claimed_run = fail_release
# Keep this replay limited to the search and the worker's actual drain loop.
worker.background_jobs = lambda *_: []
worker.process_run = collect
worker.main()
""", first_log) as process:
        wait_for_database(lambda _conn: claimed.exists(), first_log)
        with store.db() as conn:
            original = conn.execute("SELECT claim_id,collection_started_at FROM runs").fetchone()
        process.terminate()
        assert process.wait(timeout=15) == int(release_fails), first_log.read_text()

    outcome = 'failed' if release_fails else 'saved'
    assert any(f'"outcome":"{outcome}"' in line for line in first_log.read_text().splitlines()
               if '"message":"worker_drained"' in line)
    with store.db(control=True) as conn:
        if release_fails:
            assert 'injected claim release failure' in first_log.read_text()
            assert conn.execute("SELECT state,claim_id FROM runs").fetchone() == {
                "state": "running", "claim_id": original["claim_id"],
            }
        else:
            replacement = screening_runs.claim_run(conn, uuid4())
            assert replacement["id"] == run_id and replacement["claim_id"] != original["claim_id"]
            assert replacement["collection_started_at"] == original["collection_started_at"]
            assert conn.execute("SELECT state FROM run_steps WHERE run_id=%s", (run_id,)).fetchone()["state"] == "error"


@pytest.mark.parametrize("mode", ["ordinary", "final", "replay"])
def test_interrupted_assessment_is_claimable_without_losing_its_retry(workspace_database, profile, mode):
    replay = mode == "replay"
    prior = 0 if mode == "ordinary" else screening_runs.MAX_ATTEMPTS - 1
    with store.db() as conn:
        run_id = workspace_store.enqueue_run(conn, "rescreen" if replay else "search")
        assert version_posting(conn, POSTING, profile, run_id)
        record_presence(conn, [job_store.posting_id(POSTING)])
        conn.execute("UPDATE assessments SET attempts=%s,recheck=%s", (prior, replay))
        if not replay:
            screening_runs.settle_run(conn, run_id, collected=True)
    with store.db(control=True) as conn:
        if replay:
            run = screening_runs.claim_run(conn, uuid4())
        else:
            original, = screening_runs.claim_assessments(conn, uuid4())
    if replay:
        with store.db() as conn:
            original, = screening_runs.claim_replays(conn, run, set(), 1)

    started = []

    def interrupt(_, *, context):
        with store.db() as conn:
            started.append((context.final, conn.execute("SELECT attempts FROM assessments").fetchone()["attempts"]))
        stop_work()
        raise TimeoutError("Provider response arrived as the worker stopped")

    with store.stop_worker_work_on_exit() as stop_work:
        worker.assess(original, SimpleNamespace(invoke=interrupt), replay=replay)
    assert started == [(mode == "final", prior if replay else prior + 1)]
    with store.db() as conn:
        assert conn.execute("SELECT state,attempts,claim_id FROM assessments").fetchone() == {
            "state": "queued", "attempts": prior, "claim_id": None,
        }
        if replay:
            screening_runs.settle_run(conn, run_id, collected=True)
    with store.db(control=True) as conn:
        replacement, = screening_runs.claim_assessments(conn, uuid4())
        assert replacement["claim_id"] != original["claim_id"]
        assert replacement["attempt"] == prior + 1


def test_worker_shares_employer_pages_across_workspaces(workspace_database, monkeypatch, exa_transport):
    from rolewatch import employer

    def search(posting, workspace):
        with store.bind_workspace(workspace):
            return employer.research(posting)

    monkeypatch.setenv("EXA_API_KEY", "fixture")
    exa_transport.body = (b'{"results":[{"url":"https://fixture.com/contact","text":"Headquarters in Brazil"}],'
                          b'"costDollars":{"total":0.004}}')
    posting = {"key": "lever:fixture:1", "company": "Fixture", "title": "Engineer", "url": "https://jobs.lever.co/fixture/1"}
    first, second = (new_workspace(f"user_research_{name}") for name in ("first", "second"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        left = pool.submit(search, posting, first)
        right = pool.submit(search, posting | {"url": posting["url"][:-1] + "2"}, second)
        found, issue = left.result(timeout=60)
        assert right.result(timeout=60) == (found, None)
    assert not issue
    assert [source["url"] for source in found] == ["https://fixture.com/contact"]
    assert len(exa_transport.requests) == 1

    # Different titles share the same employer search for 15 days.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.employer_pages SET saved_at=now() - interval '14 days'")
    assert search(posting | {"title": "Designer"}, second) == (found, None)
    assert len(exa_transport.requests) == 1
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.employer_pages SET saved_at=now() - interval '16 days'")
    assert search(posting, second) == (found, None)
    assert len(exa_transport.requests) == 2
    other = posting | {"url": "https://jobs.lever.co/other-board/1"}
    assert search(other, second) == (found, None)
    assert len(exa_transport.requests) == 3

    third = posting | {"url": "https://jobs.lever.co/third-board/1"}
    with monkeypatch.context() as patch:
        post = Mock(side_effect=exa_client.ExaError("Temporary failure"))
        patch.setattr(exa_client, "post", post)
        assert search(third, second) == ((), "employer_research_unavailable")
        assert post.call_count == 1
    assert search(third, second) == (found, None)
    with monkeypatch.context() as patch:
        patch.setattr(store, "saved_employer_pages", Mock(side_effect=QueryCanceled()))
        assert search(posting, second) == ((), "employer_research_unavailable")
    assert len(exa_transport.requests) == 4


@pytest.mark.parametrize("change", [
    "UPDATE runs SET scheduled_for=now()", "UPDATE runs SET kind='rescreen'", "UPDATE assessments SET run_id=NULL",
])
def test_screening_nobody_waits_on_is_claimed_as_background_work(workspace_database, profile, change):
    from tests.search_fixtures import POSTING

    posting = {**POSTING, "url": f"https://jobs.lever.co/background-fixture/{uuid4()}"}
    with store.db() as conn:
        run = workspace_store.enqueue_run(conn, "search")
        assert version_posting(conn, posting, profile, run)
        record_presence(conn, [job_store.posting_id(posting)])
        screening_runs.settle_run(conn, run, collected=True)
        conn.execute(change)
    with store.db(control=True) as conn:
        task, = screening_runs.claim_assessments(conn, uuid4())
    assert task["background"] is True


def test_a_recovered_assessment_cannot_write_or_start_research(workspace_database, monkeypatch, profile, exa_transport):
    from rolewatch import employer
    from tests.search_fixtures import POSTING

    posting = {**POSTING, "url": f"https://jobs.lever.co/lease-fixture/{uuid4()}"}
    with store.db() as conn:
        run = workspace_store.enqueue_run(conn, "search")
        assert version_posting(conn, posting, profile, run)
        record_presence(conn, [job_store.posting_id(posting)])
        screening_runs.settle_run(conn, run, collected=True)
    owner = uuid4()  # An owner no session holds, so recovery requeues its claim.
    with store.db(control=True) as conn:
        original, = screening_runs.claim_assessments(conn, owner)
        assert original["background"] is False

    monkeypatch.setenv("EXA_API_KEY", "fixture")
    exa_transport.body = b'{"results":[],"costDollars":{"total":0.007}}'
    replacements = []

    def resume_model(_, *, context):
        with store.db() as conn:
            # The onboarding search stays on Standard even after an hour and a worker recovery.
            conn.execute("UPDATE runs SET collection_started_at=now()-interval '1 hour'")
        worker.maintenance_tick()
        with store.db(control=True) as conn:
            replacements.extend(screening_runs.claim_assessments(conn, owner))
        employer.research(posting)
        pytest.fail("The expired assessment started research")

    worker.assess(original, SimpleNamespace(invoke=resume_model))
    (replacement,) = replacements
    assert replacement["background"] is False
    assert replacement["claim_id"] != original["claim_id"]
    assert not exa_transport.requests
    with store.db() as conn:
        assert not conn.execute("SELECT 1 FROM rolewatch_control.provider_usage").fetchone()
        screening_runs.finish_assessment(conn, original, {"outcome": "excluded"})
        screening_runs.finish_assessment(conn, original, TimeoutError("stale"))
        assert not screening_runs.start_final_attempt(conn, original)
        screening_runs.requeue_claimed_assessment(conn, original)
        assert conn.execute("SELECT state,attempts,result,error FROM assessments").fetchone() == {
            "state": "running", "attempts": 2, "result": None, "error": None,
        }
        screening_runs.finish_assessment(conn, replacement, {"outcome": "strong"})
        assert conn.execute("SELECT state,result FROM assessments").fetchone() == {
            "state": "complete", "result": {"outcome": "strong"},
        }


def test_a_block_during_screening_requeues_without_spending_an_attempt(workspace_database, profile, caplog):
    from tests.search_fixtures import POSTING

    with store.db() as conn:
        run_id = workspace_store.enqueue_run(conn, "search")
        assert version_posting(conn, POSTING, profile, run_id)
        record_presence(conn, [job_store.posting_id(POSTING)])
        screening_runs.settle_run(conn, run_id, collected=True)
    owner = uuid4()
    with store.db(control=True) as conn:
        task, = screening_runs.claim_assessments(conn, owner)

    def block(_, *, context):
        with store.db(control=True) as conn:
            conn.execute("UPDATE rolewatch_control.workspaces SET blocked_at=now()")
        with pytest.raises(store.WorkspaceBlocked), paid_usage.shared_read():
            pytest.fail("Blocked work reached the shared budget")
        return {"result": {"outcome": "strong"}}

    worker.assess(task, SimpleNamespace(invoke=block))
    assert [r.outcome for r in caplog.records if getattr(r, "stage", None) == "assessment"] == ["deferred"]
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
                 "employer_hq_country": None, "role_level": None}


def remote_option(quote, hiring_area):
    return {"mode": "remote", "area_basis": "hiring", "area_quote": None, "zone_quote": None, "countries": [], "hiring_area": hiring_area, "worksites": [], "attendance": None,
            "zone_words": None, "quote": quote}


@pytest.mark.parametrize(("path", "steps", "outcome", "state"), [
    ("board_pay", ["description_location", "description_facts"], "excluded", "complete"),
    ("description_pay", ["description_location", "description_facts"], "excluded", "complete"),
    # A location that excludes the opening ends the description stage before the detail read.
    ("board_location", ["description_location"], "excluded", "complete"),
    ("description_location", ["description_location"], "excluded", "complete"),
    ("retain", ["description_location", "description_facts", "screening_fit", "preference_rank"], "plausible", "complete"),
    ("retain_cached_location", ["description_facts", "screening_fit", "preference_rank"], "plausible", "complete"),
    ("other_work", ["description_location", "description_facts", "screening_fit"], "excluded", "complete"),
    ("research", ["description_location", "description_facts", "eligibility_research", "research_facts",
                  "screening_fit", "preference_rank"], "plausible", "complete"),
    ("daily_limit", ["description_location", "description_facts", "screening_fit"], None, "queued"),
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
    pay_quote = "Base pay is USD 60,000 - 80,000 per year in every country we hire in."
    if path == "description_pay":
        description += "\n" + pay_quote
    # A posting with no board or form reader, so research reads the employer's own site.
    posting = {"key": f"{'web' if path == 'research' else 'lever'}:fixture:route", "title": "AI Engineer",
               "company": "Fixture", "url": "https://fixture.com/jobs/route", "location": "Remote",
               "description": description, "salary": "Not disclosed", "raw": raw}
    with store.db() as conn:
        run_id = workspace_store.enqueue_run(conn, "rescreen")
        profile = HQ_PROFILE if path == "research" else DEMO_PROFILE
        assert version_posting(conn, posting, profile, run_id)
        record_presence(conn, [job_store.posting_id(posting)])
        screening_runs.settle_run(conn, run_id, collected=True)

    if path == "retain_cached_location":
        with store.db() as conn:
            listed = job_store.screening_posting(list_in_index(conn, posting)[0])
        from rolewatch.ai_steps import digests
        step = description_facts.LOCATION_STEP
        store.save_posting_facts(digests((step,))[step], description_facts.read_key(listed, step), PostingFacts())

    limit = PaidUsageLimit("OpenAI daily allowance used", datetime.now(UTC).date(), reason=INFERENCE_CEILING)
    seen = []

    def observe(provider, step, request, _maximum, _live_call):
        seen.append(step)
        if step == "description_location":
            work_options = [remote_option(REMOTE_US, ["US"])] if path == "description_location" else []
            parsed = {"work_options": work_options}
        elif step == "description_facts":
            if path == "description_error" and seen.count(step) == 1:
                raise OSError("Luna connection lost")
            parsed = EMPTY_READING
            if path == "description_pay":
                parsed = {**parsed, "pay": [{"minimum": "60,000", "maximum": "80,000", "currency": "USD",
                                            "market": ["every country we hire in"], "quote": pay_quote}]}
        elif step == "eligibility_research":
            assert provider == "exa"
            parsed = {"results": [{"url": "https://fixture.com/careers", "text": "Headquartered in Brazil."}]}
        elif step == "research_facts":
            parsed = {"headquarters": {"quote": "Headquartered in Brazil.", "country": "Brazil", "source": 0}}
        elif step == "preference_rank":
            parsed = {"score": 50}
        else:
            assert step == "screening_fit"
            if path == "daily_limit" and seen.count(step) == 1:
                raise limit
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
            assert screening_runs.requeue_abandoned_assessments(conn) == 1
        saved = conn.execute("""SELECT state,result,retry_at,attempts,claim_id,error FROM assessments
                             WHERE version=%s""", (task["version"],)).fetchone()
    assert seen == steps, saved["error"]
    assert (saved["state"], saved["claim_id"]) == (state, None), saved["error"]
    if outcome is None:
        assert saved["result"] is None
        if path == "daily_limit":
            # A spending limit defers the opening without spending an attempt.
            assert saved["attempts"] == 0 and saved["retry_at"] == limit.retry_at
        else:
            assert saved["attempts"] == 1
        with store.db() as conn:
            conn.execute("UPDATE assessments SET retry_at=now() WHERE version=%s", (task["version"],))
        retry = assess_next()
        assert retry["version"] == task["version"] and retry["claim_id"] != task["claim_id"]
        # The description read is saved for every workspace, so only a failed read is made again.
        assert seen == [*steps, *(["description_facts"] if path == "description_error" else []), "screening_fit",
                        "preference_rank"]
        with store.db() as conn:
            saved = conn.execute("SELECT state,result FROM assessments").fetchone()
        assert saved["state"] == "complete"
        outcome = "plausible"
    result = saved["result"]
    assert result["outcome"] == outcome
    finished_fit = result["screening_stage"] == "fit"
    assert result.get("screening_model") == (OPENAI_MODEL if finished_fit else None)
    expected = {
        "board_pay": ("salary_minimum", "board_facts"),
        "description_pay": ("salary_minimum", "description_facts"),
        "board_location": ("residence", "board_facts"),
        "description_location": ("residence", "description_facts"),
    }.get(path)
    if expected:
        assert (result["screening_criterion"], result["screening_stage"]) == expected
        # A pay exclusion ends `check` before the location rules run.
        assert result["location_scope"] == ("excluded" if expected[0] == "residence" else "unknown")
    if path == "description_pay":
        with TestClient(api.app) as client:
            assert client.get("/api/jobs/browse?queue=review").raise_for_status().json()["jobs"] == []
            job, = client.get("/api/jobs/browse?queue=screened_out").raise_for_status().json()["jobs"]
            assert job["id"] == task["job_id"] and job["screening_criterion"] == "salary_minimum"
            detail = client.get(f"/api/jobs/{job['id']}").raise_for_status().json()
            assert detail["evidence"][0]["quote"] == pay_quote
    if path == "research":
        assert result["employer_hq_country"] == "BR"
        assert result["location_scope"] == "unknown"


@contextmanager
def screening_replay(monkeypatch, postings, *, headers=None, profile=DEMO_PROFILE):
    def assess_fit(_envelope, _facts):
        card = graph.result("strong", "The role matches the search brief.")
        return {**card, "primary_work": "unclear"}, None, 0

    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.setattr(description_facts, "extract", lambda _posting, _step: (PostingFacts(), {}))
    # The stand-in reads any text, so no description is silent here.
    monkeypatch.setattr(description_facts, "location_silent", lambda _posting: False)
    monkeypatch.setattr(graph, "assess_fit", assess_fit)
    monkeypatch.setattr(graph, "assess_preference", lambda _envelope: (50, 0))
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    monkeypatch.setattr(title_triage, "read_titles", lambda *_: (set(), {}))
    with TestClient(api.app, headers=headers) as client, ThreadPoolExecutor(max_workers=1) as pool:
        with store.db() as conn:
            workspace_store.save_profile(conn, profile)
            for posting in postings:
                list_in_index(conn, posting)
        worker.maintenance_tick()
        yield client, pool


@pytest.mark.parametrize("retired_target", [None, "absent", 185000], ids=["null", "absent", "populated"])
def test_worker_requeues_an_assessment_when_screening_policy_changes(workspace_database, monkeypatch, retired_target):
    job_id = job_store.posting_id(POSTING)
    current_profile = job_store.screening_profile(DEMO_PROFILE)
    snapshot = job_store.screening_profile(DEMO_PROFILE)
    if retired_target == "absent":
        del snapshot["criteria"]["salary_target"]
    else:
        snapshot["criteria"]["salary_target"] = retired_target
    with screening_replay(monkeypatch, []) as (_, pool):
        with store.db() as conn, monkeypatch.context() as old:
            old.setattr(job_store, "POLICY", "previous-policy")
            old.setattr(job_store, "screening_profile", lambda _: snapshot)
            run_id = workspace_store.enqueue_run(conn, "rescreen")
            assert version_posting(conn, POSTING, DEMO_PROFILE, run_id)
            record_presence(conn, [job_id])
            prior, = job_store.screening_inputs(conn, conn.execute(
                f"""SELECT version,{SCREENING_INPUT} AS input,{SCREENING_TEXT} AS description_body
                    FROM assessments a WHERE job_id=%s""", (job_id,)).fetchall())
            conn.execute("UPDATE assessments SET priority_requested=true WHERE job_id=%s", (job_id,))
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
            assert queued["priority_requested"]
            assert queued["current_version"] == job_store.assessment_version(
                job_store.with_board_facts(prior["input"]["posting"], conn=conn), current_profile, job_store.POLICY,
            ) == queued["version"]
            assert queued["input"]["profile"] == current_profile
            assert queued["input"]["policy"] == job_store.POLICY
            assert queued["result"] is None

        assert process_next(pool)
        with store.db() as conn:
            assert conn.execute("SELECT state FROM assessments WHERE version=%s",
                                (queued["version"],)).fetchone()["state"] == "complete"
            assert conn.execute("SELECT state FROM runs WHERE id=%s", (run_id,)).fetchone()["state"] == "complete"
            refresh = workspace_store.enqueue_run(conn, "search")
            assert ingest_fixture(conn, POSTING, DEMO_PROFILE, refresh) == (job_id, False)
            assert conn.execute("SELECT current_version FROM jobs WHERE id=%s", (job_id,)).fetchone() == {
                "current_version": queued["version"]}
            assert conn.execute("SELECT count(*) FROM assessments WHERE job_id=%s", (job_id,)).fetchone()["count"] == 2


@pytest.mark.parametrize(("outcome", "change"), [("plausible", "target_levels"), ("excluded", "target_levels"),
                                                ("plausible", "description")])
def test_screening_checkpoint_follows_the_inputs_that_changed(conn, monkeypatch, outcome, change):
    job_id = job_store.posting_id(POSTING)
    decision = {"outcome": outcome, "reason": "Existing screening result", "location_scope": "eligible",
                "requirements_fit": "gaps", "evidence": [], "model_calls": 2}
    rank = Mock(return_value=(78, 1))
    read_board = Mock(side_effect=AssertionError("A ranking-only check must use the saved decision"))
    monkeypatch.setattr(graph, "assess_preference", rank)
    monkeypatch.setattr(graph, "board_stage", read_board)
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    previous_run = workspace_store.enqueue_run(conn, "rescreen")
    assert version_posting(conn, POSTING, DEMO_PROFILE, previous_run)
    conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s", (Jsonb(decision), job_id))
    record_presence(conn, [job_id])
    screening_runs.settle_run(conn, previous_run, collected=True)
    run = workspace_store.enqueue_run(conn, "rescreen")
    posting = {**POSTING, "description": "Applicants must live in France."} if change == "description" else POSTING
    new_profile = ({**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "target_levels": ["senior"]}}
                   if change == "target_levels" else DEMO_PROFILE)
    assert version_posting(conn, posting, new_profile, run)
    screening_runs.settle_run(conn, run, collected=True)
    task, = claim_test_assessments(conn)
    if change == "description":
        assert screening_runs.prepare_assessment(conn, task)
        assert "checkpoint" not in task
        return
    worker.assess(task, graph.build_graph())
    result = conn.execute("SELECT a.result FROM jobs j JOIN assessments a ON a.version=j.current_version"
                          " WHERE j.id=%s", (job_id,)).fetchone()["result"]
    expected = {**decision, "model_calls": 0}
    if outcome == "plausible":
        expected.update(preference_score=78, model_calls=1)
        rank.assert_called_once()
    else:
        rank.assert_not_called()
    assert result == expected
    read_board.assert_not_called()


def test_concurrent_assessments_buy_one_reply_for_the_same_rank_input(workspace_database, monkeypatch):
    started, release = Event(), Event()
    provider = Mock()

    def request(*args, **kwargs):
        provider(*args, **kwargs)
        started.set()
        assert release.wait(5)
        return {"parsed": {"score": 65}, "parsing_error": None}

    monkeypatch.setattr(graph, "invoke_openai", request)
    profile = job_store.screening_profile(DEMO_PROFILE)
    envelope = {"posting": POSTING, "profile": profile}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(copy_context().run, graph.assess_preference, envelope)
        try:
            assert started.wait(5)
            second = pool.submit(copy_context().run, graph.assess_preference, envelope)
            with store.db(control=True) as control:
                for _ in range(100):
                    if control.execute("""SELECT EXISTS (SELECT FROM pg_locks WHERE locktype='advisory'
                                          AND NOT granted AND database=(SELECT oid FROM pg_database
                                          WHERE datname=current_database())) AS pending""").fetchone()["pending"]:
                        break
                    sleep(0.02)
                else:
                    pytest.fail("The second assessment did not wait for the first reply")
        finally:
            release.set()
        assert first.result(timeout=5) == (65, 1)
        assert second.result(timeout=5) == (65, 0)
    provider.assert_called_once()


def test_a_policy_change_redecides_from_saved_answers_and_queues_only_jobs_needing_a_paid_call(
        workspace_database, monkeypatch):
    """After a deploy changes the policy, each open job is decided again from its saved reads and replies at once, even
    after the index improves its employer's display name. A job whose new rules need a read nobody saved waits in the
    queue and pays only for that read."""
    from decimal import Decimal
    from rolewatch.ai_steps import digests

    calls = []

    def paid(step):
        paid_usage.reserve_call("openai", Decimal("0.001"))
        calls.append(step)

    def extract(_posting, step):
        paid(step)
        return PostingFacts(), {}

    def invoke_openai(_model, _prompt, _data, *, step, context=None):
        paid(step)
        if step == "preference_rank":
            return {"parsed": {"score": 50}, "raw": None, "parsing_error": None}
        return {"parsed": {"outcome": "plausible", "reason": "The role's primary work was read.",
                           "evidence": [{"quote": ROUTE_DUTY, "fact_ids": ["agents"]}], "uncertainties": [],
                           "primary_work": "target", "requirements_fit": "gaps", "central_duty": ROUTE_DUTY,
                           "profile_question": None}, "raw": None, "parsing_error": None}

    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.setattr(description_facts, "location_silent", lambda _posting: False)
    monkeypatch.setattr(description_facts, "extract", extract)
    monkeypatch.setattr(graph, "invoke_openai", invoke_openai)
    postings = {name: {"key": f"lever:fixture:{name}", "title": "AI Engineer", "company": "Fixture", "employer_key": "fixture",
                       "url": f"https://fixture.com/jobs/{name}", "location": "Remote", "salary": "Not disclosed",
                       "description": f"{ROUTE_DUTY}\nTeam {name}.", "raw": {"workplaceType": "remote"}}
                for name in ("saved", "reread")}
    ids = {name: job_store.posting_id(posting) for name, posting in postings.items()}

    def current():
        with store.db() as conn:
            return {row["id"]: row for row in conn.execute("""
                SELECT j.id,j.current_version,j.previous_assessment_version,a.state,a.attempts,a.error,a.result,
                       a.input->>'policy' AS policy
                FROM jobs j JOIN assessments a ON a.version=j.current_version""")}

    with ThreadPoolExecutor(max_workers=1) as pool:
        with monkeypatch.context() as old:
            old.setattr(job_store, "POLICY", "previous-policy")
            with store.db() as conn:
                workspace_store.save_profile(conn, DEMO_PROFILE)
                run_id = workspace_store.enqueue_run(conn, "rescreen")
                for posting in postings.values():
                    assert version_posting(conn, posting, DEMO_PROFILE, run_id)
                record_presence(conn, list(ids.values()))
                screening_runs.settle_run(conn, run_id, collected=True)
            while process_next(pool):
                pass
        first = current()
        assert {row["state"] for row in first.values()} == {"complete"}
        assert calls.count("screening_fit") == 2
        # The new rules read the second description with a step nobody has read it with yet.
        step = description_facts.LOCATION_STEP
        with store.db() as conn:
            reread_posting = job_store.screening_posting(list_in_index(conn, postings["reread"])[0])
        with store.db(control=True) as conn:
            conn.execute("DELETE FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                         (bytes.fromhex(digests((step,))[step]),
                          bytes.fromhex(description_facts.read_key(reread_posting, step))))
        with store.db() as conn:
            conn.execute("""UPDATE jobs SET posting=posting||'{"company":"Fixture Labs"}' WHERE id=%s""", (ids["saved"],))
        calls.clear()

        worker.queue_policy_rechecks()
        worker.queue_policy_rechecks()  # One waiting rescreen covers the account.
        assert process_next(pool)  # The rescreen run, which replays each check it queues.
        replayed = current()
        assert calls == []
        saved, reread = replayed[ids["saved"]], replayed[ids["reread"]]
        assert (saved["state"], saved["policy"]) == ("complete", job_store.POLICY)
        assert saved["result"]["outcome"] == first[ids["saved"]]["result"]["outcome"]
        assert saved["previous_assessment_version"] == first[ids["saved"]]["current_version"]
        # Sent back untouched: no attempt used, no error, and the earlier result still shown.
        assert (reread["state"], reread["policy"], reread["attempts"], reread["error"]) == (
            "queued", job_store.POLICY, 0, None)
        assert reread["previous_assessment_version"] == first[ids["reread"]]["current_version"]

        with store.db() as conn:
            assert [row["state"] for row in conn.execute(
                "SELECT state FROM runs WHERE kind='rescreen' ORDER BY created_at")] == ["complete", "screening"]

        # Another deploy before the waiting check runs: it moves to that policy when claimed, keeping its employer key.
        monkeypatch.setattr(job_store, "POLICY", "next-policy")
        while process_next(pool):
            pass
        assert (current()[ids["reread"]]["state"], current()[ids["reread"]]["policy"]) == ("complete", "next-policy")
        # Only the missing read is paid for. The fit step's saved reply still answers.
        assert calls == [step]


HQ_PROFILE = {**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "employer_locations": ["BR"]}}


def test_interrupted_research_restarts_without_reading_the_description_again(workspace_database, monkeypatch):
    from rolewatch import employer
    from rolewatch.posting_facts import Claim, Fact

    posting = next(job for job in screening_postings() if job["key"] == "agent")
    posting = {**posting, "url": "https://jobs.ashbyhq.com/northstar/fixture"}
    quote = "Our headquarters are in Brazil."
    source = {"url": "https://northstar.example/about", "text": quote}
    found = PostingFacts(employer_hq_country=Fact(claims=[Claim(value="BR", source="research", ref=source["url"], quote=quote)]))
    with screening_replay(monkeypatch, [posting], profile=HQ_PROFILE) as (client, pool):
        reads = Mock(side_effect=lambda _posting, _step: (PostingFacts(), {}))
        monkeypatch.setattr(description_facts, "extract", reads)
        fit = Mock(side_effect=graph.assess_fit)
        monkeypatch.setattr(graph, "assess_fit", fit)
        monkeypatch.setenv("EXA_API_KEY", "fixture")
        monkeypatch.setattr(employer, "_research", lambda *_: (source,))
        research = Mock(side_effect=[KeyboardInterrupt(), found])
        monkeypatch.setattr(employer, "research_facts", research)
        assert start_search()
        assert process_next(pool)

        with pytest.raises(KeyboardInterrupt):
            process_next(pool)
        fit.assert_not_called()
        with store.db() as conn:
            assert conn.execute("SELECT state,attempts,result FROM assessments").fetchone() == {
                "state": "running", "attempts": 1, "result": None,
            }
        worker.maintenance_tick()
        assert process_next(pool)
        # The saved description read serves the retry, so only research and the fit step run again.
        assert (reads.call_count, research.call_count, fit.call_count) == (2, 2, 1)
        with store.db() as conn:
            saved = conn.execute("SELECT state,attempts,result FROM assessments").fetchone()
        assert (saved["state"], saved["attempts"], saved["result"]["model_calls"]) == ("complete", 2, 1)
        assert saved["result"]["employer_hq_country"] == "BR"


@pytest.mark.parametrize("kind", ["search", "rescreen"])
def test_exa_billing_stop_in_eligibility_keeps_the_match(saves_queue_no_search,
    workspace_database, monkeypatch, exa_transport, kind,
):
    posting = next(job for job in screening_postings() if job["key"] == "agent")
    posting = {**posting, "url": "https://jobs.ashbyhq.com/northstar/fixture"}
    with screening_replay(monkeypatch, [posting], profile=HQ_PROFILE) as (client, pool):
        def exa_fails():
            monkeypatch.setenv("EXA_API_KEY", "fixture")
            exa_transport.error = HTTPError("https://api.exa.ai/search", 402, "Billing details", {}, None)

        with store.db() as conn:
            workspace_store.enqueue_run(conn, "search")
        assert process_next(pool)
        if kind == "rescreen":
            assert process_next(pool)
            criteria = client.get("/api/criteria").json()
            assert client.put("/api/criteria", json={
                **criteria, "salary_minimum": (criteria["salary_minimum"] or 0) + 5000,
            }).status_code == 200
            exa_fails()
            # The rescreen's replay needs a search nobody saved, so the check waits in the queue.
            assert process_next(pool)
            assert not exa_transport.requests
        else:
            exa_fails()
        assert process_next(pool)
        run, = [run for run in match_runs() if run["kind"] == kind]
        assert (run["state"], run["matches"]) == ("partial", 1)
        assert run["error"] == "Some sources or assessments failed."
        assert run["issues"] == [{"name": "Screening follow-up", "category": "exa_billing", "error": None}]


def test_cancelled_budget_deferred_screening_can_be_requeued(workspace_database, monkeypatch):
    ceiling = PaidUsageLimit("Daily AI spending limit", datetime.now(UTC).date(), reason=INFERENCE_CEILING)
    posting = next(job for job in screening_postings() if job["key"] == "agent")
    with screening_replay(monkeypatch, [posting]) as (client, pool):
        run_id = start_search()
        assert process_next(pool)
        with monkeypatch.context() as limited:
            limited.setattr(graph, "assess_fit", Mock(side_effect=ceiling))
            assert process_next(pool)
        with store.db() as conn:
            saved = conn.execute("SELECT version,state,budget_deferred,retry_at FROM assessments").fetchone()
            assert saved["state"] == "queued" and saved["budget_deferred"]
            assert saved["retry_at"] > datetime.now(UTC)
        cancel_search(run_id)

        assert start_search()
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
        assert client.put("/api/criteria", json=DEMO_PROFILE["criteria"]).status_code == 200
        assert process_next(pool)
        temporary_limit = PaidUsageLimit("Budget is reserved", None, reason="account_monthly_pending")
        with monkeypatch.context() as pending:
            pending.setattr(graph, "assess_fit", Mock(side_effect=temporary_limit))
            assert process_next(pool)
            with store.db() as conn:
                assessment = conn.execute("SELECT state,attempts,retry_at,budget_deferred FROM assessments").fetchone()
                assert assessment["state"] == "queued"
                assert assessment["attempts"] == 1 and not assessment["budget_deferred"]
                assert assessment["retry_at"] > datetime.now(UTC)
                conn.execute("UPDATE assessments SET retry_at=now()")
                conn.execute("UPDATE rolewatch_control.workspaces SET previous_inbox_visit_at=now()-interval '1 hour'")
            if not settles:
                for _ in range(1, screening_runs.MAX_ATTEMPTS):
                    assert process_next(pool)
                    with store.db() as conn:
                        conn.execute("UPDATE assessments SET retry_at=now() WHERE state='queued'")
                assert not process_next(pool)

        if settles:
            assert process_next(pool)
        run, = match_runs()
        assert (run["state"], run["matches"]) == (("complete", 1) if settles else ("partial", 0))
        with store.db() as conn:
            saved = conn.execute("SELECT state,result FROM assessments").fetchone()
        # An opening that passed every check stays visible for review when the fit step never finishes.
        assert (saved["state"], saved["result"]["outcome"]) == ("complete", "strong" if settles else "needs_review")
        assert client.get("/api/matching").json()["new_since_visit"] == 1


def test_a_replaced_check_drops_its_input_until_it_is_requeued(workspace_database, monkeypatch):
    posting = next(job for job in screening_postings() if job["key"] == "agent")
    with screening_replay(monkeypatch, [posting]) as (client, pool):
        cancel_after = start_search()
        assert process_next(pool)
        cancel_search(cancel_after)
        with store.db() as conn:
            old = conn.execute("SELECT version,job_id,run_id,input FROM assessments").fetchone()
            opening = conn.execute("SELECT id,current_version_id FROM rolewatch_index.openings").fetchone()
            posting = index_work.match_postings(conn, [tuple(opening.values())])[0]["posting"]
            conn.execute("UPDATE jobs SET previous_assessment_version=%s WHERE id=%s",
                         (old["version"], old["job_id"]))
            new_run = workspace_store.enqueue_run(conn, "search")
            changed = {**posting, "description": f"{posting['description']} Revised requirements."}
            assert version_posting(conn, changed, workspace_store.profile_data(conn), new_run)
            assert conn.execute("SELECT input FROM assessments WHERE version=%s",
                                (old["version"],)).fetchone()["input"] == old["input"]
            conn.execute("UPDATE jobs SET previous_assessment_version=NULL WHERE id=%s", (old["job_id"],))
            changed["description"] += " Revised again."
            assert version_posting(conn, changed, workspace_store.profile_data(conn), new_run)
            assert conn.execute("SELECT run_id,state,input,description_digest FROM assessments WHERE version=%s",
                                (old["version"],)).fetchone() == {
                "run_id": old["run_id"], "state": "cancelled", "input": None, "description_digest": None,
            }
            assert version_posting(conn, posting, workspace_store.profile_data(conn), new_run)
            assert conn.execute("SELECT state,input,description_digest FROM assessments WHERE version=%s",
                                (old["version"],)).fetchone() == {
                "state": "queued", "input": old["input"], "description_digest": index_text.digest(posting["description"]),
            }


@pytest.mark.parametrize("late", [False, True])
def test_experience_answer_can_improve_multiple_inbox_assessments(workspace_database, monkeypatch, late):
    posting = next(job for job in screening_postings() if job["key"] == "data")
    other = {**posting, "key": "another-data", "company": "Another employer",
             "url": "https://example.test/jobs/another-data"}
    job_id = job_store.posting_id(posting)
    other_id = job_store.posting_id(other)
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
        assert start_search()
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
        def asked(saved):  # The card asks the question without the fact its answer is saved under.
            return {key: saved[key] for key in ("experience", "quote")}
        assert detail["profile_question"] == asked(question)
        assert client.get(f"/api/jobs/{other_id}").json()["profile_question"] == (None if late else asked(other_question))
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


@pytest.mark.parametrize(("board", "raw_location", "proof", "changed_form"), [
    ("ashby", {"location": "Singapore", "workplaceType": "Hybrid", "isRemote": True}, "Hybrid\nSingapore", False),
    ("greenhouse", {"location": {"name": "Remote US"}}, "Remote US", False),
    ("greenhouse", {"location": {"name": "Remote, Brazil"}}, "Can you work from our São Paulo office three days a week?", True),
])
def test_a_policy_change_moves_saved_location_conflict_out_of_the_inbox(
        workspace_database, monkeypatch, board, raw_location, proof, changed_form):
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
    job_id = job_store.posting_id(posting)
    inbox_path = "/api/jobs/browse?queue=review"
    if changed_form:
        form = Form(state="read", questions=[{"id": "office", "label": proof, "required": True, "options": ["Yes", "No"]}])
        read_form = Mock(return_value=form)
        monkeypatch.setattr(worker, "ScreeningAttempt", partial(graph.ScreeningAttempt, read_form=read_form))
        monkeypatch.setattr(application_facts, "application_facts", lambda _: PostingFacts.model_validate({
            "application_requirements": {"claims": [{"value": {"kind": "onsite_attendance", "country": "BR"},
                                                     "source": "application_form", "ref": "office", "quote": proof}]}}))
    with screening_replay(monkeypatch, []) as (client, pool):
        with store.db() as conn, monkeypatch.context() as old:
            old.setattr(job_store, "POLICY", "previous-policy")
            workspace_store.save_profile(conn, profile)
            run_id = workspace_store.enqueue_run(conn, "search")
            assert version_posting(conn, posting, profile, run_id)
            record_presence(conn, [job_id])
            conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s", (Jsonb({
                "outcome": "strong", "primary_work": "target", "requirements_fit": "met", "location_scope": "eligible" if changed_form else "unknown",
            }), job_id))
            conn.execute("UPDATE jobs SET surfaced_at=now() WHERE id=%s", (job_id,))
            conn.execute("UPDATE runs SET state='complete',finished_at=now() WHERE id=%s", (run_id,))

        assert [job_id] == [job["id"] for job in client.get(inbox_path).json()["jobs"]]
        worker.queue_policy_rechecks()
        while process_next(pool):
            pass

        assert client.get(inbox_path).json()["jobs"] == []
        excluded, = client.get("/api/jobs/browse?queue=screened_out").json()["jobs"]
        assert excluded["id"] == job_id and excluded["fit"]["location"] == "excluded"
        detail = client.get(f"/api/jobs/{job_id}").json()
        assert detail["evidence"][0]["quote"] == proof
        if changed_form:
            read_form.assert_called_once_with(job_url)


def test_a_policy_change_rechecks_open_results_and_keeps_application_history(workspace_database, monkeypatch):
    postings = [job for job in screening_postings() if job["key"] == "agent"]
    submitted_id = job_store.posting_id(postings[0])
    legacy = {**postings[0], "key": "web:example.test:legacy", "url": "https://example.test/legacy", "location": "San Francisco, United States",
              "salary_cap": {"currency": "USD", "annual_maximum": 150000}}
    legacy_id = job_store.posting_id(legacy)

    with screening_replay(monkeypatch, postings) as (client, pool):
        def drain():
            while process_next(pool):
                pass

        def detail(job_id):
            return client.get(f"/api/jobs/{job_id}").json()

        with monkeypatch.context() as old:
            old.setattr(job_store, "POLICY", "previous-policy")
            run_id = start_search()
            drain()
            with store.db() as conn:
                assert version_posting(conn, legacy, DEMO_PROFILE, run_id)
                record_presence(conn, [legacy_id])
                conn.execute("UPDATE assessments SET state='complete', result=%s WHERE job_id=%s",
                             (Jsonb({"outcome": "strong", "location_scope": "unknown"}), legacy_id))
        assert client.patch(f"/api/jobs/{submitted_id}/application", json={"status": "Submitted"}).status_code == 200
        submitted = detail(submitted_id)
        assert submitted["status_changed_at"]
        old_version = detail(legacy_id)["version"]
        worker.queue_policy_rechecks()
        drain()
        search_id = start_search()
        drain()
        with store.db() as conn:
            assert conn.execute("SELECT new_versions FROM runs WHERE id=%s", (search_id,)).fetchone()["new_versions"] == 0
            assert conn.execute("SELECT sum(new_versions) AS n FROM runs WHERE kind='rescreen'").fetchone() == {"n": 1}
        rechecked = detail(legacy_id)
        assert rechecked["version"] != old_version and rechecked["work_location"]["places"] == [legacy["location"]]
        tracked = detail(submitted_id)
        assert (tracked["status"], tracked["status_changed_at"]) == ("Submitted", submitted["status_changed_at"])
        # Screening reads no pay cap or pay label, so a posting read again without one needs no new check.
        with store.db() as conn:
            reread = {**{key: value for key, value in legacy.items() if key != "salary_cap"}, "salary": "USD 150,000 per year"}
            assert not version_posting(conn, reread, workspace_store.profile_data(conn), search_id)
