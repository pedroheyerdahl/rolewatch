"""Checked-in Rolewatch runtime settings."""

import os

RESUME_REVIEW_MODEL = "openai:gpt-6-luna"
SEARCH_MODEL = "openai:gpt-6.1-terra"
DAILY_SCREENING_CALLS = 100

# Exact hostnames and normalized employer names, including verified aliases.
TRUSTED_EMPLOYER_DOMAINS = {
    "scale.com": {"scale", "scaleai"},
    "getdbt.com": {"dbtlabs"},
}

DISCOVERY_MAX_SEARCHES = 8
DISCOVERY_SEARCHES_PER_STEP = 2
DISCOVERY_MAX_INSPECTIONS = 32
DISCOVERY_MAX_JOBGETHER_LOOKUPS = 8
DISCOVERY_MAX_STEPS = 10
DISCOVERY_MAX_SECONDS = 240


def search_ai_enabled():
    return os.getenv("ROLEWATCH_ENABLE_SEARCH_AI") == "1" and bool(os.getenv("OPENAI_API_KEY", "").strip())
