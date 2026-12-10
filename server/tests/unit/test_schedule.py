from datetime import datetime, timedelta, UTC
from zoneinfo import ZoneInfo

import pytest

from rolewatch.schedule import CATCH_UP, SearchSchedule, latest_slot, slots, public_schedule, weekly_from


ZONE = ZoneInfo("America/Sao_Paulo")
MONDAY = datetime(2026, 11, 30, 9, tzinfo=ZONE)


def test_weekly_slot_requires_the_configured_weekday():
    monday_slot = MONDAY.replace(hour=8, minute=30)
    weekly = SearchSchedule(timezone=ZONE.key, mode="weekly", weekdays=[0, 2], times=["08:30"]).stored(
        monday_slot - timedelta(days=1)
    )
    assert latest_slot(monday_slot + timedelta(seconds=59), weekly) == monday_slot
    assert latest_slot(monday_slot + timedelta(minutes=1), weekly) == monday_slot
    assert latest_slot(monday_slot + timedelta(days=1), weekly) is None
    with pytest.raises(ValueError):
        SearchSchedule(timezone=ZONE.key, mode="weekly", weekdays=[], times=["08:00"])


@pytest.mark.parametrize(("zone_name", "expected"), [(ZONE.key, ZONE.key), ("Not/AZone", "UTC"), (None, "UTC")])
def test_default_schedule_repeats_the_first_search_next_week(zone_name, expected):
    started = MONDAY.replace(minute=7, second=30)
    rule = weekly_from(started.astimezone(UTC), zone_name)
    local = started.astimezone(ZoneInfo(expected))
    assert public_schedule(rule) == {"mode": "weekly", "times": [local.strftime("%H:%M")],
                                     "weekdays": [local.weekday()], "timezone": expected}
    assert rule["source"] == "default"
    slot = local.replace(second=0)
    assert latest_slot(started, rule) is None
    assert latest_slot(slot + timedelta(days=7), rule) == slot + timedelta(days=7)
    confirmed = SearchSchedule(**public_schedule(rule)).stored(started + timedelta(days=1), previous=rule)
    assert confirmed == {key: value for key, value in rule.items() if key != "source"}


def test_a_slot_stays_due_until_the_catch_up_window_ends_and_the_newest_one_wins():
    daily = SearchSchedule(mode="daily", timezone=ZONE.key, times=["08:00", "10:00"]).stored(MONDAY)
    slot = MONDAY.replace(hour=10)
    assert latest_slot(MONDAY, daily) is None
    assert latest_slot(slot - timedelta(seconds=1), daily) is None
    assert latest_slot(slot + timedelta(seconds=59), daily) == slot
    assert latest_slot(slot + timedelta(minutes=1), daily) == slot
    assert latest_slot(slot + CATCH_UP, daily) == slot
    assert latest_slot(slot + CATCH_UP + timedelta(minutes=1), daily) is None
    assert list(slots(slot + CATCH_UP + timedelta(minutes=1), daily, within=timedelta(days=1)))[-1] == slot
    assert latest_slot(MONDAY.replace(hour=21), daily) == slot


def test_saving_a_schedule_after_the_slot_starts_skips_that_slot():
    slot = MONDAY.replace(hour=8)
    saved_at = slot + timedelta(seconds=15)
    daily = SearchSchedule(mode="daily", timezone=ZONE.key, times=["08:00"]).stored(saved_at)
    assert latest_slot(saved_at, daily) is None
    assert latest_slot(slot + timedelta(days=1), daily) == slot + timedelta(days=1)


def test_daily_slot_occurs_once_when_the_clock_goes_back():
    zone = ZoneInfo("America/New_York")
    first = datetime(2026, 11, 1, 1, 30, tzinfo=zone)
    daily = SearchSchedule(mode="daily", timezone=zone.key, times=["01:30"]).stored(first - timedelta(days=1))
    assert latest_slot(first, daily) == first.astimezone(UTC)
    assert latest_slot(first.replace(fold=1), daily) == first.astimezone(UTC)


def test_saved_zone_controls_daily_and_weekly_wall_times():
    utc = ZoneInfo("UTC")
    configured = datetime(2026, 12, 1, 0, tzinfo=utc)
    for settings in ({"mode": "daily", "times": ["09:00"]}, {"mode": "weekly", "times": ["09:00"], "weekdays": [1]}):
        rule = SearchSchedule(**settings, timezone="Asia/Tokyo").stored(configured)
        assert public_schedule(rule)["timezone"] == "Asia/Tokyo"
        now = datetime(2026, 12, 8, 0, tzinfo=utc)
        assert latest_slot(now, rule) == now
    with pytest.raises(ValueError, match="time zone"):
        SearchSchedule(mode="daily", timezone="Not/AZone")
