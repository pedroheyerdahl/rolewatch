import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.search_fixtures import process_next

from rolewatch import api, screening_runs, store, worker


@pytest.fixture
def slot():
    return datetime.now(timezone.utc).replace(hour=8, minute=0, second=0, microsecond=0) + timedelta(days=1)


@pytest.fixture
def poll(conn, monkeypatch):
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    return lambda *, now: worker.queue_scheduled_run(now.replace(second=0, microsecond=0), now=now)


@pytest.fixture
def scheduled(api_client, poll):
    assert api_client.put("/api/criteria", json={"residence": "BR", "skills": ["Build pipelines"]}).status_code == 200
    assert api_client.put("/api/schedule", json={"mode": "daily", "times": ["08:00", "19:00"],
                                                 "timezone": "UTC"}).status_code == 200
    return poll


def test_scheduled_refresh_starts_once_if_collection_frees_up_in_the_same_minute(conn, scheduled, slot):
    evening = slot.replace(hour=19)
    assert scheduled(now=slot)
    conn.execute("UPDATE runs SET state='running', collection_started_at=created_at")
    assert not scheduled(now=evening)

    conn.execute("UPDATE runs SET state='screening'")
    assert scheduled(now=evening + timedelta(seconds=30))
    conn.execute("UPDATE runs SET state='complete',collection_started_at=created_at WHERE kind='live'")
    assert not scheduled(now=evening + timedelta(seconds=59))
    assert conn.execute("SELECT kind FROM runs ORDER BY created_at").fetchall() == [
        {"kind": "search"}, {"kind": "live"},
    ]


def test_scheduled_slot_expires_while_waiting_to_queue(conn, monkeypatch, scheduled, slot):
    monkeypatch.setattr(worker, "datetime", Mock(now=Mock(
        return_value=slot + timedelta(minutes=1),
    )))
    assert not worker.queue_scheduled_run(slot)
    assert not conn.execute("SELECT 1 FROM runs").fetchone()


def test_a_due_search_takes_priority_between_preference_update_batches(conn, monkeypatch, scheduled, slot):
    rescreen = store.enqueue_run(conn, "rescreen")
    def prepare(*_):
        assert scheduled(now=slot)
        return "job", worker.RESCREEN_BATCH_SIZE

    monkeypatch.setattr(screening_runs, "prepare_rescreen_batch", prepare)

    assert process_next(None)
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (rescreen,)).fetchone()["state"] == "queued"
    assert screening_runs.claim_run(conn, uuid4())["kind"] == "search"


def test_expired_schedule_does_not_intercept_a_manual_search_after_restart(conn, api_client, scheduled, slot):
    assert scheduled(now=slot)
    expired = conn.execute("""UPDATE runs SET start_deadline=now()-interval '1 minute'
                             RETURNING id""").fetchone()["id"]
    assert screening_runs.expire_scheduled_runs(conn)[0]["id"] == expired
    manual = api_client.post("/api/runs", json={"kind": "search"})
    assert manual.status_code == 202
    assert str(screening_runs.claim_run(conn, uuid4())["id"]) == manual.json()["id"] != str(expired)

    assert not scheduled(now=slot + timedelta(minutes=1))
    old_run = next(run for run in api_client.get("/api/runs").json() if run["id"] == str(expired))
    assert old_run["phase"] == "cancelled"
    assert old_run["error"] == "Scheduled time passed before collection started"


@pytest.mark.parametrize(("state", "next_kind"), [
    ("queued", "search"),
    ("running", "search"),
    ("screening", "live"),
])
def test_cancelled_search_only_counts_as_the_days_search_after_collection(conn, api_client, scheduled, slot, state, next_kind):
    run_id = store.enqueue_run(conn, "search", created_at=slot - timedelta(minutes=5))
    if state != "queued":
        conn.execute("UPDATE runs SET state=%s,collection_started_at=created_at WHERE id=%s", (state, run_id))
        screening_runs.save_run_step(conn, run_id, "hn:jobs", "Hacker News Jobs")
        screening_runs.save_run_step(conn, run_id, "agent:done", "Discovery agent")
    assert api_client.post(f"/api/runs/{run_id}/cancel").status_code == 200
    assert scheduled(now=slot)
    assert conn.execute("SELECT kind FROM runs WHERE state='queued'").fetchall() == [{"kind": next_kind}]


def test_concurrent_ticks_report_a_missed_start_and_heartbeat_once(workspace_database, capsys, monkeypatch):
    with store.db() as conn:
        expired = store.enqueue_run(conn, "search", start_deadline=datetime.now(timezone.utc) - timedelta(minutes=1))
        waiting = store.enqueue_run(conn, "live", start_deadline=datetime.now(timezone.utc) + timedelta(minutes=1))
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
    (missed,) = [row for row in events if row["message"] == "scheduled_run_missed"]
    (heartbeat,) = [row for row in events if row["message"] == "worker_heartbeat"]
    assert missed["run_id"] == str(expired)
    assert missed["workspace_id"] == heartbeat["workspace_id"]
    assert heartbeat["last_successful_search_at"] == "2026-11-19T10:00:00+00:00"
    assert heartbeat["assessment_inputs_retired"] == 3
    retire.assert_called_once()
    with store.db() as conn:
        assert conn.execute("SELECT state FROM runs WHERE id=%s", (waiting,)).fetchone() == {"state": "queued"}


def test_saved_schedule_waits_for_preferences_and_can_pause(api_client, poll, slot):
    assert api_client.get("/api/schedule").json() == {"mode": "daily", "times": [], "timezone": None}
    assert api_client.put("/api/schedule", json={"times": ["08:00"]}).status_code == 422
    assert api_client.put("/api/schedule", json={"mode": "daily", "times": ["25:30"]}).status_code == 422
    assert api_client.put("/api/schedule", json={"mode": "daily", "times": ["19:00", "08:00", "08:00"],
                                                "timezone": "UTC"}).status_code == 200
    assert api_client.get("/api/schedule").json() == {"mode": "daily", "times": ["08:00", "19:00"], "timezone": "UTC"}
    assert not poll(now=slot)

    assert api_client.put("/api/criteria", json={"residence": "BR", "skills": ["Build pipelines"]}).status_code == 200
    assert poll(now=slot)
    run, = api_client.get("/api/runs").json()
    assert api_client.post(f"/api/runs/{run['id']}/cancel").status_code == 200
    assert api_client.put("/api/schedule", json={"mode": "daily", "times": []}).status_code == 200
    assert api_client.get("/api/schedule").json()["times"] == []
    assert not poll(now=slot.replace(hour=19))
    assert len(api_client.get("/api/runs").json()) == 1


def test_off_slot_poll_does_not_wait_for_profile_edits(workspace_database, slot, monkeypatch):
    with TestClient(api.app) as client:
        assert client.put("/api/schedule", json={"mode": "daily", "times": ["19:00"],
                                                 "timezone": "UTC"}).status_code == 200
    monkeypatch.setattr(worker, "datetime", Mock(now=Mock(return_value=slot)))
    enqueue = Mock(wraps=worker.queue_scheduled_run)
    monkeypatch.setattr(worker, "queue_scheduled_run", enqueue)
    with store.db() as editor:
        store.search_rule(editor, lock=True)
        worker.maintenance_tick()
    enqueue.assert_not_called()
