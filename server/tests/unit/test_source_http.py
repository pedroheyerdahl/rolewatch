import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Semaphore
from time import sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from rolewatch import source_http


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "169.254.169.254", "10.0.0.1", "[::1]", "[::ffff:127.0.0.1]"])
def test_board_requests_stay_on_public_hosts(host):
    from rolewatch.source_http import OPENER, _NoRedirect, fetch

    handler = next(item for item in OPENER.handlers if isinstance(item, _NoRedirect))
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/") is None
    with pytest.raises(OSError, match="non-public"):
        fetch(f"https://{host}/", "text/html", timeout=3)


@pytest.fixture
def host_waits(monkeypatch):
    """Make the host slots advance a fake clock instead of waiting, and record each wait."""
    clock, waits = [0.0], []

    class Clock:
        def __init__(self, _lock):
            pass

        def wait(self, seconds):
            waits.append(seconds)
            clock[0] += seconds

        def notify(self, _count):
            pass

    monkeypatch.setattr(source_http, "monotonic", lambda: clock[0])
    monkeypatch.setattr(source_http, "Condition", Clock)
    return waits


def test_host_slots_back_off_and_narrow_a_host_that_rate_limits_it(host_waits):
    from urllib.error import HTTPError

    url = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
    host_slot = source_http.HostSlots({"boards-api.greenhouse.io": 8})
    with pytest.raises(HTTPError), host_slot(url):
        raise HTTPError(url, 429, "Too many requests", {"Retry-After": "90"}, None)
    # Another board on the same host waits out the backoff, and the host now takes half as many requests at once.
    with host_slot("https://boards-api.greenhouse.io/v1/boards/globex/jobs"):
        assert host_waits == [90] and host_slot._hosts["boards-api.greenhouse.io"]["limit"] == 4
    for _ in range(7):
        with host_slot(url):
            pass
    assert host_slot._hosts["boards-api.greenhouse.io"]["limit"] == 5  # Eight successes widen it by one.
    # A long Retry-After is capped, and a later shorter one does not shorten the backoff.
    with pytest.raises(HTTPError), host_slot(url):
        raise HTTPError(url, 503, "Unavailable", {"Retry-After": "86400"}, None)
    with pytest.raises(HTTPError), host_slot(url):
        raise HTTPError(url, 429, "Too many requests", {"Retry-After": "0"}, None)
    assert host_waits == [90, source_http.HOST_BACKOFF_MAX_SECONDS]


def test_a_finished_request_wakes_only_waiters_of_its_own_host(monkeypatch):
    woken, arrived, release = [], Semaphore(0), {"a.example": Event(), "b.example": Event()}

    class Waits(source_http.Condition):
        def wait(self, timeout=None):
            arrived.release()
            super().wait(timeout)
            woken.append(1)

    monkeypatch.setattr(source_http, "Condition", Waits)
    slots = source_http.HostSlots(dict.fromkeys(release, 1))

    def read(host):
        with slots(f"https://{host}/"):
            arrived.release()
            release[host].wait()

    with ThreadPoolExecutor(8) as pool:
        reads = {host: [pool.submit(read, host) for _ in range(4)] for host in release}
        for _ in range(8):  # One request of each host runs, and three wait.
            arrived.acquire(timeout=5)
        release["a.example"].set()
        for finished in reads["a.example"]:
            finished.result(timeout=5)
        sleep(0.05)  # Time for a wrongly woken waiter of the other host to run.
        woken_by_a = len(woken)
        release["b.example"].set()
    assert woken_by_a == 3 and not slots._hosts


def test_a_throttled_request_is_sent_again_after_its_hosts_backoff(host_waits, monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError

    url = "https://apply.workable.com/api/v1/widget/accounts/acme"
    answers = [HTTPError(url, 429, "Too many requests", {"Retry-After": "30"}, None), BytesIO(b"{}")]

    def answer(*_args, **_kwargs):
        if isinstance(answers[0], Exception):
            raise answers.pop(0)
        return answers.pop(0)

    monkeypatch.setattr(source_http, "opener", lambda _url: SimpleNamespace(open=answer))
    slots = source_http.request_slot.set(source_http.HostSlots())
    try:
        assert source_http.fetch_json(url) == {} and host_waits == [source_http.HOST_BACKOFF_SECONDS]
    finally:
        source_http.request_slot.reset(slots)


def test_each_request_is_signed_as_it_leaves_with_the_key_the_directory_publishes(monkeypatch):
    import base64
    from io import BytesIO

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from fastapi.testclient import TestClient

    from rolewatch import api, web_bot_auth

    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")  # Cloudflare reads the directory without a session.
    monkeypatch.setenv("ROLEWATCH_BOT_SIGNING_KEY", base64.b64encode(bytes(range(32))).decode())
    web_bot_auth.signing_key.cache_clear()
    sent = []
    monkeypatch.setattr(source_http, "opener", lambda _url: SimpleNamespace(
        open=lambda request, **_: sent.append(request) or BytesIO(b"{}")))
    try:
        source_http.fetch_json("https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs")
        # Provider APIs and plain HTTP leave without the crawler's identity.
        source_http.read_response(source_http.build_request("https://api.resend.com/emails", "*/*", crawler=False), 5)
        source_http.read_response(source_http.build_request("http://example.com/jobs", "*/*"), 5)
        directory = TestClient(api.app).get("/api/web-bot-auth/directory")
    finally:
        web_bot_auth.signing_key.cache_clear()
    assert [request.has_header("Signature") for request in sent] == [True, False, False]
    headers = dict(sent[0].header_items())
    params = headers["Signature-input"].removeprefix("sig1=")
    assert params.startswith('("@authority" "signature-agent");') and 'tag="web-bot-auth"' in params
    base = (f'"@authority": acme.wd5.myworkdayjobs.com\n"signature-agent": {headers["Signature-agent"]}\n'
            f'"@signature-params": {params}')
    assert directory.headers["content-type"] == web_bot_auth.DIRECTORY_TYPE
    x = directory.json()["keys"][0]["x"]
    Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(x + "=")).verify(
        base64.b64decode(headers["Signature"].removeprefix("sig1=:").removesuffix(":")), base.encode())


