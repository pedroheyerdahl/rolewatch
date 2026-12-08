"""Bounded HTTP reads shared by public source clients."""
import json
import os
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import UTC
from email.utils import parsedate_to_datetime
from time import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

MAX_RESPONSE_BYTES = 60_000_000
# Index-wide reads that belong to no workspace (the harvest and public employment-service feeds) identify the crawler.
CRAWLER_USER_AGENT = "rolewatch-index (+https://rolewatch.app)"
# The index crawl sets a per-host request slot. Workspace reads leave it unset.
request_slot = ContextVar("request_slot", default=None)


class ResponseTooLarge(ValueError):
    """An HTTP response exceeded the caller's read limit."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


# Every outbound request targets an allowlisted host and must not be redirected off it.
OPENER = build_opener(_NoRedirect())
# Enterprise career hosts (boards.ENTERPRISE_KINDS) throttle shared cloud egress. A fixed-IP proxy reaches them.
PROXIED_DOMAINS = ("myworkdayjobs.com", "icims.com", "taleo.net", "successfactors.com", "successfactors.eu",
                   "oraclecloud.com")
_PROXY_URL = os.getenv("ROLEWATCH_EGRESS_PROXY_URL", "").strip()
PROXY_OPENER = build_opener(_NoRedirect(), ProxyHandler({"https": _PROXY_URL})) if _PROXY_URL else None


def opener(url):
    host = urlsplit(url).hostname or ""
    if PROXY_OPENER and any(host == domain or host.endswith("." + domain) for domain in PROXIED_DOMAINS):
        return PROXY_OPENER
    return OPENER


def build_request(url, accept, payload=None, *, user_agent="rolewatch"):
    headers = {"Accept": accept, "User-Agent": user_agent}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    return Request(url, headers=headers, data=json.dumps(payload).encode() if payload is not None else None)


def fetch(url: str, accept: str, *, timeout=25, max_bytes=MAX_RESPONSE_BYTES, user_agent="rolewatch"):
    return read_response(build_request(url, accept, user_agent=user_agent), timeout, max_bytes=max_bytes)


def fetch_json(url: str, *, timeout=25, max_bytes=MAX_RESPONSE_BYTES, user_agent="rolewatch"):
    return json.loads(fetch(url, "application/json", timeout=timeout, max_bytes=max_bytes, user_agent=user_agent))


@contextmanager
def open_response(request, timeout):
    """Open a request through the caller's request slot, for a reader that streams the body."""
    slot = request_slot.get()
    with slot(request.full_url) if slot else nullcontext(), opener(request.full_url).open(request, timeout=timeout) as response:
        yield response


def read_response(request, timeout, *, max_bytes=MAX_RESPONSE_BYTES):
    with open_response(request, timeout) as response:
        body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ResponseTooLarge("ATS response exceeded the size limit")
    return body


def retry_after_seconds(value, *, default=None):
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        retry_at = parsedate_to_datetime(value)
    except (ValueError, OverflowError):
        return default
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=UTC)
    return max(0, retry_at.timestamp() - time())
