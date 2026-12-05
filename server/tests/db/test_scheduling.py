import json
from contextlib import nullcontext
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from rolewatch import api, store, worker
from rolewatch.schedule import SearchSchedule

@pytest.mark.parametrize("morning_finished", [False, True])
def test_evening_collection_runs_after_a_morning_search_spans_the_slot(morning_finished, conn):
    zone = ZoneInfo("America/Sao_Paulo")
    morning = datetime(2026, 11, 19, 8, tzinfo=zone)
    evening = morning.replace(hour=19)
    rule = SearchSchedule(mode="daily", times=["08:00", "19:00"], timezone=zone.key).stored(morning - timedelta(hours=1))
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 11:00:00+00'")
    worker.scheduled_run(conn, morning, rule)
    worker.scheduled_run(conn, evening, rule)
    assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]
    conn.execute("UPDATE runs SET state=%s,collection_started_at=created_at,finished_at=%s",
                 ("complete" if morning_finished else "screening",
                  evening + timedelta(minutes=20) if morning_finished else None))
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 22:30:00+00'")
    worker.scheduled_run(conn, evening + timedelta(minutes=30), rule)
    conn.execute("UPDATE runs SET state='complete',collection_started_at=created_at WHERE kind='live'")
    worker.scheduled_run(conn, evening + timedelta(minutes=31), rule)
    assert conn.execute("SELECT kind FROM runs ORDER BY created_at").fetchall() == [
        {"kind": "search"}, {"kind": "live"},
    ]


@pytest.mark.parametrize(("update_kind", "update_state", "legacy_source"), [
    (None, None, None), ("live", "screening", "profile"), ("live", "screening", "criteria"),
    ("rescreen", "queued", None), ("rescreen", "running", None),
])
def test_a_missed_daily_search_runs_once_after_worker_restart(conn, update_kind, update_state, legacy_source):
    zone = ZoneInfo("America/Sao_Paulo")
    configured = datetime(2026, 11, 19, 8, tzinfo=zone)
    now = configured.replace(hour=12)
    rule = SearchSchedule(mode="daily", timezone=zone.key, times=["09:00"]).stored(configured)
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 15:00:00+00'")
    if update_kind:
        receipts = [{"id": legacy_source, "state": "ok"}] if legacy_source else []
        conn.execute("INSERT INTO runs(id,kind,state,collection_started_at,sources) "
                     "VALUES (gen_random_uuid(),%s,%s,%s,%s)",
                     (update_kind, update_state, now, Jsonb(receipts)))
    worker.scheduled_run(conn, now, rule)
    conn.execute("UPDATE runs SET state='complete' WHERE kind='search'")
    worker.scheduled_run(conn, now + timedelta(minutes=1), rule)
    assert conn.execute("SELECT kind FROM runs WHERE kind='search'").fetchall() == [{"kind": "search"}]


@pytest.mark.parametrize(("state", "next_kind"), [
    ("queued", "search"),
    ("running", "search"),
    ("screening", "live"),
])
def test_cancelled_search_only_counts_as_the_days_search_after_collection(conn, api_client, state, next_kind):
    zone = ZoneInfo("America/Sao_Paulo")
    slot = datetime(2026, 11, 19, 8, tzinfo=zone)
    rule = SearchSchedule(mode="daily", timezone=zone.key, times=["08:00"]).stored(slot - timedelta(hours=1))
    run_id = store.enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET created_at=%s WHERE id=%s", (slot - timedelta(minutes=5), run_id))
    if state != "queued":
        conn.execute("""UPDATE runs SET state=%s,collection_started_at=created_at,
                        sources='[{"id":"hn:jobs"},{"id":"agent:done"}]' WHERE id=%s""", (state, run_id))
    assert api_client.post(f"/api/runs/{run_id}/cancel").status_code == 200
    worker.scheduled_run(conn, slot, rule)
    assert conn.execute("SELECT kind FROM runs WHERE state='queued'").fetchall() == [{"kind": next_kind}]


@pytest.mark.parametrize(("searched_yesterday", "kind"), [(False, "search"), (True, "live")])
def test_recurring_search_catches_up_across_midnight_once_after_restart(conn, searched_yesterday, kind):
    zone = ZoneInfo("America/Sao_Paulo")
    restarted = datetime(2026, 11, 20, 0, 1, tzinfo=zone)
    rule = SearchSchedule(mode="daily", times=["23:59"], timezone=zone.key).stored(restarted - timedelta(days=1))
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-20 03:01:00+00'")
    if searched_yesterday:
        conn.execute("""INSERT INTO runs(id,kind,state,created_at) VALUES
            (gen_random_uuid(),'search','complete','2026-11-19 11:00:00+00')""")
    worker.scheduled_run(conn, restarted, rule)
    conn.execute("UPDATE runs SET state='complete'")
    worker.scheduled_run(conn, restarted + timedelta(minutes=1), rule)
    assert conn.execute("SELECT kind FROM runs WHERE created_at >= %s", (restarted,)).fetchall() == [{"kind": kind}]


