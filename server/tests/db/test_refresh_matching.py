import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timedelta, UTC
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.search_fixtures import (POSTING, claim_test_assessments, claim_test_run, process_next, refresh_index,
                                   version_posting)

from rolewatch.config import LOCAL_WORKSPACE_ID
from rolewatch import api, screening_runs, stops, store, worker, workspace_store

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


@pytest.fixture
def owner():
    """A live worker's claims, which maintenance leaves alone."""
    with store.own_work() as owner:
        yield owner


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
    assert datetime.fromisoformat(index["refreshed_at"]) == refreshed

    # A later refresh queues again once the earlier search started.
    with store.db() as conn:
        conn.execute("UPDATE runs SET state='running',collection_started_at=now() WHERE state='queued'")
    later = refresh_index(refreshed + timedelta(minutes=1))
    worker.maintenance_tick()
    assert searches()[-1] == {"state": "queued", "scheduled_for": later}


@pytest.mark.parametrize(("automatic", "outcome"), [(False, "matched"), (True, "failed"), (False, "cancelled")])
def test_a_search_covers_a_newer_refresh_while_running_or_after_matching(client, owner, automatic, outcome):
    assert client.put("/api/criteria", json=CRITERIA).status_code == 200
    with store.db() as conn:
        conn.execute("UPDATE runs SET created_at=now()-interval '5 minutes' WHERE kind='search'")
    if automatic:
        finish_searches()
        refresh_index(datetime.now(UTC) - timedelta(minutes=2))
        worker.maintenance_tick()
    latest = refresh_index(datetime.now(UTC) - timedelta(minutes=1))
    with store.db(control=True) as conn:
        claimed = screening_runs.claim_run(conn, owner)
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


@pytest.mark.parametrize("already_queued", [False, True])
def test_quiet_accounts_wait_and_go_first_when_the_person_returns(client, capsys, already_queued):
    assert client.put("/api/criteria", json=CRITERIA).status_code == 200
    finish_searches()
    with store.db() as conn:
        run_id = workspace_store.enqueue_run(conn, "rescreen")
        assert version_posting(conn, POSTING, workspace_store.profile_data(conn), run_id)
        screening_runs.settle_run(conn, run_id, collected=True)
        waiting = workspace_store.enqueue_run(conn, "rescreen")
    if already_queued:
        refresh_index()
        worker.maintenance_tick()
        capsys.readouterr()
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_control.workspaces SET last_activity_at=now()-interval '73 hours'")
    refresh_index()
    worker.maintenance_tick()
    assert len(searches()) == 1 + already_queued and "worker_heartbeat" not in capsys.readouterr().out
    with store.db(control=True) as conn:
        assert screening_runs.claim_run(conn, uuid4()) is None
        assert not screening_runs.claim_assessments(conn, uuid4())
        conn.execute("UPDATE rolewatch_control.workspaces SET last_activity_at=now()")
    for _ in range(2):
        worker.maintenance_tick()
    assert searches()[1:] == [{"state": "queued", "scheduled_for": None}]
    with store.db(control=True) as conn:
        first = screening_runs.claim_run(conn, uuid4())
        assert first["requested"] and first["id"] != waiting
        assert [task["run_id"] for task in screening_runs.claim_assessments(conn, uuid4())] == [run_id]


