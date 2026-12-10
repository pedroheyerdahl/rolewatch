"""Bounded HTTP reads shared by public source clients."""
import ipaddress
import json
import os
import socket
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import UTC
from email.utils import parsedate_to_datetime
from time import time
from urllib.parse import urlsplit
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.error import HTTPError
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
from zlib import crc32

MAX_RESPONSE_BYTES = 60_000_000
# Names the crawler and a contact page. Sites match the "rolewatch" token in robots.txt.
ROBOTS_AGENT = "rolewatch"
USER_AGENT = f"{ROBOTS_AGENT} (+https://rolewatch.app)"
# The index crawl sets a per-host request slot. Workspace reads leave it unset.
request_slot = ContextVar("request_slot", default=None)
# The index crawl sets when its reads stop: as its rolling run hands over, or as the worker drains for a deploy. Its
# request slots and Workday's lanes check it before each request.
stop_reads = ContextVar("stop_reads", default=None)


class ReadStopped(OSError):
    """The crawl stopped its reads, so a read keeps what it fetched as a partial read and its source fails nothing."""


def check_stopped(url):
    if (stopped := stop_reads.get()) and stopped():
        raise ReadStopped(f"Reads stopped before {url}")


class ResponseTooLarge(ValueError):
    """An HTTP response exceeded the caller's read limit."""


class TruncatedResponse(ConnectionError):
    """A response was cut short or broke the HTTP protocol. Readers catch it with every other failed request."""


def transient(error):
    """Whether a later request can get past a failure: a network or server error, a throttle, or a cut response,
    unlike an invalid page or a 4xx answer."""
    if isinstance(error, HTTPError):
        return error.code >= 500 or error.code == 429
    return isinstance(error, OSError)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class NonPublicAddress(OSError):
    """A request host resolved to a private, loopback or otherwise non-public address."""


def public_addresses(host, port):
    """The host's resolved addresses, refusing the request when any of them is not public."""
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for *_, address in found:
        ip = ipaddress.ip_address(address[0].split("%", 1)[0])
        if not (getattr(ip, "ipv4_mapped", None) or ip).is_global:
            raise NonPublicAddress(f"{host} resolves to the non-public address {ip}")
    return found


class _PublicOnly:
    """Checks the address at connect time, so a public hostname cannot point the crawler inside the network."""

    def connect(self):
        if self._tunnel_host:  # Behind a proxy the proxy connects, so check the host it is asked to reach.
            public_addresses(self._tunnel_host, self._tunnel_port)
            return super().connect()
        addresses = public_addresses(self.host, self.port)
        # Connect to the addresses just checked rather than resolving the name again.
        self._create_connection = lambda _target, *args: _connect_first(addresses, *args)
        return super().connect()


def _connect_first(addresses, *args):
    """A connection to the first address that answers, in resolver order, as socket.create_connection makes."""
    for index, (*_, address) in enumerate(addresses):
        try:
            return socket.create_connection(address[:2], *args)
        except OSError:
            if index == len(addresses) - 1:
                raise


class _PublicHTTPConnection(_PublicOnly, HTTPConnection):
    pass


class _PublicHTTPSConnection(_PublicOnly, HTTPSConnection):
    pass


class _PublicHTTP(HTTPHandler):
    def http_open(self, request):
        return self.do_open(_PublicHTTPConnection, request)


class _PublicHTTPS(HTTPSHandler):
    def https_open(self, request):
        return self.do_open(_PublicHTTPSConnection, request, context=self._context)


def _opener(*handlers):
    # Every outbound request leaves through these handlers: no redirects followed, public addresses only.
    return build_opener(_NoRedirect(), _PublicHTTP(), _PublicHTTPS(), *handlers)


OPENER = _opener()
# Enterprise career hosts (boards.ENTERPRISE_KINDS) throttle shared cloud egress, and Workday throttles any one IP
# that reads many tenants. Fixed-IP proxies reach them, and each host keeps one proxy.
PROXIED_DOMAINS = ("myworkdayjobs.com", "icims.com", "taleo.net", "successfactors.com", "successfactors.eu",
                   "oraclecloud.com")


def proxy_url(line):
    """A proxy URL from either a URL or the ip:port:username:password line Webshare's list download gives."""
    if "@" in line:
        return line
    host, port, user, password = line.split(":", 3)
    return f"http://{user}:{password}@{host}:{port}"


PROXY_OPENERS = tuple(_opener(ProxyHandler({"https": proxy_url(line)}))
                      for line in os.getenv("ROLEWATCH_EGRESS_PROXY_URL", "").split())  # A password may hold a comma.


def egress_lane(url):
    """The index of the proxy a host's requests leave through, or None when they leave directly."""
    host = urlsplit(url).hostname or ""
    if PROXY_OPENERS and any(host == domain or host.endswith("." + domain) for domain in PROXIED_DOMAINS):
        return crc32(host.encode()) % len(PROXY_OPENERS)
    return None


def opener(url):
    lane = egress_lane(url)
    return OPENER if lane is None else PROXY_OPENERS[lane]


def build_request(url, accept, payload=None):
    headers = {"Accept": accept, "User-Agent": USER_AGENT}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    return Request(url, headers=headers, data=json.dumps(payload).encode() if payload is not None else None)


def fetch(url: str, accept: str, *, timeout=25, max_bytes=MAX_RESPONSE_BYTES):
    return read_response(build_request(url, accept), timeout, max_bytes=max_bytes)


def fetch_json(url: str, *, timeout=25, max_bytes=MAX_RESPONSE_BYTES):
    return json.loads(fetch(url, "application/json", timeout=timeout, max_bytes=max_bytes))


@contextmanager
def open_response(request, timeout):
    """Open a request through the caller's request slot, for a reader that streams the body.

    The slot backs off a host that answers 429 or 503, so a throttled request is sent once more after the backoff
    rather than failing its whole source read. A protocol error while opening or reading raises TruncatedResponse."""
    slot = request_slot.get()
    for retry in ((True, False) if slot else (False,)):
        opened = False
        try:
            with (slot(request.full_url) if slot else nullcontext(),
                  opener(request.full_url).open(request, timeout=timeout) as response):
                opened = True
                yield response
            return
        except HTTPError as error:
            if opened or not retry or error.code not in (429, 503):
                raise
            error.close()
        except HTTPException as error:  # urllib leaves a cut chunked body or a garbled status line unwrapped.
            raise TruncatedResponse(f"{request.full_url}: {type(error).__name__}") from error


def read_response(request, timeout, *, max_bytes=MAX_RESPONSE_BYTES):
    with open_response(request, timeout) as response:
        return read_body(response, max_bytes)


def read_body(response, max_bytes):
    body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ResponseTooLarge("ATS response exceeded the size limit")
    check_complete(response)
    return body


def check_complete(response):
    """Raise when a response closed before its declared length, which ends a read without an error."""
    if getattr(response, "length", None):
        raise TruncatedResponse("HTTP response ended before its declared length")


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
