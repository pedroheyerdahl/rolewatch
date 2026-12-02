from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from rolewatch.schedule import SearchSchedule, due_slot, public_schedule


ZONE = ZoneInfo("America/Sao_Paulo")
MONDAY = datetime(2026, 11, 30, 9, tzinfo=ZONE)


def test_weekly_slots_respect_weekdays():
    weekly = SearchSchedule(timezone=ZONE.key, mode="weekly", weekdays=[0, 2], times=["08:30"]).stored(MONDAY)
    assert due_slot(MONDAY, weekly) == MONDAY.replace(hour=8, minute=30)
    assert due_slot(MONDAY + timedelta(days=1), weekly) == MONDAY.replace(hour=8, minute=30)


def test_daily_slots_and_weekly_validation():
    daily = SearchSchedule(mode="daily", timezone=ZONE.key, times=["08:00", "10:00"]).stored(MONDAY)
    assert due_slot(MONDAY, daily) == MONDAY.replace(hour=8)
    with pytest.raises(ValueError):
        SearchSchedule(timezone=ZONE.key, mode="weekly", weekdays=[], times=["08:00"])


def test_saved_zone_controls_daily_and_weekly_wall_times():
    utc = ZoneInfo("UTC")
    configured = datetime(2026, 12, 1, 0, tzinfo=utc)
    for settings in ({"mode": "daily", "times": ["09:00"]}, {"mode": "weekly", "times": ["09:00"], "weekdays": [1]}):
        rule = SearchSchedule(**settings, timezone="Asia/Tokyo").stored(configured)
        assert public_schedule(rule)["timezone"] == "Asia/Tokyo"
        now = datetime(2026, 12, 8, 0, tzinfo=utc)
        assert due_slot(now, rule) == now
    with pytest.raises(ValueError, match="time zone"):
        SearchSchedule(mode="daily", timezone="Not/AZone")
