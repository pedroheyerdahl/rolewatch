"""Checked-in Rolewatch runtime settings."""

import os

RESUME_REVIEW_MODEL = "openai:gpt-6-luna"
SEARCH_MODEL = "openai:gpt-6.1-terra"
DAILY_SCREENING_CALLS = 2_000
SCREENING_BUDGET_ERROR = "Daily screening limit reached. Screening resumes at 00:00 UTC."

DISCOVERY_MAX_SEARCHES = 8
DISCOVERY_SEARCHES_PER_STEP = 2
DISCOVERY_MAX_INSPECTIONS = 32
DISCOVERY_MAX_JOBGETHER_LOOKUPS = 8
DISCOVERY_MAX_STEPS = 10
DISCOVERY_MAX_SECONDS = 240


def model_configured():
    return bool(os.getenv("OPENAI_API_KEY", "").strip())