def test_new_preferences_match_again_and_unchanged_ones_only_the_first_time(api_client, conn):
    assert api_client.put("/api/criteria", json={"residence": "BR"}).status_code == 422
    assert api_client.put("/api/criteria", json=CRITERIA).status_code == 200
    assert api_client.put("/api/criteria", json=CRITERIA).status_code == 200
    assert conn.execute("SELECT count(*) AS n FROM runs WHERE kind='search'").fetchone()["n"] == 1
    first = claim_test_run(conn)
    assert first["requested"] and not first["background"]

    assert api_client.put("/api/criteria", json=CRITERIA).status_code == 200
    assert conn.execute("SELECT count(*) AS n FROM runs WHERE kind='search'").fetchone()["n"] == 1
    assert api_client.put("/api/criteria", json={**CRITERIA, "skills": ["Build models"]}).status_code == 200
    assert conn.execute("SELECT state FROM runs WHERE kind='search' ORDER BY state").fetchall() == [
        {"state": "queued"}, {"state": "running"}]


    screening_runs.save_run_step(conn, first["id"], "index_match", "Index matching")
    screening_runs.settle_run(conn, first["id"], collected=True)
    later = claim_test_run(conn)
    assert later["requested"] and later["background"]
    assert version_posting(conn, POSTING, {"facts": []}, later["id"])
    screening_runs.settle_run(conn, later["id"], collected=True)
    (task,) = claim_test_assessments(conn)
    assert task["priority_requested"] and task["background"]


def test_saving_a_search_promotes_its_waiting_refresh_ahead_of_an_older_refresh(api_client, conn):
    workspace_store.save_profile(conn, {"facts": [], "languages": [], "criteria": CRITERIA})
    scheduled = screening_runs.queue_match(conn, refreshed_at=datetime.now(UTC))
    older = workspace_store.enqueue_run(conn, "search", created_at=datetime.now(UTC) + timedelta(seconds=1))
    conn.execute("UPDATE runs SET scheduled_for=now()-interval '1 hour' WHERE id=%s", (older,))

    assert api_client.put("/api/criteria", json={**CRITERIA, "skills": ["Build models"]}).status_code == 200
    assert conn.execute("SELECT count(*) AS n FROM runs WHERE kind='search'").fetchone()["n"] == 2
    first = claim_test_run(conn)
    assert (first["id"], first["requested"], first["scheduled_for"]) == (scheduled, True, None)


@pytest.mark.parametrize("scheduled", [False, True])
def test_a_due_search_takes_priority_between_preference_update_batches(conn, monkeypatch, scheduled):
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    rescreen = workspace_store.enqueue_run(conn, "rescreen")
    workspace_store.save_profile(conn, {"facts": [], "languages": [], "criteria": CRITERIA})

    def prepare(*_):
        assert screening_runs.queue_match(conn, refreshed_at=datetime.now(UTC) if scheduled else None)
        return "job", worker.RESCREEN_BATCH_SIZE

    monkeypatch.setattr(screening_runs, "prepare_rescreen_batch", prepare)

    assert process_next(None)
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (rescreen,)).fetchone()["state"] == "queued"
    assert claim_test_run(conn)["kind"] == "search"


def test_a_refresh_requeues_a_failed_preference_update(conn, monkeypatch, profile):
    workspace_store.save_profile(conn, {**profile, "criteria": CRITERIA})
    failed = workspace_store.enqueue_run(conn, "rescreen")
    conn.execute("UPDATE runs SET state='error' WHERE id=%s", (failed,))
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))

    assert worker.queue_refresh_match(datetime.now(UTC))
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (failed,)).fetchone()["state"] == "queued"


def test_concurrent_ticks_report_one_heartbeat(workspace_database, capsys):
    with store.db() as conn:
        conn.execute("""INSERT INTO runs(id,kind,state,finished_at) VALUES
            (gen_random_uuid(),'search','complete','2026-11-19 10:00:00+00'),
            (gen_random_uuid(),'search','partial','2026-11-19 11:00:00+00')""")
    with ThreadPoolExecutor(max_workers=2) as workers:
        for task in [workers.submit(worker.maintenance_tick) for _ in range(2)]:
            task.result(timeout=5)
    events = list(map(json.loads, capsys.readouterr().out.splitlines()))
    (heartbeat,) = [row for row in events if row["message"] == "worker_heartbeat"]
    assert heartbeat["last_successful_search_at"] == "2026-11-19T10:00:00+00:00"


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
    assert workspace_id == LOCAL_WORKSPACE_ID
