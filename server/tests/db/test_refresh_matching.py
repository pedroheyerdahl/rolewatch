import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import RateLimitError
from psycopg.errors import LockNotAvailable

from tests.search_fixtures import POSTING, claim_test_assessments, process_next, refresh_index

from rolewatch import api, screening_runs, stops, store, worker
from rolewatch.telemetry import OPENAI_QUOTA_ERROR

CRITERIA = {"residence": "BR", "skills": ["Build pipelines"]}


def searches():
    with store.db() as conn:
        return conn.execute("""SELECT state,scheduled_for FROM runs WHERE kind='search' AND state<>'cancelled'
                               ORDER BY created_at""").fetchall()


def finish_searches():
    with store.db() as conn:
        conn.execute("""UPDATE runs SET state='complete',collection_started_at=created_at,finished_at=now()
                        WHERE state<>'cancelled'""")


@pytest.fixture
def client(workspace_database):
    with TestClient(api.app) as client:
        yield client


def test_each_refresh_queues_one_search_unless_a_waiting_one_covers_it(client):
    assert client.put("/api/criteria", json=CRITERIA).status_code == 200
    # A waiting search, here the one the first save queued, already matches the newest index.
    worker.maintenance_tick()
    assert searches() == [{"state": "queued", "scheduled_for": None}]

    finish_searches()
    refreshed = refresh_index()
    for _ in range(2):
        worker.maintenance_tick()
    assert searches()[1:] == [{"state": "queued", "scheduled_for": refreshed}]
    index = client.get("/api/matching").json()["index"]
    assert (index["open_jobs"], index["sources"]) == (700, 38)
    assert datetime.fromisoformat(index["next_refresh_after"]) > datetime.fromisoformat(index["refreshed_at"])

    # A later refresh queues again once the earlier search started.
    with store.db() as conn:
        conn.execute("UPDATE runs SET state='running',collection_started_at=now() WHERE state='queued'")
    later = refresh_index(refreshed + timedelta(minutes=1))
    worker.maintenance_tick()
    assert searches()[-1] == {"state": "queued", "scheduled_for": later}


@pytest.mark.parametrize(("automatic", "outcome"), [(False, "matched"), (True, "failed"), (False, "cancelled")])
def test_a_search_covers_a_newer_refresh_while_running_or_after_matching(client, automatic, outcome):
    assert client.put("/api/criteria", json=CRITERIA).status_code == 200
    with store.db() as conn:
        conn.execute("UPDATE runs SET created_at=now()-interval '5 minutes' WHERE kind='search'")
    if automatic:
        finish_searches()
        refresh_index(datetime.now(UTC) - timedelta(minutes=2))
        worker.maintenance_tick()
    latest = refresh_index(datetime.now(UTC) - timedelta(minutes=1))
    with store.db(control=True) as conn:
        claimed = screening_runs.claim_run(conn, uuid4())
    before = searches()
    assert before[-1] == {"state": "running", "scheduled_for": claimed["scheduled_for"]}
    worker.maintenance_tick()
    assert searches() == before
    with store.db() as conn, store.bind_run_claim(claimed["claim_id"]):
        if outcome == "matched":
            screening_runs.save_run_step(conn, claimed["id"], "index_match", "Index matching")
            screening_runs.settle_run(conn, claimed["id"], collected=True)
        elif outcome == "failed":
            screening_runs.mark_run_failed(conn, claimed["id"])
        else:
            screening_runs.cancel_run(conn, claimed["id"])
    before = searches()
    worker.maintenance_tick()
    worker.maintenance_tick()
    expected = [{"state": "queued", "scheduled_for": latest}] if outcome in ("failed", "cancelled") else []
    assert searches() == before + expected


def test_dormant_accounts_wait_and_resume_on_their_own(client):
    assert client.put("/api/criteria", json=CRITERIA).status_code == 200
    assert searches() == [{"state": "queued", "scheduled_for": None}]

    finish_searches()
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_control.workspaces SET last_activity_at=now()-interval '15 days'")
    refresh_index()
    worker.maintenance_tick()
    assert len(searches()) == 1
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_control.workspaces SET last_activity_at=now()")
    worker.maintenance_tick()
    assert len(searches()) == 2


