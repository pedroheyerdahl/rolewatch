"""Exa search and live page retrieval."""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request

from .source_http import OPENER
from .telemetry import stage, event


class ExaError(RuntimeError):
    def __init__(self, message: str, *, stop=False):
        super().__init__(message)
        self.stop = stop


class ContentsError(ExaError, OSError):
    """The contents provider could not complete the request."""


def post(endpoint, payload, error_type=ExaError):
    """Post to a fixed Exa endpoint, with shared limits and failure handling."""
    if endpoint not in ("search", "contents"):
        raise ValueError("Unsupported Exa endpoint")
    key = os.getenv("EXA_API_KEY", "").strip()
    if not key:
        raise error_type("Set EXA_API_KEY in .env and recreate the worker.", stop=True)
    request = Request(f"https://api.exa.ai/{endpoint}", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json", "x-api-key": key}, method="POST")
    try:
        with stage("exa_request", provider="exa"):
            with OPENER.open(request, timeout=25) as response:
                body = response.read(2_000_001)
    except HTTPError as error:
        event("provider_failed", level="warn", provider="exa", reason="http_error", status=error.code)
        raise error_type(f"Exa returned HTTP {error.code}. Check the key, credits, or rate limit.",
                         stop=error.code in (401, 402, 403, 429)) from error
    except (URLError, OSError, ValueError) as error:
        raise error_type(f"Exa did not return a readable {endpoint} response.") from error
    if len(body) > 2_000_000:
        raise error_type("Exa response exceeded the size limit.")
    try:
        result = json.loads(body)
    except ValueError:
        raise error_type(f"Exa did not return a readable {endpoint} response.") from None
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        raise error_type("Exa did not return a result list.")
    return result


def get_live_pages(urls: list[str]) -> dict[str, tuple[str, str] | None]:
    """Return fresh pages, with None for HTTP 404/410; omissions are unverified."""
    urls = list(dict.fromkeys(url for url in urls if isinstance(url, str) and 0 < len(url) <= 2048))
    if not urls:
        return {}
    if len(urls) > 10:
        raise ValueError("Exa contents accepts at most 10 valid URLs per request.")
    payload = {"urls": urls, "text": {"maxCharacters": 50000}, "maxAgeHours": 0,
               "livecrawlTimeout": 15000, "extras": {"richLinks": 100}}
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
        text, title = item.get("text"), item.get("title")
        if original in urls and original in successes and isinstance(text, str) and text.strip():
            fetched = item.get("url")
            if not isinstance(fetched, str):
                continue
            try:
                requested, returned = urlsplit(original), urlsplit(fetched)
            except ValueError:
                continue
            # Exa can associate content from a redirect with the requested page ID.
            if (returned.scheme != "https" or returned.netloc.casefold().removeprefix("www.")
                    != requested.netloc.casefold().removeprefix("www.")):
                continue
            extras = item.get("extras")
            links = extras.get("richLinks") if isinstance(extras, dict) else None
            if isinstance(links, list):
                for link in links[:100]:
                    if not isinstance(link, dict):
                        continue
                    anchor, href = link.get("anchor"), link.get("url")
                    if (isinstance(anchor, str) and isinstance(href, str) and anchor.strip()
                            and not any(c in anchor for c in "[]\n\r")
                            and href.startswith(("https://", "http://"))
                            and not any(c in href for c in "()[]<>\\ \t\n\r")):
                        text += f"\n[{anchor}]({href})"
            pages[original] = (text, title if isinstance(title, str) else "")
    return pages
