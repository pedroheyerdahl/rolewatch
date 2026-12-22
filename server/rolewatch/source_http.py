"""Bounded HTTP reads shared by public source clients."""
import ipaddress
import json
import os
import socket
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import UTC
from email.utils import parsedate_to_datetime
from threading import Condition, Lock
from time import monotonic, time
from urllib.parse import urlsplit
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.error import HTTPError
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
from zlib import crc32

from protego import Protego

from . import web_bot_auth

MAX_RESPONSE_BYTES = 60_000_000
# Names the crawler and the page that describes it. Sites match the "rolewatch" token in robots.txt.
ROBOTS_AGENT = "rolewatch"
USER_AGENT = f"{ROBOTS_AGENT} (+https://rolewatch.app/crawler)"
# The index crawl and the harvest set a per-host request slot (HostSlots). Workspace reads leave it unset.
request_slot = ContextVar("request_slot", default=None)
# The index crawl and the harvest set when their reads stop: as the worker ends, or as a rolling crawl hands over. Their
# request slots and Workday's lanes check it before each request.
stop_reads = ContextVar("stop_reads", default=None)


class ReadStopped(OSError):
    """The crawl stopped its reads, so a read keeps what it fetched as a partial read and its source fails nothing."""


def check_stopped(url):
    if (stopped := stop_reads.get()) and stopped():
        raise ReadStopped(f"Reads stopped before {url}")


# Requests in flight on a host that lists only a few sources: an employer's own site.
HOST_CONCURRENCY = 2
HOST_BACKOFF_SECONDS = 60
# A longer Retry-After would hold a crawl's whole batch, so it retries the host sooner.
HOST_BACKOFF_MAX_SECONDS = 300


class HostSlots:
    """Cap requests per host, and narrow a host's cap while it answers 429 or 503.

    A throttled host waits out its backoff and then takes half as many requests at once, widening again by one after
    as many successes as its cap. So a platform host read eight at a time settles at what it allows. A host's state
    lives only while it has requests in flight or waiting, a backoff or a narrowed cap, so the table does not grow
    with every site the crawl or harvest has ever read."""

    def __init__(self, caps=None):
        self.caps = caps or {}
        self._hosts = {}
        self._lock = Lock()

    @contextmanager
    def __call__(self, url):
        host = urlsplit(url).hostname
        cap = self.caps.get(host, HOST_CONCURRENCY)
        with self._lock:
            # Another request can extend the backoff or narrow the cap while this one waits. A finished request wakes
            # only the waiters its host now has room for: waking a crawl's thousands of waiting threads cost a whole core.
            while True:
                check_stopped(url)
                state = self._hosts.setdefault(host, {"limit": cap, "in_flight": 0, "ready_at": 0.0, "successes": 0,
                                                      "waiting": 0, "changed": Condition(self._lock)})
                full, wait = state["in_flight"] >= state["limit"], state["ready_at"] - monotonic()
                if not full and wait <= 0:
                    break
                timeout = None if full else wait
                if stop_reads.get():
                    timeout = 1 if timeout is None else min(timeout, 1)  # So a stop ends the wait within a second.
                state["waiting"] += 1
                state["changed"].wait(timeout)
                state["waiting"] -= 1
            state["in_flight"] += 1
        try:
            yield
        except HTTPError as error:
            if error.code in (429, 503):
                delay = retry_after_seconds((error.headers or {}).get("Retry-After", ""), default=0)
                delay = min(max(delay, HOST_BACKOFF_SECONDS), HOST_BACKOFF_MAX_SECONDS)
                with self._lock:
                    state["ready_at"] = max(state["ready_at"], monotonic() + delay)
                    state["limit"], state["successes"] = max(1, state["limit"] // 2), 0
            raise
        else:
            with self._lock:
                state["successes"] += 1
                if state["limit"] < cap and state["successes"] >= cap:
                    state["limit"], state["successes"] = state["limit"] + 1, 0
        finally:
            with self._lock:
                state["in_flight"] -= 1
                state["changed"].notify(state["limit"] - state["in_flight"])
                if (not state["in_flight"] and not state["waiting"] and state["limit"] == cap
                        and state["ready_at"] <= monotonic()):
                    del self._hosts[host]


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
            try:
                public_addresses(self._tunnel_host, self._tunnel_port)
            except socket.gaierror:
                # A vendor can give this server no address, as iCIMS has since 2026-12-20. The proxy looks it up.
                if not proxied(self._tunnel_host):
                    raise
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
# that reads many tenants. Rippling answers 403 to Railway's shared egress and 200 elsewhere (checked 2026-12-14).
# Its ats.rippling.com host also challenges the proxies, so the reader uses only api.rippling.com (checked 2026-12-21).
# Fixed-IP proxies reach them, and each host keeps one proxy.
PROXIED_DOMAINS = ("myworkdayjobs.com", "icims.com", "taleo.net", "successfactors.com", "successfactors.eu",
                   "oraclecloud.com", "rippling.com")


def proxy_url(line):
    """A proxy URL from either a URL or the ip:port:username:password line Webshare's list download gives."""
    if "@" in line:
        return line
    host, port, user, password = line.split(":", 3)
    return f"http://{user}:{password}@{host}:{port}"


PROXY_OPENERS = tuple(_opener(ProxyHandler({"https": proxy_url(line)}))
                      for line in os.getenv("ROLEWATCH_EGRESS_PROXY_URL", "").split())  # A password may hold a comma.


def proxied(host):
    return any(host == domain or host.endswith("." + domain) for domain in PROXIED_DOMAINS)


def egress_lane(url):
    """The index of the proxy a host's requests leave through, or None when they leave directly."""
    host = urlsplit(url).hostname or ""
    if PROXY_OPENERS and proxied(host):
        return crc32(host.encode()) % len(PROXY_OPENERS)
    return None


def opener(url):
    lane = egress_lane(url)
    return OPENER if lane is None else PROXY_OPENERS[lane]


def build_request(url, accept, payload=None, headers=(), *, crawler=True):
    """A request through the shared controls. crawler=False marks a call to a provider's API (email, search), which
    leaves without the crawler's Web Bot Auth identity."""
    headers = {"Accept": accept, "User-Agent": USER_AGENT, **dict(headers)}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, headers=headers, data=json.dumps(payload).encode() if payload is not None else None)
    request.crawler = crawler
    return request