def test_new_preferences_match_again_and_unchanged_ones_only_the_first_time(api_client, conn):
    assert api_client.put("/api/criteria", json={"residence": "BR"}).status_code == 422
    assert api_client.put("/api/criteria", json=CRITERIA).status_code == 200
    assert api_client.put("/api/criteria", json=CRITERIA).status_code == 200
    assert conn.execute("SELECT count(*) AS n FROM runs WHERE kind='search'").fetchone()["n"] == 1
    first = screening_runs.claim_run(conn, uuid4())
    assert first["requested"] and not first["background"]

    assert api_client.put("/api/criteria", json=CRITERIA).status_code == 200
    assert conn.execute("SELECT count(*) AS n FROM runs WHERE kind='search'").fetchone()["n"] == 1
    assert api_client.put("/api/criteria", json={**CRITERIA, "skills": ["Build models"]}).status_code == 200
    assert conn.execute("SELECT state FROM runs WHERE kind='search' ORDER BY state").fetchall() == [
        {"state": "queued"}, {"state": "running"}]


    screening_runs.save_run_step(conn, first["id"], "index_match", "Index matching")
    screening_runs.settle_run(conn, first["id"], collected=True)
    later = screening_runs.claim_run(conn, uuid4())
    assert later["requested"] and later["background"]
    assert store.version_posting(conn, POSTING, {"facts": []}, later["id"])
    screening_runs.settle_run(conn, later["id"], collected=True)
    (task,) = claim_test_assessments(conn)
    assert task["requested"] and task["background"]

def test_saving_a_search_promotes_its_waiting_refresh_ahead_of_an_older_refresh(api_client, conn):
    store.save_profile(conn, {"facts": [], "languages": [], "criteria": CRITERIA})
    scheduled = screening_runs.queue_match(conn, refreshed_at=datetime.now(UTC))
    older = store.enqueue_run(conn, "search", created_at=datetime.now(UTC) + timedelta(seconds=1))
    conn.execute("UPDATE runs SET scheduled_for=now()-interval '1 hour' WHERE id=%s", (older,))

    assert api_client.put("/api/criteria", json={**CRITERIA, "skills": ["Build models"]}).status_code == 200
    assert conn.execute("SELECT count(*) AS n FROM runs WHERE kind='search'").fetchone()["n"] == 2
    first = screening_runs.claim_run(conn, uuid4())
    assert (first["id"], first["requested"], first["scheduled_for"]) == (scheduled, True, None)


@pytest.mark.parametrize("scheduled", [False, True])
def test_a_due_search_takes_priority_between_preference_update_batches(conn, monkeypatch, scheduled):
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    rescreen = store.enqueue_run(conn, "rescreen")
    store.save_profile(conn, {"facts": [], "languages": [], "criteria": CRITERIA})

    def prepare(*_):
        assert screening_runs.queue_match(conn, refreshed_at=datetime.now(UTC) if scheduled else None)
        return "job", worker.RESCREEN_BATCH_SIZE

    monkeypatch.setattr(screening_runs, "prepare_rescreen_batch", prepare)

    assert process_next(None)
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (rescreen,)).fetchone()["state"] == "queued"
    assert screening_runs.claim_run(conn, uuid4())["kind"] == "search"