@pytest.mark.parametrize("reply", [
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n9\r\n{}",  # A chunked body cut mid-chunk.
    b"HTTP/1.1 2OO OK\r\n\r\n",  # A garbled status line.
])
def test_a_cut_or_garbled_response_fails_as_a_request_error(monkeypatch, reply):
    from http.client import HTTPResponse
    from io import BytesIO

    def answer(*_args, **_kwargs):
        response = HTTPResponse(SimpleNamespace(makefile=lambda _mode: BytesIO(reply)))
        response.begin()
        return response

    monkeypatch.setattr(source_http, "opener", lambda _url: SimpleNamespace(open=answer))
    # Every reader catches OSError, so one broken page cannot fail a whole board read.
    with pytest.raises(source_http.TruncatedResponse):
        source_http.fetch("https://apply.workable.com/api/v1/widget/accounts/acme", "application/json")


def test_the_guard_refuses_a_resolver_answer_that_mixes_public_and_private_addresses(monkeypatch):
    answer = [(0, 0, 0, "", ("93.184.216.34", 443)), (0, 0, 0, "", ("10.0.0.5", 443))]
    monkeypatch.setattr(source_http.socket, "getaddrinfo", lambda *_a, **_k: answer)
    with pytest.raises(source_http.NonPublicAddress, match="10.0.0.5"):
        source_http.public_addresses("jobs.example", 443)


def test_a_connection_goes_to_the_addresses_just_checked_without_resolving_the_name_again(monkeypatch):
    lookups, connected = [], []
    monkeypatch.setattr(source_http.socket, "getaddrinfo",
                        lambda host, port, **_k: lookups.append(host) or [(0, 0, 0, "", ("93.184.216.34", port))])
    monkeypatch.setattr(source_http.socket, "create_connection",
                        lambda address, *_a: connected.append(address) or (_ for _ in ()).throw(ConnectionRefusedError()))
    connection = source_http._PublicHTTPSConnection("jobs.example", 443)
    with pytest.raises(ConnectionRefusedError):
        connection.connect()
    assert lookups == ["jobs.example"] and connected == [("93.184.216.34", 443)]


def test_a_proxied_connection_checks_the_host_the_proxy_is_asked_to_reach(monkeypatch):
    monkeypatch.setattr(source_http.socket, "getaddrinfo", lambda *_a, **_k: [(0, 0, 0, "", ("10.0.0.5", 443))])
    connection = source_http._PublicHTTPSConnection("proxy.example", 8080)
    connection.set_tunnel("tenant.myworkdayjobs.com", 443)
    with pytest.raises(source_http.NonPublicAddress, match="tenant.myworkdayjobs.com"):
        connection.connect()


@pytest.mark.parametrize("host, error", [("careers-x.icims.com", ConnectionRefusedError), ("jobs.example", socket.gaierror)])
def test_a_proxy_looks_up_a_vendor_host_this_server_gets_no_address_for(monkeypatch, host, error):
    monkeypatch.setattr(source_http.socket, "getaddrinfo", Mock(side_effect=socket.gaierror(-2, "Name or service not known")))
    connection = source_http._PublicHTTPSConnection("proxy.example", 8080)
    connection.set_tunnel(host, 443)
    connection._create_connection = Mock(side_effect=ConnectionRefusedError)  # The connection to the proxy itself.
    with pytest.raises(error):
        connection.connect()


def test_fetch_text_replaces_a_stray_byte_instead_of_failing(monkeypatch):
    monkeypatch.setattr(source_http, "fetch", lambda *_: b"caf\xe9 <p>ok</p>")
    assert source_http.fetch_text("https://jobs.example/") == "caf\ufffd <p>ok</p>"


@pytest.mark.parametrize("status, outcome", [
    (200, "rules"), (404, "allows everything"), (410, "allows everything"), (400, "allows everything"),
    (401, source_http.RobotsRefused), (403, source_http.RobotsRefused),
    (429, source_http.RobotsUnavailable), (500, source_http.RobotsUnavailable), (301, source_http.RobotsUnavailable),
])
def test_one_status_policy_reads_every_robots_txt(status, outcome):
    robots = lambda _url: (status, b"User-agent: *\nDisallow: /private\n")
    if isinstance(outcome, str):
        rules = source_http.read_robots("jobs.example", robots)
        assert rules.can_fetch("https://jobs.example/private", source_http.ROBOTS_AGENT) is (outcome != "rules")
    else:
        with pytest.raises(outcome):
            source_http.read_robots("jobs.example", robots)
