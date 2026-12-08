"""Google Jobs through SerpApi and Adzuna search, observed and ledgered like every paid provider."""
import json
import os
from decimal import Decimal
from time import monotonic
from urllib.parse import urlencode
from urllib.request import Request

from .paid_usage import observe_provider_call, provider_observer, provider_reply, record_usage, reserve_call
from .source_http import read_response

# https://serpapi.com/pricing: the Developer plan's per-search price, the highest of the self-serve plans.
SERPAPI_SEARCH_COST = Decimal("0.015")
# Adzuna's API is free. The ledger needs a positive reservation to count calls against the daily limit.
ADZUNA_SEARCH_COST = Decimal("0.0001")


class JobSearchError(RuntimeError):
    pass


def serpapi_configured():
    return bool(os.getenv("SERPAPI_API_KEY", "").strip())


def adzuna_configured():
    return bool(os.getenv("ADZUNA_APP_ID", "").strip() and os.getenv("ADZUNA_APP_KEY", "").strip())


def _get(provider, step, url, request, maximum_cost, secrets):
    observer = provider_observer.get()

    def invoke():
        call = reserve_call(provider, maximum_cost)
        started = monotonic()
        try:
            body = read_response(Request(f"{url}?{urlencode({**request, **secrets})}",
                                         headers={"Accept": "application/json", "User-Agent": "rolewatch"}),
                                 timeout=30, max_bytes=4_000_000)
            result = json.loads(body)
        except (OSError, ValueError) as error:
            raise JobSearchError(f"{provider} search failed: {type(error).__name__}") from error
        finally:
            if call is not None:
                record_usage(call, estimated_dollars=maximum_cost)
        return result if observer is None else provider_reply(result, started, dollars=maximum_cost)

    if observer is None:
        return invoke()
    # The request digest leaves the keys out, so a cache is shared across key rotations.
    return observe_provider_call(provider, step, {"url": url, "query": request}, maximum_cost, invoke)["parsed"]


def serpapi_search(params, *, step):
    """One Google Jobs results page."""
    key = os.getenv("SERPAPI_API_KEY", "").strip()
    return _get("serpapi", step, "https://serpapi.com/search.json", {"engine": "google_jobs", **params},
                SERPAPI_SEARCH_COST, {"api_key": key})


def adzuna_search(country, params, *, step):
    """The first Adzuna results page for a country code such as gb."""
    secrets = {"app_id": os.getenv("ADZUNA_APP_ID", "").strip(), "app_key": os.getenv("ADZUNA_APP_KEY", "").strip()}
    return _get("adzuna", step, f"https://api.adzuna.com/v1/api/jobs/{country}/search/1", params,
                ADZUNA_SEARCH_COST, secrets)
