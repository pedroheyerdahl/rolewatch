"""Retrieve fresh page text through Exa; missing pages remain unverified."""
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request

from .collector import OPENER


class ContentsError(OSError):
    """The contents provider could not complete the request."""


def get_live_pages(urls: list[str]) -> dict[str, tuple[str, str]]:
    """Return current Markdown and titles keyed by requested URL; omissions are unverified."""
    urls = list(dict.fromkeys(urls))
    if not urls:
        return {}
    if len(urls) > 10 or any(not isinstance(url, str) or not url or len(url) > 2048 for url in urls):
        raise ValueError("Exa contents accepts at most 10 valid URLs per request.")
    key = os.getenv("EXA_API_KEY", "").strip()
    if not key:
        raise ContentsError("Set EXA_API_KEY in .env and recreate the worker.")
    payload = {"urls": urls, "text": {"maxCharacters": 50000}, "maxAgeHours": 0,
               "livecrawlTimeout": 15000, "extras": {"richLinks": 100}}
    request = Request("https://api.exa.ai/contents", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json", "x-api-key": key}, method="POST")
    try:
        with OPENER.open(request, timeout=25) as response:
            body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise ContentsError("Exa contents response exceeded the size limit.")
        result = json.loads(body)
    except HTTPError as error:
        raise ContentsError(f"Exa contents returned HTTP {error.code}.") from None
    except (URLError, OSError, ValueError):
        raise ContentsError("Exa did not return a readable contents response.") from None
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        raise ContentsError("Exa did not return a contents result list.")
    statuses = result.get("statuses")
    if not isinstance(statuses, list):
        raise ContentsError("Exa did not return per-page statuses.")
    successes = {item.get("id") for item in statuses if isinstance(item, dict) and isinstance(item.get("id"), str)
                 and item.get("status") == "success"}
    pages = {}
    for item in result["results"]:
        if not isinstance(item, dict):
            continue
        original = item.get("id") if item.get("id") in urls else item.get("url")
        text, title = item.get("text"), item.get("title")
        if original in urls and original in successes and isinstance(text, str) and text.strip():
            extras = item.get("extras")
            links = extras.get("richLinks") if isinstance(extras, dict) else None
            if isinstance(links, list):
                for link in links[:100]:
                    if not isinstance(link, dict):
                        continue
                    anchor, href = link.get("anchor"), link.get("url")
                    if (isinstance(anchor, str) and isinstance(href, str) and anchor.strip()
                            and re.fullmatch(r"(?:apply(?: now| here| for (?:this|the) (?:role|job|position))?|submit (?:an? |your )?application)", anchor.strip(), re.I)
                            and not any(c in anchor for c in "[]\n\r")
                            and href.startswith(("https://", "http://"))
                            and not any(c in href for c in "()[]<>\\ \t\n\r")):
                        text += f"\n[{anchor}]({href})"
            pages[original] = (text, title if isinstance(title, str) else "")
    return pages
