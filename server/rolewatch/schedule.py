"""User schedule validation and calculation of due search slots."""
from datetime import datetime, time, timedelta, UTC
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

# A slot the worker missed (a deploy, a restart, a stuck tick) still runs this long after it, then it counts as dropped.
CATCH_UP = timedelta(hours=12)
Weekday = Literal[0, 1, 2, 3, 4, 5, 6]


def schedule_zone(rule):
    return ZoneInfo(rule["timezone"])


class SearchSchedule(BaseModel):
    timezone: str | None = Field(default=None, max_length=100)
    mode: Literal["daily", "weekly"]
    times: list[str] = Field(default_factory=list, max_length=24)
    weekdays: list[Weekday] = Field(default_factory=list, max_length=7)

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, name):
        if name is not None:
            try:
                ZoneInfo(name)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValueError("Choose a valid IANA time zone.") from exc
        return name

    @field_validator("times")
    @classmethod
    def clock_times(cls, values):
        for value in values:
            if datetime.strptime(value, "%H:%M").strftime("%H:%M") != value:
                raise ValueError("Choose a time in hours and minutes.")
        return sorted(set(values))

    @model_validator(mode="after")
    def check_options(self):
        if self.mode == "weekly" and (not self.weekdays or len(self.times) != 1):
            raise ValueError("Choose at least one weekday and a time.")
        return self

    def stored(self, now, *, previous=None):
        zone = ZoneInfo(self.timezone) if self.timezone else (
            schedule_zone(previous) if previous else ZoneInfo("UTC"))
        settings = {"mode": self.mode, "times": self.times, "timezone": zone.key}
        if self.mode == "weekly":
            settings["weekdays"] = sorted(set(self.weekdays))
        if previous and public_schedule(previous) == public_schedule(settings):
            # Saving unchanged settings keeps the slot but marks the rule as the user's own.
            return {key: value for key, value in previous.items() if key != "source"}
        return {**settings, "anchor": now.astimezone(UTC).isoformat()}


def weekly_from(now, zone_name):
    """Repeat a search weekly at this local time, the default until the user picks a schedule."""
    try:
        zone = ZoneInfo(zone_name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
    local = now.astimezone(zone)
    rule = SearchSchedule(mode="weekly", times=[local.strftime("%H:%M")], weekdays=[local.weekday()],
                          timezone=zone.key).stored(now)
    return {**rule, "source": "default"}


def public_schedule(rule):
    return {key: value for key, value in rule.items() if key not in ("anchor", "source")}


def latest_slot(now, rule, *, within=CATCH_UP):
    """Return the newest configured slot that began at or before now, no more than `within` ago.

    A slot stays due for the whole window, not just its first minute, so a worker that was busy or down when it began
    still queues it. The slot's unique run keeps that to one run."""
    zone, earliest = schedule_zone(rule), now - within
    anchor = datetime.fromisoformat(rule["anchor"]) if rule.get("anchor") else None
    local_now = now.astimezone(zone)
    for days_back in range(within.days + 2):
        day = local_now.date() - timedelta(days=days_back)
        if rule["mode"] == "weekly" and day.weekday() not in rule["weekdays"]:
            continue
        for clock in sorted(rule["times"], reverse=True):
            local = datetime.combine(day, time.fromisoformat(clock), zone)
            slot = local.astimezone(UTC)
            # A wall time the clock skips, or repeats, has no slot in that second hour.
            if slot.astimezone(zone).replace(tzinfo=None) != local.replace(tzinfo=None):
                continue
            if earliest <= slot <= now and (anchor is None or slot >= anchor):
                return slot
    return None


def unqueued_slot(now, schedule, *, within=CATCH_UP):
    """Return latest_slot unless the workspace already queued it or a later one (`schedule` is a scheduled_searches row)."""
    slot = latest_slot(now, schedule["rule"], within=within)
    queued = schedule["queued_slot"]
    return slot if slot is not None and not (queued and queued >= slot) else None
