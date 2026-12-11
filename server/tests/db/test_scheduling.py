import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timedelta, UTC
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.search_fixtures import process_next

from rolewatch.schedule import CATCH_UP
from rolewatch import api, screening_runs, stops, store, worker


@pytest.fixture
def slot():
    """The next 08:00 UTC, so the slot a day earlier is always before a schedule the test saves now."""
    now = datetime.now(UTC)
    today = now.replace(hour=8, minute=0, second=0, microsecond=0)
    return today if today > now else today + timedelta(days=1)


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


def test_later_slot_queues_once_while_previous_collection_is_busy(conn, scheduled, slot):
    evening = slot.replace(hour=19)
    assert scheduled(now=slot)
    first = screening_runs.claim_run(conn, uuid4())
    assert first["kind"] == "search"

    assert scheduled(now=evening)
    assert not scheduled(now=evening + timedelta(seconds=30))
    assert screening_runs.claim_run(conn, uuid4()) is None

    screening_runs.settle_run(conn, first["id"], collected=True)
    assert screening_runs.claim_run(conn, uuid4())["kind"] == "live"


def test_a_missed_slot_queues_once_while_the_catch_up_window_lasts(conn, scheduled, slot):
    late = slot + timedelta(hours=3, minutes=7)
    assert worker.queue_scheduled_run(slot, now=late)
    assert not worker.queue_scheduled_run(slot, now=late + timedelta(seconds=5))
    assert conn.execute("SELECT scheduled_for FROM runs").fetchall() == [{"scheduled_for": slot}]
    conn.execute("DELETE FROM runs")
    assert not worker.queue_scheduled_run(slot, now=slot + CATCH_UP + timedelta(minutes=1))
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


def test_an_older_scheduled_search_stays_queued_and_runs_before_manual_work(conn, api_client, scheduled, slot):
    manual = api_client.post("/api/runs", json={"kind": "search"})
    assert manual.status_code == 202
    assert scheduled(now=slot)
    delayed = conn.execute("""UPDATE runs SET scheduled_for=now()-interval '2 minutes'
        WHERE scheduled_for IS NOT NULL RETURNING id""").fetchone()["id"]
    assert not scheduled(now=slot + timedelta(minutes=1))
    search_history = next(run for run in api_client.get("/api/runs").json() if run["id"] == str(delayed))
    assert search_history["phase"] == "queued"

    search = screening_runs.claim_run(conn, uuid4())
    assert search["id"] == delayed
    screening_runs.settle_run(conn, delayed, collected=True)
    assert str(screening_runs.claim_run(conn, uuid4())["id"]) == manual.json()["id"]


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


def test_first_search_defaults_to_weekly_and_keeps_a_chosen_schedule(api_client):
    assert api_client.put("/api/criteria", json={"residence": "BR", "skills": ["Build pipelines"]}).status_code == 200
    assert api_client.post("/api/runs", json={"kind": "search", "timezone": "America/Sao_Paulo"}).status_code == 202
    default = api_client.get("/api/schedule").json()
    assert default["mode"] == "weekly" and default["timezone"] == "America/Sao_Paulo"

    assert api_client.put("/api/schedule", json={"mode": "daily", "times": []}).status_code == 200
    assert api_client.post("/api/runs", json={"kind": "search", "timezone": "UTC"}).status_code == 202
    assert api_client.get("/api/schedule").json()["times"] == []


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


def test_each_slot_past_the_catch_up_window_without_a_run_of_its_own_is_reported_dropped_once(workspace_database, slot):
    with TestClient(api.app) as client:
        assert client.put("/api/criteria", json={"residence": "BR", "skills": ["Build pipelines"]}).status_code == 200
        assert client.put("/api/schedule", json={"mode": "daily", "times": ["08:00"], "timezone": "UTC"}).status_code == 200
    with store.db(control=True) as conn:
        # Anchor the schedule between the slot and the one a day earlier, whatever time of day the test runs.
        conn.execute("UPDATE profile SET data=jsonb_set(data,'{search_schedule,anchor}',to_jsonb(%s::text))",
                     ((slot - timedelta(hours=12)).isoformat(),))
        late = slot + CATCH_UP + timedelta(minutes=1)
        assert [dropped for _, dropped in stops._dropped_search_slots(conn, late)] == [slot]
        assert not stops._dropped_search_slots(conn, slot + timedelta(hours=1))
        # A search queued for a later slot after a restart does not cover the expired one.
        conn.execute("""INSERT INTO runs(workspace_id,id,kind,scheduled_for)
                        SELECT workspace_id,gen_random_uuid(),'search',%s FROM profile""", (slot + timedelta(days=1),))
        assert [dropped for _, dropped in stops._dropped_search_slots(conn, late + timedelta(days=1))] == [slot]
        conn.execute("UPDATE runs SET scheduled_for=%s", (slot,))
        assert not stops._dropped_search_slots(conn, late)
        # Checks before and after midnight UTC write one stop for the slot.
        workspace_id = conn.execute("SELECT workspace_id FROM profile").fetchone()["workspace_id"]
    for _ in range(2):
        stops.record("watchdog", "search_slot_dropped", workspace_id, day=slot.date())
        stops._seen.clear()
    with store.db(control=True) as conn:
        assert conn.execute("SELECT count(*) AS n FROM rolewatch_control.stops WHERE reason='search_slot_dropped'"
                            ).fetchone()["n"] == 1
