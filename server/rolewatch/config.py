"""Rolewatch runtime settings."""

import os


def _daily_screening_limit():
    value = os.getenv("ROLEWATCH_DAILY_SCREENING_CALLS", "").strip() or "100"
    limit = int(value) if value.isdecimal() else 0
    if limit < 1:
        raise ValueError("ROLEWATCH_DAILY_SCREENING_CALLS must be a positive integer.")
    return limit


RESUME_REVIEW_MODEL = "openai:gpt-6-luna"
SEARCH_MODEL = "openai:gpt-6.1-terra"
DAILY_SCREENING_CALLS = _daily_screening_limit()

DISCOVERY_MAX_SEARCHES = 8
DISCOVERY_SEARCHES_PER_STEP = 2
DISCOVERY_MAX_INSPECTIONS = 32
DISCOVERY_MAX_JOBGETHER_LOOKUPS = 8
DISCOVERY_MAX_STEPS = 10
DISCOVERY_MAX_SECONDS = 240


def model_configured():
    return bool(os.getenv("OPENAI_API_KEY", "").strip())
