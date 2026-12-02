from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from rolewatch.schedule import SearchSchedule, due_slot, public_schedule


ZONE = ZoneInfo("America/Sao_Paulo")
MONDAY = datetime(2026, 11, 30, 9, tzinfo=ZONE)


def test_recurring_slots_respect_weekdays_and_interval_anchor():
    weekly = SearchSchedule(timezone=ZONE.key, mode="weekly", weekdays=[0, 2], times=["08:30"]).stored(MONDAY)
    assert due_slot(MONDAY, weekly) == MONDAY.replace(hour=8, minute=30)
    assert due_slot(MONDAY + timedelta(days=1), weekly) == MONDAY.replace(hour=8, minute=30)
    request = SearchSchedule(timezone=ZONE.key, mode="interval", hours=3, date="2026-12-01", times=["10:15"])
    interval = request.stored(MONDAY)
    start = datetime(2026, 12, 1, 10, 15, tzinfo=ZONE)
    assert due_slot(start - timedelta(seconds=1), interval) is None
    assert due_slot(start, interval) == start
    assert due_slot(start + timedelta(hours=7), interval) == start + timedelta(hours=6)
    assert request.stored(start + timedelta(days=1), previous=interval) == interval

    old = {"mode": "interval", "hours": 3, "anchor": MONDAY.isoformat()}
    assert due_slot(MONDAY + timedelta(hours=2), old) is None
    assert due_slot(MONDAY + timedelta(hours=7), old) == MONDAY + timedelta(hours=6)
    assert public_schedule(old)["times"] == ["12:00"]
    assert SearchSchedule(**public_schedule(old)).stored(start, previous=old) == old


def test_cron_reports_next_search_and_matches_the_scheduled_minute():
    current = datetime(2026, 11, 30, 8, 55, tzinfo=ZONE)
    rule = SearchSchedule(timezone=ZONE.key, mode="cron", expression="15 9 * * MON-FRI").stored(current)
    monday = MONDAY.replace(minute=15)
    assert public_schedule(rule, now=current)["next_run"] == monday.isoformat()
    assert due_slot(monday, rule) == monday
    assert due_slot(monday + timedelta(seconds=31), rule) == monday
    assert due_slot(monday + timedelta(days=6), rule) == monday + timedelta(days=4)
    for value in ("@hourly", "60 9 * * *", "0 9 31 2 *"):
        with pytest.raises(ValueError, match="valid five-field cron"):
            SearchSchedule(timezone=ZONE.key, mode="cron", expression=value).stored(current)


def test_cron_does_not_select_a_future_slot_during_daylight_saving_rollback():
    utc = ZoneInfo("UTC")
    first_slot = datetime(2026, 11, 1, 5, 30, tzinfo=utc)
    second_slot = first_slot + timedelta(hours=1)
    rule = SearchSchedule(timezone="America/New_York", mode="cron", expression="30 1 * * *").stored(
        first_slot - timedelta(hours=1))
    assert due_slot(first_slot + timedelta(minutes=29, seconds=30), rule).astimezone(utc) == first_slot
    assert due_slot(second_slot - timedelta(seconds=1), rule).astimezone(utc) == first_slot
    assert due_slot(second_slot, rule).astimezone(utc) == second_slot


def test_calendar_and_legacy_daily_slots():
    once = SearchSchedule(timezone=ZONE.key, mode="once", date="2026-11-30", times=["11:00"]).stored(MONDAY)
    assert due_slot(MONDAY, once) is None
    assert due_slot(MONDAY + timedelta(hours=4), once) == MONDAY.replace(hour=11)
    assert due_slot(MONDAY, {"mode": "daily", "times": ["8:00", "10:00"]}) == MONDAY.replace(hour=8)
    with pytest.raises(ValueError):
        SearchSchedule(timezone=ZONE.key, mode="weekly", weekdays=[], times=["08:00"])
    with pytest.raises(ValueError):
        SearchSchedule(timezone=ZONE.key, mode="once", date="2026-11-29", times=["11:00"]).stored(MONDAY)


def test_saved_zone_controls_daily_and_weekly_wall_times():
    utc = ZoneInfo("UTC")
    configured = datetime(2026, 12, 1, 0, tzinfo=utc)
    for settings in ({"times": ["09:00"]}, {"mode": "weekly", "times": ["09:00"], "weekdays": [1]}):
        rule = SearchSchedule(**settings, timezone="Asia/Tokyo").stored(configured)
        assert public_schedule(rule)["timezone"] == "Asia/Tokyo"
        now = datetime(2026, 12, 8, 0, tzinfo=utc)
        assert due_slot(now, rule) == now
    with pytest.raises(ValueError, match="time zone"):
        SearchSchedule(timezone="Not/AZone")
