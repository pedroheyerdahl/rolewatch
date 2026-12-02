from contextlib import nullcontext
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from rolewatch import worker
from rolewatch.schedule import LEGACY_SEARCH_ZONE, SearchSchedule

@pytest.mark.parametrize("morning_finished", [False, True])
def test_evening_collection_runs_after_a_morning_search_spans_the_slot(monkeypatch, morning_finished, conn):
    monkeypatch.setenv("EXA_API_KEY", "fixture-key")
    zone = ZoneInfo("America/Sao_Paulo")
    morning = datetime(2026, 11, 19, 8, tzinfo=zone)
    evening = morning.replace(hour=19)
    started_at = morning - timedelta(hours=1)
    rule = SearchSchedule(times=["08:00", "19:00"], timezone=zone.key).stored(started_at)
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 11:00:00+00'")
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    worker.scheduled_run(morning, morning + timedelta(minutes=1), rule)
    assert conn.execute("SELECT kind FROM runs").fetchall() == []
    worker.scheduled_run(morning, started_at, rule)
    worker.scheduled_run(evening, started_at, rule)
    assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]
    conn.execute("UPDATE runs SET state=%s,collection_started_at=created_at,finished_at=%s",
                 ("complete" if morning_finished else "screening",
                  evening + timedelta(minutes=20) if morning_finished else None))
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 22:30:00+00'")
    worker.scheduled_run(evening + timedelta(minutes=30), started_at, rule)
    conn.execute("UPDATE runs SET state='complete',collection_started_at=created_at WHERE kind='live'")
    worker.scheduled_run(evening + timedelta(minutes=31), started_at, rule)
    assert conn.execute("SELECT kind FROM runs ORDER BY created_at").fetchall() == [
        {"kind": "search"}, {"kind": "live"},
    ]


def test_a_missed_calendar_search_runs_once_after_worker_restart(monkeypatch, conn):
    zone = ZoneInfo("America/Sao_Paulo")
    configured = datetime(2026, 11, 19, 8, tzinfo=zone)
    now = configured.replace(hour=12)
    rule = {"mode": "once", "timezone": zone.key, "date": "2026-11-19", "times": ["09:00"]}
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 15:00:00+00'")
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    worker.scheduled_run(now, now, rule)
    conn.execute("UPDATE runs SET state='complete'")
    worker.scheduled_run(now + timedelta(minutes=1), now, rule)
    assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]


@pytest.mark.parametrize("settings", [
    {"mode": "interval", "date": "2026-11-19", "times": ["09:15"], "hours": 4},
    {"mode": "cron", "expression": "15 9 * * *"},
])
def test_first_recurring_search_queues_at_the_scheduled_minute(monkeypatch, settings, conn):
    saved_at = datetime(2026, 11, 19, 8, tzinfo=LEGACY_SEARCH_ZONE)
    start = saved_at.replace(hour=9, minute=15)
    anchor = start if settings["mode"] == "interval" else saved_at
    rule = {**settings, "timezone": LEGACY_SEARCH_ZONE.key, "anchor": anchor.isoformat()}
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 12:15:00+00'")
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    worker.scheduled_run(start - timedelta(seconds=1), saved_at, rule)
    assert not conn.execute("SELECT 1 FROM runs").fetchall()
    worker.scheduled_run(start, saved_at, rule)
    conn.execute("UPDATE runs SET state='complete'")
    worker.scheduled_run(start + timedelta(seconds=30), saved_at, rule)
    assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]


def test_saved_schedule_overrides_the_environment_and_can_pause(api_client, monkeypatch):
    assert api_client.get("/api/schedule").json() == {"times": ["08:00", "19:00"], "timezone": "America/Sao_Paulo"}
    assert api_client.put("/api/schedule", json={"times": ["25:30"]}).status_code == 422
    assert api_client.put("/api/schedule", json={"times": ["19:00", "08:00", "08:00"]}).status_code == 200
    monkeypatch.setenv("ROLEWATCH_SEARCH_TIMES", "12:00")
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
    state = worker.WorkerState(due - timedelta(hours=1))
    worker.check_schedule(state, due, 0)
    assert not conn.execute("SELECT 1 FROM runs").fetchone()

    assert api_client.put("/api/criteria", json={
        "residence": "JP", "salary_minimum": 60000, "skills": ["Build data pipelines"],
    }).status_code == 200
    worker.check_schedule(state, due + timedelta(seconds=30), 30)
    assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]
