import json
from contextlib import nullcontext
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from rolewatch import api, store, worker
from rolewatch.schedule import LEGACY_SEARCH_ZONE, SearchSchedule

@pytest.mark.parametrize("morning_finished", [False, True])
def test_evening_collection_runs_after_a_morning_search_spans_the_slot(morning_finished, conn):
    zone = ZoneInfo("America/Sao_Paulo")
    morning = datetime(2026, 11, 19, 8, tzinfo=zone)
    evening = morning.replace(hour=19)
    rule = SearchSchedule(times=["08:00", "19:00"], timezone=zone.key).stored(morning - timedelta(hours=1))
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


def test_a_missed_calendar_search_runs_once_after_worker_restart(conn):
    zone = ZoneInfo("America/Sao_Paulo")
    configured = datetime(2026, 11, 19, 8, tzinfo=zone)
    now = configured.replace(hour=12)
    rule = {"mode": "once", "timezone": zone.key, "date": "2026-11-19", "times": ["09:00"]}
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 15:00:00+00'")
    worker.scheduled_run(conn, now, rule)
    conn.execute("UPDATE runs SET state='complete'")
    worker.scheduled_run(conn, now + timedelta(minutes=1), rule)
    assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]


@pytest.mark.parametrize(("searched_yesterday", "kind"), [(False, "search"), (True, "live")])
def test_recurring_search_catches_up_across_midnight_once_after_restart(conn, searched_yesterday, kind):
    zone = LEGACY_SEARCH_ZONE
    restarted = datetime(2026, 11, 20, 0, 1, tzinfo=zone)
    rule = SearchSchedule(times=["23:59"], timezone=zone.key).stored(restarted - timedelta(days=1))
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-20 03:01:00+00'")
    if searched_yesterday:
        conn.execute("""INSERT INTO runs(id,kind,state,created_at) VALUES
            (gen_random_uuid(),'search','complete','2026-11-19 11:00:00+00')""")
    worker.scheduled_run(conn, restarted, rule)
    conn.execute("UPDATE runs SET state='complete'")
    worker.scheduled_run(conn, restarted + timedelta(minutes=1), rule)
    assert conn.execute("SELECT kind FROM runs WHERE created_at >= %s", (restarted,)).fetchall() == [{"kind": kind}]


def test_worker_heartbeat_reports_last_completed_full_search(monkeypatch, conn, capsys):
    conn.execute("""INSERT INTO runs(id,kind,state,finished_at) VALUES
        (gen_random_uuid(),'search','complete','2026-11-19 10:00:00+00'),
        (gen_random_uuid(),'search','partial','2026-11-19 11:00:00+00'),
        (gen_random_uuid(),'live','complete','2026-11-19 12:00:00+00')""")
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    monkeypatch.setattr(worker, "prune_completed_checkpoints", lambda _: None)
    now = datetime(2026, 11, 19, 13, tzinfo=ZoneInfo("UTC"))
    worker.check_schedule(worker.WorkerState(), now, 0)
    heartbeat, = [row for row in map(json.loads, capsys.readouterr().out.splitlines())
                  if row["message"] == "worker_heartbeat"]
    assert heartbeat["last_successful_search_at"] == "2026-11-19T10:00:00+00:00"


@pytest.mark.parametrize("settings", [
    {"mode": "interval", "date": "2026-11-19", "times": ["09:15"], "hours": 4},
    {"mode": "cron", "expression": "15 9 * * *"},
])
def test_first_recurring_search_queues_at_the_scheduled_minute(settings, conn):
    saved_at = datetime(2026, 11, 19, 8, tzinfo=LEGACY_SEARCH_ZONE)
    start = saved_at.replace(hour=9, minute=15)
    anchor = start if settings["mode"] == "interval" else saved_at
    rule = {**settings, "timezone": LEGACY_SEARCH_ZONE.key, "anchor": anchor.isoformat()}
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 12:15:00+00'")
    worker.scheduled_run(conn, start - timedelta(seconds=1), rule)
    assert not conn.execute("SELECT 1 FROM runs").fetchall()
    worker.scheduled_run(conn, start, rule)
    conn.execute("UPDATE runs SET state='complete'")
    worker.scheduled_run(conn, start + timedelta(seconds=30), rule)
    assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]


def test_only_a_user_saved_schedule_enables_automatic_search(api_client, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_SEARCH_TIMES", "12:00")
    assert api_client.get("/api/schedule").json() == {"times": [], "timezone": None}
    assert api_client.put("/api/schedule", json={"times": ["25:30"]}).status_code == 422
    assert api_client.put("/api/schedule", json={"times": ["19:00", "08:00", "08:00"],
                                                "timezone": "America/Sao_Paulo"}).status_code == 200
    assert api_client.get("/api/schedule").json() == {"times": ["08:00", "19:00"], "timezone": "America/Sao_Paulo"}
    assert api_client.put("/api/schedule", json={"times": []}).status_code == 200
    assert api_client.get("/api/schedule").json()["times"] == []


def test_saved_advanced_schedule_keeps_running_until_replaced(conn, api_client):
    from psycopg.types.json import Jsonb

    schedule = {"mode": "cron", "expression": "15 9 * * *", "timezone": "Asia/Tokyo"}
    conn.execute("UPDATE profile SET data=data || %s", (Jsonb({"search_schedule": schedule}),))
    saved = api_client.get("/api/schedule").json()
    assert saved["mode"] == "cron" and saved["next_run"].endswith("+09:00")
    assert api_client.put("/api/schedule", json=schedule).status_code == 422
    assert api_client.get("/api/schedule").json()["expression"] == schedule["expression"]
    replacement = {"mode": "weekly", "times": ["09:00"], "weekdays": [0], "timezone": "Asia/Tokyo"}
    assert api_client.put("/api/schedule", json=replacement).json() == replacement


def test_scheduled_search_waits_for_saved_search_preferences(monkeypatch, conn, api_client):
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    monkeypatch.setattr(worker, "prune_completed_checkpoints", lambda _: None)
    zone = ZoneInfo("Asia/Tokyo")
    assert api_client.put("/api/schedule", json={"times": ["09:00"], "timezone": zone.key}).status_code == 200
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
        assert client.put("/api/schedule", json={"times": ["09:00"], "timezone": zone.key}).status_code == 200
        assert client.put("/api/criteria", json={
            "residence": "BR", "salary_minimum": 90000, "skills": ["Build production AI systems"],
        }).status_code == 200

        def pause_during_checkpoint_cleanup(_):
            response = client.put("/api/schedule", json={"times": [], "timezone": zone.key})
            assert response.status_code == 200

        monkeypatch.setattr(worker, "prune_completed_checkpoints", pause_during_checkpoint_cleanup)
        worker.check_schedule(worker.WorkerState(), restarted, 0)

    with store.db() as conn:
        assert not conn.execute("SELECT 1 FROM runs").fetchone()