def test_worker_heartbeat_reports_search_and_storage_maintenance_progress(monkeypatch, conn, capsys):
    conn.execute("""INSERT INTO runs(id,kind,state,finished_at) VALUES
        (gen_random_uuid(),'search','complete','2026-11-19 10:00:00+00'),
        (gen_random_uuid(),'search','partial','2026-11-19 11:00:00+00'),
        (gen_random_uuid(),'live','complete','2026-11-19 12:00:00+00')""")
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    monkeypatch.setattr(worker, "maintain_screening_storage", lambda _: (2, 3))
    now = datetime(2026, 11, 19, 13, tzinfo=ZoneInfo("UTC"))
    worker.check_schedule(worker.WorkerState(), now, 0)
    heartbeat, = [row for row in map(json.loads, capsys.readouterr().out.splitlines())
                  if row["message"] == "worker_heartbeat"]
    assert heartbeat["last_successful_search_at"] == "2026-11-19T10:00:00+00:00"
    assert heartbeat["checkpoint_threads_pruned"] == 2
    assert heartbeat["assessment_inputs_retired"] == 3


def test_saved_schedule_can_pause(api_client):
    assert api_client.get("/api/schedule").json() == {"mode": "daily", "times": [], "timezone": None}
    assert api_client.put("/api/schedule", json={"times": ["08:00"]}).status_code == 422
    assert api_client.put("/api/schedule", json={"mode": "daily", "times": ["25:30"]}).status_code == 422
    assert api_client.put("/api/schedule", json={"mode": "daily", "times": ["19:00", "08:00", "08:00"],
                                                "timezone": "America/Sao_Paulo"}).status_code == 200
    assert api_client.get("/api/schedule").json() == {"mode": "daily", "times": ["08:00", "19:00"], "timezone": "America/Sao_Paulo"}
    assert api_client.put("/api/schedule", json={"mode": "daily", "times": []}).status_code == 200
    assert api_client.get("/api/schedule").json()["times"] == []


def test_scheduled_search_waits_for_saved_search_preferences(monkeypatch, conn, api_client):
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    monkeypatch.setattr(worker, "maintain_screening_storage", lambda _: (0, 0))
    zone = ZoneInfo("Asia/Tokyo")
    assert api_client.put("/api/schedule", json={"mode": "daily", "times": ["09:00"], "timezone": zone.key}).status_code == 200
    tomorrow = (datetime.now(zone) + timedelta(days=1)).date()
    due = datetime.combine(tomorrow, time(9), tzinfo=zone)
    state = worker.WorkerState()
    worker.check_schedule(state, due, 0)
    assert not conn.execute("SELECT 1 FROM runs").fetchone()

    assert api_client.put("/api/criteria", json={
        "residence": "JP", "salary_minimum": 60000, "skills": ["Build data pipelines"],
    }).status_code == 200
    worker.check_schedule(state, due + timedelta(seconds=30), 30)
    assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]


def test_pause_committed_during_worker_check_prevents_catch_up(disposable_database, monkeypatch):
    store.initialize()
    zone = ZoneInfo("UTC")
    tomorrow = datetime.now(zone).date() + timedelta(days=1)
    restarted = datetime.combine(tomorrow, time(9, 1), tzinfo=zone)

    with TestClient(api.app) as client:
        assert client.put("/api/schedule", json={"mode": "daily", "times": ["09:00"], "timezone": zone.key}).status_code == 200
        assert client.put("/api/criteria", json={
            "residence": "BR", "salary_minimum": 90000, "skills": ["Build production AI systems"],
        }).status_code == 200

        def pause_during_checkpoint_cleanup(_):
            response = client.put("/api/schedule", json={"mode": "daily", "times": [], "timezone": zone.key})
            assert response.status_code == 200
            return 0, 0

        monkeypatch.setattr(worker, "maintain_screening_storage", pause_during_checkpoint_cleanup)
        worker.check_schedule(worker.WorkerState(), restarted, 0)

    with store.db() as conn:
        assert not conn.execute("SELECT 1 FROM runs").fetchone()
