"""Exa search and live page retrieval."""
import json
import math
from contextlib import suppress
from decimal import Decimal
from http.client import HTTPException
from time import monotonic
from urllib.error import HTTPError
from urllib.request import Request

from .config import exa_api_key
from .paid_usage import PaidUsageLimit, observe_provider_call, provider_observer, provider_reply, record_usage, reserve_call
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


def post(endpoint, payload, error_type=ExaError, *, step):
    """Post to a fixed Exa endpoint, with shared limits and failure handling."""
    # https://exa.ai/pricing: search includes text and highlights, while Contents bills per view.
    if endpoint == "search" and payload.get("type", "auto") in ("auto", "fast", "lite", "instant"):
        results = payload.get("numResults", 10)
        base = Decimal("0.004") if payload.get("type") in ("lite", "instant") else Decimal("0.007")
        summaries = results if payload.get("contents", {}).get("summary") else 0
        maximum_cost = base + Decimal("0.001") * (max(0, results - 10) + summaries)
    elif endpoint == "contents":
        pages = len(payload["urls"]) * (1 + payload.get("subpages", 0))
        views = sum(bool(payload.get(kind)) for kind in ("text", "highlights", "summary"))
        maximum_cost = Decimal("0.001") * pages * max(1, views)
    else:
        raise ValueError("No provider reservation pricing for this Exa request")
    observer = provider_observer.get()

    def invoke():
        key = exa_api_key()
        if not key:
            raise error_type("Set EXA_API_KEY in .env and recreate the worker.", stop=True)
        request = Request(f"https://api.exa.ai/{endpoint}", data=json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json", "x-api-key": key}, method="POST")
        try:
            call = reserve_call("exa", maximum_cost)
        except PaidUsageLimit as error:
            raise error_type(str(error), stop=True) from error
        total = None
        started = monotonic()
        try:
            try:
                body = _read_body(request, endpoint, error_type, step=step)
            except ExaError as error:
                if isinstance(error.__cause__, HTTPError):
                    total = 0  # Exa refused the request (credits, key, rate limit), so nothing was billed.
                raise
            try:
                result = _parse_result(body, endpoint, error_type)
            except ExaError as error:
                if observer is None:
                    raise
                return provider_reply(None, started, parsing_error=str(error))
            cost = result.get("costDollars")
            amount = cost.get("total") if isinstance(cost, dict) else None
            if type(amount) in (float, int) and math.isfinite(amount) and amount >= 0:
                total = amount
            return result if observer is None else provider_reply(result, started, dollars=total)
        finally:
            if call is not None:
                record_usage(call, estimated_dollars=total)

    if observer is None:
        return invoke()
    reply = observe_provider_call("exa", step, {"endpoint": endpoint, "payload": payload}, maximum_cost, invoke)
    if reply["parsing_error"] is not None:
        raise error_type(reply["parsing_error"])
    return reply["parsed"]


def _read_body(request, endpoint, error_type, *, step):
    # Contents batches include full page excerpts and link metadata.
    response_limit = 4_000_000 if endpoint == "contents" else 2_000_000
    body = None
    try:
        # Contents callers handle capped responses by retrying smaller batches.
        with stage("exa_request", provider="exa", step=step), suppress(ResponseTooLarge):
            body = read_response(request, timeout=25, max_bytes=response_limit)
    except HTTPError as error:
        event("provider_failed", level="warn", provider="exa", reason="http_error", status=error.code)
        raise error_type(f"Exa returned HTTP {error.code}. Check the key, credits, or rate limit.",
                         stop=error.code in (401, 402, 403, 429)) from error
    except (HTTPException, OSError, ValueError) as error:
        raise error_type(f"Exa did not return a readable {endpoint} response.") from error
    if body is None:
        size_error = ContentsResponseTooLarge if endpoint == "contents" else error_type
        raise size_error("Exa response exceeded the size limit.")
    return body


def _parse_result(body, endpoint, error_type):
    try:
        result = json.loads(body)
    except ValueError:
        raise error_type(f"Exa did not return a readable {endpoint} response.") from None
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        raise error_type("Exa did not return a result list.")
    return result


def get_live_pages(urls: list[str], *, step) -> dict[str, LivePage | PageRedirect | None]:
    """Return fresh pages, cross-host leads, or None for HTTP 404/410."""
    payload = {"urls": urls, "text": {"maxCharacters": 50000}, "maxAgeHours": 0,
               "livecrawlTimeout": 15000, "extras": {"links": 100, "richLinks": 100}}
    result = post("contents", payload, ContentsError, step=step)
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
