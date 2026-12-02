"""User schedule validation and calculation of due search slots."""
from datetime import datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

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
            return previous
        return {**settings, "anchor": now.astimezone(timezone.utc).isoformat()}


def public_schedule(rule):
    return {key: value for key, value in rule.items() if key != "anchor"}


def due_slot(now, rule):
    zone = schedule_zone(rule)
    local_now = now.astimezone(zone)
    instant = now.astimezone(timezone.utc)
    if rule["mode"] == "daily":
        times = [datetime.strptime(value, "%H:%M").time() for value in rule["times"]]
        slots = (datetime.combine(local_now.date() - timedelta(days=days_ago), at, tzinfo=zone).astimezone(timezone.utc)
                 for days_ago in (0, 1) for at in times)
        return max((slot for slot in slots if slot <= instant), default=None)
    at = time.fromisoformat(rule["times"][0])
    for days_ago in range(8):
        day = local_now.date() - timedelta(days=days_ago)
        if day.weekday() in rule["weekdays"]:
            slot = datetime.combine(day, at, tzinfo=zone)
            if slot.astimezone(timezone.utc) <= instant:
                return slot
    return None
