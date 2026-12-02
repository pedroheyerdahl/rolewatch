from contextlib import nullcontext
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from rolewatch import worker
from rolewatch.schedule import SEARCH_ZONE, SearchSchedule

pytestmark = pytest.mark.db


@pytest.mark.parametrize("morning_finished", [False, True])
def test_evening_collection_runs_after_a_morning_search_spans_the_slot(monkeypatch, morning_finished, conn):
    monkeypatch.setenv("EXA_API_KEY", "fixture-key")
    zone = ZoneInfo("America/Sao_Paulo")
    morning = datetime(2026, 11, 19, 8, tzinfo=zone)
    evening = morning.replace(hour=19)
    started_at = morning - timedelta(hours=1)
    times = [time(8), time(19)]
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 11:00:00+00'")
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    worker.scheduled_run(morning, morning + timedelta(minutes=1), times)
    assert conn.execute("SELECT kind FROM runs").fetchall() == []
    worker.scheduled_run(morning, started_at, times)
    worker.scheduled_run(evening, started_at, times)
    assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]
    conn.execute("UPDATE runs SET state=%s,collection_started_at=created_at,finished_at=%s",
                 ("complete" if morning_finished else "screening",
                  evening + timedelta(minutes=20) if morning_finished else None))
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 22:30:00+00'")
    worker.scheduled_run(evening + timedelta(minutes=30), started_at, times)
    conn.execute("UPDATE runs SET state='complete',collection_started_at=created_at WHERE kind='live'")
    worker.scheduled_run(evening + timedelta(minutes=31), started_at, times)
    assert conn.execute("SELECT kind FROM runs ORDER BY created_at").fetchall() == [
        {"kind": "search"}, {"kind": "live"},
    ]


def test_a_missed_calendar_search_runs_once_after_worker_restart(monkeypatch, conn):
    zone = ZoneInfo("America/Sao_Paulo")
    configured = datetime(2026, 11, 19, 8, tzinfo=zone)
    now = configured.replace(hour=12)
    rule = SearchSchedule(mode="once", date="2026-11-19", times=["09:00"]).stored(configured)
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 15:00:00+00'")
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    worker.scheduled_run(now, now, [], rule)
    conn.execute("UPDATE runs SET state='complete'")
    worker.scheduled_run(now + timedelta(minutes=1), now, [], rule)
    assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]


@pytest.mark.parametrize("settings", [
    {"mode": "interval", "date": "2026-11-19", "times": ["09:15"], "hours": 4},
    {"mode": "cron", "expression": "15 9 * * *"},
])
def test_first_recurring_search_queues_at_the_scheduled_minute(monkeypatch, settings, conn):
    saved_at = datetime(2026, 11, 19, 8, tzinfo=SEARCH_ZONE)
    start = saved_at.replace(hour=9, minute=15)
    rule = SearchSchedule(**settings).stored(saved_at)
    conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 12:15:00+00'")
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    worker.scheduled_run(start - timedelta(seconds=1), saved_at, [], rule)
    assert not conn.execute("SELECT 1 FROM runs").fetchall()
    worker.scheduled_run(start, saved_at, [], rule)
    conn.execute("UPDATE runs SET state='complete'")
    worker.scheduled_run(start + timedelta(seconds=30), saved_at, [], rule)
    assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]


def test_saved_schedule_overrides_the_environment_and_can_pause(api_client):
    assert api_client.get("/api/schedule").json() == {"times": ["08:00", "19:00"]}
    assert api_client.put("/api/schedule", json={"times": ["25:30"]}).status_code == 422
    for times in (["19:00", "08:00", "08:00"], []):
        assert api_client.put("/api/schedule", json={"times": times}).status_code == 200
        assert api_client.get("/api/schedule").json()["times"] == sorted(set(times))