def fetch(url: str, accept: str, *, timeout=25, max_bytes=MAX_RESPONSE_BYTES):
    return read_response(build_request(url, accept), timeout, max_bytes=max_bytes)


def fetch_json(url: str, *, timeout=25, max_bytes=MAX_RESPONSE_BYTES):
    return json.loads(fetch(url, "application/json", timeout=timeout, max_bytes=max_bytes))


def fetch_text(url: str):
    """A page as text. A stray byte that is not UTF-8 becomes a replacement character and fails nothing."""
    return fetch(url, "text/html").decode("utf-8", errors="replace")


def _signed(request):
    """The request with a fresh Web Bot Auth signature, made as it leaves after any wait in its slot."""
    if getattr(request, "crawler", True):
        for name, value in web_bot_auth.request_headers(request.full_url).items():
            request.add_header(name, value)
    return request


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
                  opener(request.full_url).open(_signed(request), timeout=timeout) as response):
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


class RobotsUnavailable(OSError):
    """A site's robots.txt could not be read, so the crawler reads nothing from it for now."""


class RobotsRefused(RobotsUnavailable):
    """The site refuses the crawler access to its robots.txt, which RFC 9309 treats as disallowing everything."""


def read_robots(host, fetch_status):
    """A site's robots.txt rules, with one status policy for every reader.

    fetch_status(url) returns the status and body of the robots.txt, following redirects as that reader allows.
    Per RFC 9309, a missing robots.txt (any other 4xx) allows everything, and a refusal (401, 403) or an unreadable
    answer (429, 5xx or a redirect it did not follow) is raised for the caller to map onto its own failure."""
    status, body = fetch_status(f"https://{host}/robots.txt")
    if status == 200:
        return Protego.parse(body.decode("utf-8", errors="replace"))
    if status in (401, 403):
        raise RobotsRefused(f"{host} refuses robots.txt")
    if status == 429 or not 400 <= status < 500:
        raise RobotsUnavailable(f"{host} answered robots.txt with {status}")
    return Protego.parse("")