@pytest.mark.parametrize("failure", [None, "timeout", "ranking_billing", "triage_billing", "expired_lease"])
def test_matching_resumes_billing_paused_work(client, monkeypatch, profile, failure):
    response = httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    message = "You have no credits remaining. Add credits to continue using the API."
    refusal = RateLimitError(message, response=response, body={"message": message})
    rank_errors = {"ranking_billing": refusal, "timeout": TimeoutError("Index ranking timed out")}

    def rank(*_args, **_kwargs):
        if error := rank_errors.get(failure):
            raise error
        if failure == "expired_lease":
            with store.db() as conn:
                conn.execute("UPDATE runs SET lease_expires_at=clock_timestamp() WHERE state='running'")
        return []

    monkeypatch.setattr(worker.index_cascade.index_match, "match", rank)
    monkeypatch.setattr(worker.index_crawl, "refresh_watched", lambda run: False)
    if failure == "triage_billing":
        monkeypatch.setattr(worker.index_cascade, "_triage", lambda *_: SimpleNamespace(
            issue=OPENAI_QUOTA_ERROR, skipped=set(),
        ))

    with store.db() as conn:
        run = store.enqueue_run(conn, "search")
        screening_runs.save_run_step(conn, run, "index_match", "Index matching")
        assert store.version_posting(conn, POSTING, profile, run)
        screening_runs.settle_run(conn, run, collected=True)
        original, = claim_test_assessments(conn)
        # Exercise a run left paused by a worker from before billing waits moved to individual assessments.
        screening_runs.requeue_claimed_assessment(conn, original, attempts=original["attempt"] - 1)
        conn.execute("UPDATE runs SET state='paused',error=%s WHERE id=%s", (OPENAI_QUOTA_ERROR, run))
        assert not claim_test_assessments(conn)
        refreshed = conn.execute("SELECT clock_timestamp() AS at").fetchone()["at"]

    if failure is None:
        def retire(conn):
            # Cancellation locks the run before it writes the inbox revision.
            with pytest.raises(LockNotAvailable), store.db() as competing:
                competing.execute("SELECT id FROM runs WHERE id=%s FOR UPDATE NOWAIT", (run,))
            return True

        monkeypatch.setattr(worker.index_store, "watched_ads", lambda _: (True, {}, {}))
        retirement = Mock(side_effect=retire)
        monkeypatch.setattr(worker.index_store, "retire_watched_sightings", retirement)

    assert client.get("/api/matching").json()["checking"] == {"count": 1, "delay": "billing", "resumes_at": None}
    refresh_index(refreshed)
    # Preferences queue their own match after the refresh, so maintenance inserts no search.
    assert client.put("/api/criteria", json=CRITERIA).status_code == 200
    worker.maintenance_tick()
    assert process_next(None)
    worker.maintenance_tick()

    recovered = failure in (None, "timeout")
    assert client.get("/api/matching").json()["checking"]["delay"] == (None if recovered else "billing")
    with store.db() as conn:
        tasks = claim_test_assessments(conn)
        if recovered:
            resumed, = tasks
            assert (resumed["version"], resumed["attempt"]) == (original["version"], original["attempt"])
        else:
            assert not tasks
        assert not claim_test_assessments(conn)
    assert len(searches()) == 2
    if failure is None:
        retirement.assert_called_once()


def test_a_refresh_requeues_a_failed_preference_update(conn, monkeypatch, profile):
    store.save_profile(conn, {**profile, "criteria": CRITERIA})
    failed = store.enqueue_run(conn, "rescreen")
    conn.execute("UPDATE runs SET state='error' WHERE id=%s", (failed,))
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))

    assert worker.queue_refresh_match(datetime.now(UTC))
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (failed,)).fetchone()["state"] == "queued"


def test_concurrent_ticks_report_one_heartbeat(workspace_database, capsys, monkeypatch):
    with store.db() as conn:
        conn.execute("""INSERT INTO runs(id,kind,state,finished_at) VALUES
            (gen_random_uuid(),'search','complete','2026-11-19 10:00:00+00'),
            (gen_random_uuid(),'search','partial','2026-11-19 11:00:00+00'),
            (gen_random_uuid(),'live','complete','2026-11-19 12:00:00+00')""")
    retire = Mock(return_value=3)
    monkeypatch.setattr(worker, "retire_assessment_inputs", retire)
    with ThreadPoolExecutor(max_workers=2) as workers:
        for task in [workers.submit(worker.maintenance_tick) for _ in range(2)]:
            task.result(timeout=5)
    events = list(map(json.loads, capsys.readouterr().out.splitlines()))
    (heartbeat,) = [row for row in events if row["message"] == "worker_heartbeat"]
    assert heartbeat["last_successful_search_at"] == "2026-11-19T10:00:00+00:00"
    assert heartbeat["assessment_inputs_retired"] == 3
    retire.assert_called_once()


def test_an_account_still_unmatched_an_hour_after_a_refresh_is_reported(client):
    assert client.put("/api/criteria", json=CRITERIA).status_code == 200
    finish_searches()
    refreshed = refresh_index()
    with store.db(control=True) as conn:
        assert not stops._unmatched_refresh(conn, datetime.now(UTC))
        late = refreshed + stops.MATCH_GRACE + timedelta(minutes=1)
        workspace_id, = stops._unmatched_refresh(conn, late)
    worker.maintenance_tick()
    with store.db(control=True) as conn:
        assert not stops._unmatched_refresh(conn, late)
    assert workspace_id == store.LOCAL_WORKSPACE_ID


def test_migration_drops_the_retired_pause_switch(conn):
    from rolewatch.migrations import continuous_matching

    conn.execute("""UPDATE profile SET data=data || '{"matches_paused": true}'""")
    continuous_matching.drop_pause(conn, 49)
    assert "matches_paused" not in conn.execute("SELECT data FROM profile").fetchone()["data"]
