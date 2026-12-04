"""Exa search and live page retrieval."""
import json
import math
from contextlib import suppress
from urllib.error import HTTPError, URLError
from urllib.request import Request

from .config import exa_api_key
from .paid_usage import PaidUsageLimit, record_usage, reserve_call
from .source_http import ResponseTooLarge, read_response
from .telemetry import stage, event
from .boards.common import host_of, public_url
from .web_postings import LivePage, PageRedirect


class ExaError(RuntimeError):
    def __init__(self, message: str, *, stop=False):
        super().__init__(message)
        self.stop = stop


class ContentsError(ExaError, OSError):
    """The contents provider could not complete the request."""


class ContentsResponseTooLarge(ContentsError):
    """A contents response exceeded the maximum size."""


def post(endpoint, payload, error_type=ExaError):
    """Post to a fixed Exa endpoint, with shared limits and failure handling."""
    key = exa_api_key()
    if not key:
        raise error_type("Set EXA_API_KEY in .env and recreate the worker.", stop=True)
    request = Request(f"https://api.exa.ai/{endpoint}", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json", "x-api-key": key}, method="POST")
    try:
        call = reserve_call("exa")
    except PaidUsageLimit as error:
        raise error_type(str(error), stop=True) from error
    # Contents batches include full page excerpts and link metadata.
    response_limit = 4_000_000 if endpoint == "contents" else 2_000_000
    body = None
    try:
        # Contents callers handle capped responses by retrying smaller batches.
        with stage("exa_request", provider="exa"), suppress(ResponseTooLarge):
            body = read_response(request, timeout=25, max_bytes=response_limit)
    except HTTPError as error:
        event("provider_failed", level="warn", provider="exa", reason="http_error", status=error.code)
        raise error_type(f"Exa returned HTTP {error.code}. Check the key, credits, or rate limit.",
                         stop=error.code in (401, 402, 403, 429)) from error
    except (URLError, OSError, ValueError) as error:
        raise error_type(f"Exa did not return a readable {endpoint} response.") from error
    if body is None:
        size_error = ContentsResponseTooLarge if endpoint == "contents" else error_type
        raise size_error("Exa response exceeded the size limit.")
    try:
        result = json.loads(body)
    except ValueError:
        raise error_type(f"Exa did not return a readable {endpoint} response.") from None
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        raise error_type("Exa did not return a result list.")
    cost = result.get("costDollars")
    total = cost.get("total") if isinstance(cost, dict) else None
    if type(total) in (float, int) and math.isfinite(total) and total >= 0:
        if call:
            record_usage(call, estimated_dollars=total)
        else:
            event("exa_cost", provider="exa", kind=endpoint, cost_usd=total)
    return result


def get_live_pages(urls: list[str]) -> dict[str, LivePage | PageRedirect | None]:
    """Return fresh pages, cross-host leads, or None for HTTP 404/410."""
    payload = {"urls": urls, "text": {"maxCharacters": 50000}, "maxAgeHours": 0,
               "livecrawlTimeout": 15000, "extras": {"links": 100, "richLinks": 100}}
    result = post("contents", payload, ContentsError)
    statuses = result.get("statuses")
    if not isinstance(statuses, list):
        raise ContentsError("Exa did not return per-page statuses.")
    successes = {item.get("id") for item in statuses if isinstance(item, dict) and isinstance(item.get("id"), str)
                 and item.get("status") == "success"}
    pages = {item["id"]: None for item in statuses if isinstance(item, dict)
             and item.get("id") in urls and item.get("id") not in successes
             and item.get("status") == "error" and isinstance(item.get("error"), dict)
             and item["error"].get("httpStatusCode") in (404, 410)}
    for item in result["results"]:
        if not isinstance(item, dict):
            continue
        original = item.get("id") if item.get("id") in urls else item.get("url")
        if original not in urls or original not in successes:
            continue
        fetched = public_url(item.get("url"))
        if not fetched:
            continue
        if host_of(fetched) != host_of(original):
            # A different host is a new lead. Its text cannot stand in for the requested page.
            pages[original] = PageRedirect(fetched)
            continue
        text, title = item.get("text"), item.get("title")
        if not isinstance(text, str) or not text.strip():
            continue
        extras = item.get("extras")
        rich_links = extras.get("richLinks") if isinstance(extras, dict) else None
        links = []
        for link in rich_links[:100] if isinstance(rich_links, list) else ():
            if isinstance(link, dict) and (href := public_url(link.get("url"))):
                anchor = link.get("anchor")
                if isinstance(anchor, str) and (label := anchor.strip()):
                    links.append((label[:300], href))
        pages[original] = LivePage(fetched, text[:60_000], title[:300] if isinstance(title, str) else "", tuple(links))
    return pages
