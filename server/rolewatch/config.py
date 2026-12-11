"""Checked-in Rolewatch runtime settings."""

import os
from contextvars import ContextVar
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
JEV_MODEL = "typesafe-ai/jev-1.14.0"
DAILY_SCREENING_CALLS = 2_500  # Per workspace, per UTC day.
DAILY_RUN_RECHECK_CALLS = 250  # Per run and UTC day, for jobs already assessed.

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


def index_facts_daily_usd() -> Decimal:
    value = os.getenv("INDEX_FACTS_DAILY_USD", "" if pilot_enabled() else "0")
    try:
        budget = Decimal(value)
    except InvalidOperation:
        budget = Decimal(-1)
    if not budget.is_finite() or budget < 0:
        raise RuntimeError("Set INDEX_FACTS_DAILY_USD to a nonnegative dollar amount")
    return budget


def shared_reads_daily_usd() -> Decimal:
    """The daily dollar budget of the posting reads screening saves for every account."""
    try:
        budget = Decimal(os.getenv("SHARED_READS_DAILY_USD", "5") or "5")
    except InvalidOperation:
        budget = Decimal(-1)
    if not budget.is_finite() or budget < 0:
        raise RuntimeError("Set SHARED_READS_DAILY_USD to a nonnegative dollar amount")
    return budget


def guest_preview_daily_usd() -> Decimal:
    """The daily dollar budget every signed-out preview shares."""
    try:
        budget = Decimal(os.getenv("GUEST_PREVIEW_DAILY_USD", "15") or "15")
    except InvalidOperation:
        budget = Decimal(-1)
    if not budget.is_finite() or budget < 0:
        raise RuntimeError("Set GUEST_PREVIEW_DAILY_USD to a nonnegative dollar amount")
    return budget


def extractor_writer_daily_usd() -> Decimal:
    try:
        budget = Decimal(os.getenv("EXTRACTOR_WRITER_DAILY_USD", "0") or "0")
    except InvalidOperation:
        budget = Decimal(-1)
    if not budget.is_finite() or budget < 0:
        raise RuntimeError("Set EXTRACTOR_WRITER_DAILY_USD to a nonnegative dollar amount")
    return budget


def workday_feed_enabled() -> bool:
    """Whether the worker imports the daily Workday dataset (idx-4g). Off until the owner turns it on."""
    value = os.getenv("ROLEWATCH_WORKDAY_FEED", "off")
    if value not in ("on", "off"):
        raise RuntimeError("ROLEWATCH_WORKDAY_FEED must be on or off")
    return value == "on"


def jev_api_key():
    return os.getenv("AI_GATEWAY_API_KEY", "").strip()


def exa_configured():
    if (providers := replay_providers.get()) is not None:
        return "exa" in providers
    return bool(exa_api_key())


def exa_api_key():
    return os.getenv("EXA_API_KEY", "").strip()


def source_discovery_daily_usd() -> Decimal | None:
    """The daily dollar budget of source discovery. Unset or 0 turns discovery off."""
    value = os.getenv("SOURCE_DISCOVERY_DAILY_USD", "").strip()
    try:
        dollars = Decimal(value or "0")
    except InvalidOperation:
        dollars = Decimal(-1)
    if not dollars.is_finite() or dollars < 0:
        raise RuntimeError("SOURCE_DISCOVERY_DAILY_USD must be a dollar amount")
    return dollars or None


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


def admin_screening_call_limit() -> int | None:
    return positive_limit("ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT")


def provider_call_limit(provider):
    return positive_limit(f"ROLEWATCH_{provider.upper()}_DAILY_CALL_LIMIT")


def paid_providers():
    return ("openai", "exa")


def validate_pilot_limits():
    admin_screening_call_limit()
    limits = [provider_call_limit(provider) for provider in paid_providers()]
    cap = open_signup_cap()
    if (not invite_only_enabled() or cap is not None) and None in limits:
        raise RuntimeError("Open signup and workspace caps require both OpenAI and Exa daily call limits")
