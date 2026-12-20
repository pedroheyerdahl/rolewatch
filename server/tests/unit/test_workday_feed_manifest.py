from datetime import UTC, datetime, timedelta

from rolewatch import stops, workday_feed


def test_the_workday_file_reader_checks_the_manifest_at_most_hourly_whatever_it_finds(monkeypatch, caplog):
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
    # A missed check is not a failed import: it goes in the digest, and the stale-file watchdog covers a real stall.
    missed = {stops._stop(record) for record in caplog.records if record.getMessage() in stops.STOPS}
    assert missed == {("workday_manifest_unavailable", "operation_failed", None)}
    assert not stops._urgent(*missed.pop())
