"""Checked-in Rolewatch runtime settings."""

import os
from contextvars import ContextVar
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

LOCAL_SUBJECT = "rolewatch:local"
LOCAL_WORKSPACE_ID = UUID("00000000-0000-0000-0000-000000000001")
# Global index work belongs to no user. Paid calls for it bind this ledger identity.
INDEX_SUBJECT = "rolewatch:index"
INDEX_WORKSPACE_ID = UUID("00000000-0000-0000-0000-000000000002")

OPENAI_MODEL = "openai:gpt-6-luna"
# Salts saved assessment versions and title decisions. It once named the search model, and its value is kept
# so that nothing re-versions. Change it only to invalidate every saved result.
RESULT_SALT = "openai:gpt-6.1-terra"
# Background work is the index's own spending: reads, embeddings, dedup and source discovery. It stops at this share of
# the daily inference ceiling, so the rest stays for the screening users wait on.
BACKGROUND_SHARE = Decimal("0.75")
QUOTA_PROVIDERS = ("serpapi", "adzuna", "jev")

replay_providers: ContextVar[frozenset[str] | None] = ContextVar("replay_providers", default=None)

def pilot_enabled() -> bool:
    mode = os.environ.get("ROLEWATCH_AUTH_MODE", "")
    if mode not in ("", "workos"):
        raise RuntimeError("ROLEWATCH_AUTH_MODE must be empty or workos")
    if not mode and os.getenv("RAILWAY_ENVIRONMENT_ID"):
        raise RuntimeError("Set ROLEWATCH_AUTH_MODE=workos on Railway")
    return mode == "workos"


def invite_only_enabled() -> bool:
    value = os.getenv("ROLEWATCH_INVITE_ONLY", "")
    if value not in ("", "false", "true"):
        raise RuntimeError("ROLEWATCH_INVITE_ONLY must be true or false")
    return value == "true"


def model_configured():
    if (providers := replay_providers.get()) is not None:
        return "openai" in providers
    return bool(os.getenv("OPENAI_API_KEY", "").strip())


def _dollars(name, default):
    try:
        dollars = Decimal(os.getenv(name, "").strip() or default)
    except InvalidOperation:
        dollars = Decimal(-1)
    if not dollars.is_finite() or dollars < 0:
        raise RuntimeError(f"Set {name} to a nonnegative dollar amount")
    return dollars


def inference_daily_usd() -> Decimal:
    """What every paid provider call together may spend in a UTC day, users and index alike, before the backlog
    allowance. 0 stops all paid calls."""
    return _dollars("INFERENCE_DAILY_USD", "20")


def backlog_allowance() -> tuple[Decimal, date] | None:
    """Extra background dollars per UTC day for a one-off catch-up, through the last day they apply, or None."""
    dollars, until = os.getenv("INFERENCE_BACKLOG_USD", "").strip(), os.getenv("INFERENCE_BACKLOG_UNTIL", "").strip()
    if not (dollars or until):
        return None
    try:
        last_day = date.fromisoformat(until)
    except ValueError:
        raise RuntimeError("Set INFERENCE_BACKLOG_UNTIL to the allowance's last UTC day, like 2026-12-14") from None
    return _dollars("INFERENCE_BACKLOG_USD", "0"), last_day


def daily_ceilings(day: date) -> tuple[Decimal, Decimal]:
    """The day's (total, background) inference ceilings. A backlog allowance raises both, so it never eats the share
    that screening keeps."""
    total = inference_daily_usd()
    extra = (allowance[0] if (allowance := backlog_allowance()) and day <= allowance[1] else Decimal(0))
    return total + extra, total * BACKGROUND_SHARE + extra


def guest_preview_daily_usd() -> Decimal:
    """The daily dollar budget every signed-out preview shares."""
    return _dollars("GUEST_PREVIEW_DAILY_USD", "5")


def extractor_writer_daily_usd() -> Decimal:
    return _dollars("EXTRACTOR_WRITER_DAILY_USD", "0")


def workday_feed_enabled() -> bool:
    """Whether the worker imports the daily Workday dataset (idx-4g). Off until the owner turns it on."""
    value = os.getenv("ROLEWATCH_WORKDAY_FEED", "off")
    if value not in ("on", "off"):
        raise RuntimeError("ROLEWATCH_WORKDAY_FEED must be on or off")
    return value == "on"


def memory_report_enabled() -> bool:
    """Whether the worker traces its allocations and logs what holds its memory. Tracing slows it, so it is off
    unless the owner is diagnosing memory growth."""
    value = os.getenv("ROLEWATCH_MEMORY_REPORT", "off")
    if value not in ("on", "off"):
        raise RuntimeError("ROLEWATCH_MEMORY_REPORT must be on or off")
    return value == "on"


def exa_configured():
    if (providers := replay_providers.get()) is not None:
        return "exa" in providers
    return bool(exa_api_key())


def exa_api_key():
    return os.getenv("EXA_API_KEY", "").strip()


def source_discovery_daily_usd() -> Decimal | None:
    """The daily dollar budget of source discovery. Unset or 0 turns discovery off."""
    return _dollars("SOURCE_DISCOVERY_DAILY_USD", "0") or None


def positive_limit(name):
    value = os.getenv(name, "")
    if not value:
        return None
    try:
        limit = int(value)
    except ValueError:
        limit = 0
    if limit <= 0:
        raise RuntimeError(f"{name} must be a positive integer")
    return limit


def open_signup_cap():
    return positive_limit("ROLEWATCH_OPEN_SIGNUP_MAX_WORKSPACES")


def admin_subject() -> str | None:
    return os.getenv("ROLEWATCH_ADMIN_SUBJECT") or None


def provider_call_limit(provider):
    """A provider's free plan caps calls, not dollars, so these few count calls. Paid providers count dollars only."""
    return positive_limit(f"ROLEWATCH_{provider.upper()}_DAILY_CALL_LIMIT") if provider in QUOTA_PROVIDERS else None


def validate_pilot_limits():
    inference_daily_usd()
    backlog_allowance()
    open_signup_cap()
