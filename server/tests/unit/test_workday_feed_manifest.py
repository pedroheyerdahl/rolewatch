from datetime import UTC, datetime, timedelta

from rolewatch import workday_feed


def test_the_workday_file_reader_checks_the_manifest_at_most_hourly_whatever_it_finds(monkeypatch):
    checks = []

    def unavailable_manifest():
        checks.append(1)
        raise OSError("down")

    monkeypatch.setenv("ROLEWATCH_WORKDAY_FEED", "on")
    monkeypatch.setattr(workday_feed, "_checked_at", None)
    monkeypatch.setattr(workday_feed, "latest_file", unavailable_manifest)
    now = datetime(2026, 12, 9, 15, tzinfo=UTC)
    for minutes in (0, 1, 59, 60):
        workday_feed.feed_tick(now=now + timedelta(minutes=minutes))
    assert len(checks) == 2
