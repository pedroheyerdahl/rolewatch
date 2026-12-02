"""Bounded HTTP reads shared by public source clients."""
import json
from datetime import UTC
from email.utils import parsedate_to_datetime
from time import time
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_RESPONSE_BYTES = 60_000_000


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


# Every outbound request targets an allowlisted host and must not be redirected off it.
OPENER = build_opener(_NoRedirect())


def build_request(url, accept, payload=None):
    headers = {"Accept": accept, "User-Agent": "rolewatch"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    return Request(url, headers=headers, data=json.dumps(payload).encode() if payload is not None else None)


def fetch(url: str, accept: str, *, timeout=25):
    return read_response(build_request(url, accept), timeout)


def fetch_json(url: str, *, timeout=25):
    return json.loads(fetch(url, "application/json", timeout=timeout))


def read_response(request, timeout):
    with OPENER.open(request, timeout=timeout) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("ATS response exceeded the size limit")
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
