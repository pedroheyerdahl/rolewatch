"""User schedule validation and calculation of due search slots."""
from datetime import date as calendar_date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from croniter import CroniterError, croniter
from pydantic import BaseModel, Field, field_validator, model_validator

SEARCH_ZONE = ZoneInfo("America/Sao_Paulo")
Weekday = Literal[0, 1, 2, 3, 4, 5, 6]


class SearchSchedule(BaseModel):
    mode: Literal["daily", "weekly", "interval", "once", "cron"] = "daily"
    times: list[str] = Field(default_factory=list, max_length=24)
    weekdays: list[Weekday] = Field(default_factory=list, max_length=7)
    hours: int | None = Field(default=None, ge=1, le=24)
    date: calendar_date | None = None
    expression: str = Field(default="", max_length=160)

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
        if self.mode in ("interval", "once") and (self.date is None or len(self.times) != 1):
            raise ValueError("Choose the first search date and time.")
        if self.mode == "interval" and self.hours is None:
            raise ValueError("Choose how many hours between searches.")
        return self

    def stored(self, now, *, previous=None):
        if self.mode == "daily":
            return {"times": self.times}
        settings = {"mode": self.mode}
        if self.mode in ("interval", "once"):
            settings.update(date=self.date.isoformat(), times=self.times)
            if self.mode == "interval":
                settings["hours"] = self.hours
        elif self.mode == "weekly":
            settings.update(weekdays=sorted(set(self.weekdays)), times=self.times)
        else:
            settings["expression"] = " ".join(self.expression.split())
        if previous and public_schedule(previous) == settings:
            return previous
        anchor = now
        if self.mode in ("interval", "once"):
            anchor = datetime.combine(self.date, time.fromisoformat(self.times[0]), tzinfo=SEARCH_ZONE)
            if anchor <= now:
                raise ValueError("Choose a future date and time in São Paulo.")
            if self.mode == "once":
                return settings
        if self.mode == "cron":
            expression = settings["expression"]
            try:
                if len(expression.split()) != 5:
                    raise CroniterError("Expected five fields")
                croniter(expression, now.astimezone(SEARCH_ZONE)).get_next(datetime)
            except CroniterError as exc:
                raise ValueError("Enter a valid five-field cron expression with a future run.") from exc
        return {**settings, "anchor": anchor.astimezone(timezone.utc).isoformat()}


def public_schedule(rule, *, now=None):
    settings = {key: value for key, value in rule.items() if key != "anchor"}
    if rule["mode"] == "interval" and "date" not in rule:
        # Earlier intervals first ran one period after saving.
        start = datetime.fromisoformat(rule["anchor"]) + timedelta(hours=rule["hours"])
        local = start.astimezone(SEARCH_ZONE)
        settings.update(date=local.date().isoformat(), times=[local.strftime("%H:%M")])
    if rule["mode"] == "cron" and now is not None:
        settings["next_run"] = croniter(rule["expression"], now.astimezone(SEARCH_ZONE)).get_next(datetime).isoformat()
    return settings


def due_slot(now, daily_times, rule):
    if not rule:
        return max((datetime.combine(now.date(), at, tzinfo=now.tzinfo)
                    for at in daily_times if at <= now.time()), default=None)
    if rule["mode"] == "interval":
        anchor = datetime.fromisoformat(rule["anchor"])
        period = timedelta(hours=rule["hours"])
        elapsed = now.astimezone(timezone.utc) - anchor
        first = timedelta(0) if "date" in rule else period
        return anchor + elapsed // period * period if elapsed >= first else None
    if rule["mode"] == "cron":
        next_minute = now.astimezone(SEARCH_ZONE).replace(second=0, microsecond=0) + timedelta(minutes=1)
        return croniter(rule["expression"], next_minute).get_prev(datetime)
    at = time.fromisoformat(rule["times"][0])
    if rule["mode"] == "once":
        slot = datetime.combine(calendar_date.fromisoformat(rule["date"]), at, tzinfo=SEARCH_ZONE)
        return slot if slot <= now else None
    local_now = now.astimezone(SEARCH_ZONE)
    for days_ago in range(8):
        day = local_now.date() - timedelta(days=days_ago)
        if day.weekday() in rule["weekdays"]:
            slot = datetime.combine(day, at, tzinfo=SEARCH_ZONE)
            if slot <= local_now:
                return slot
    return None
