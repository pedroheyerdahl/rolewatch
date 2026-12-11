import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timedelta, UTC
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.search_fixtures import process_next, refresh_index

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


def test_paused_and_dormant_accounts_wait_and_resume_on_their_own(client):
    assert client.put("/api/criteria", json=CRITERIA).status_code == 200
    assert client.put("/api/matching", json={"paused": True}).json() == {"paused": True}
    # Pausing drops the search still waiting to start, and a refresh leaves the account alone.
    assert searches() == []
    refresh_index()
    worker.maintenance_tick()
    assert searches() == [] and client.get("/api/matching").json()["paused"]
    # Profile edits keep the switch.
    assert client.put("/api/profile", json={"facts": [], "languages": ["pt"]}).status_code == 200
    assert client.get("/api/matching").json()["paused"]

    assert client.put("/api/matching", json={"paused": False}).status_code == 200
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
    conn.execute("UPDATE runs SET state='running',collection_started_at=now()")

    assert api_client.put("/api/criteria", json=CRITERIA).status_code == 200
    assert conn.execute("SELECT count(*) AS n FROM runs WHERE kind='search'").fetchone()["n"] == 1
    assert api_client.put("/api/criteria", json={**CRITERIA, "skills": ["Build models"]}).status_code == 200
    assert conn.execute("SELECT state FROM runs WHERE kind='search' ORDER BY state").fetchall() == [
        {"state": "queued"}, {"state": "running"}]


def test_a_due_search_takes_priority_between_preference_update_batches(conn, monkeypatch):
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    rescreen = store.enqueue_run(conn, "rescreen")
    store.save_profile(conn, {"facts": [], "languages": [], "criteria": CRITERIA})

    def prepare(*_):
        assert screening_runs.queue_match(conn, refreshed_at=datetime.now(UTC))
        return "job", worker.RESCREEN_BATCH_SIZE

    monkeypatch.setattr(screening_runs, "prepare_rescreen_batch", prepare)

    assert process_next(None)
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (rescreen,)).fetchone()["state"] == "queued"
    assert screening_runs.claim_run(conn, uuid4())["kind"] == "search"


def test_a_refresh_resumes_screening_waiting_on_billing_and_a_failed_preference_update(conn, monkeypatch, profile):
    from tests.search_fixtures import POSTING

    store.save_profile(conn, {**profile, "criteria": CRITERIA})
    paused = store.enqueue_run(conn, "search")
    store.version_posting(conn, POSTING, profile, paused)
    conn.execute("UPDATE runs SET state='paused',error=%s WHERE id=%s", (OPENAI_QUOTA_ERROR, paused))
    held = store.enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET state='paused' WHERE id=%s", (held,))
    failed = store.enqueue_run(conn, "rescreen")
    conn.execute("UPDATE runs SET state='error' WHERE id=%s", (failed,))
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))

    assert worker.queue_refresh_match(datetime.now(UTC))
    states = {row["id"]: row["state"] for row in conn.execute("SELECT id,state FROM runs")}
    # A run paused by hand stays paused.
    assert (states[paused], states[held], states[failed]) == ("screening", "paused", "queued")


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
