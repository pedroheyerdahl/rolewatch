"""Render a public employer page with browser egress routed through the crawler."""
import os
from contextlib import contextmanager
from threading import BoundedSemaphore
from time import monotonic
from urllib.error import HTTPError

from . import extracted, source_http
from .store import check_worker_stopping

RENDER_CONCURRENCY = 2  # Also bounds rendering concurrency on any single host.
RENDER_TIMEOUT_MS = 12_000
RENDER_REQUESTS = 40
RESOURCE_TYPES = {"document", "script", "xhr", "fetch"}
_slots = BoundedSemaphore(RENDER_CONCURRENCY)


@contextmanager
def browser_reader(site):
    if os.geteuid() == 0:
        raise extracted.Unavailable("Chromium requires a non-root user for its sandbox.")
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as error:
        raise extracted.Unavailable("This worker image has no browser.") from error
    with _slots, sync_playwright() as playwright:
        # Every allowed request is fulfilled by PublicSite. Even traffic Chromium does not expose
        # to routes (for example DNS prefetch and WebRTC) must have no direct network access.
        try:
            browser = playwright.chromium.launch(
                chromium_sandbox=True,
                proxy={"server": "http://127.0.0.1:1", "bypass": "<-loopback>"},
                args=["--disable-background-networking", "--dns-prefetch-disable",
                      "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
                env={key: os.environ[key] for key in ("HOME", "PATH", "LANG") if key in os.environ},
            )
        except Error as error:
            raise extracted.Unavailable("Chromium could not start with its sandbox enabled.") from error

        def read(url):
            deadline = monotonic() + RENDER_TIMEOUT_MS / 1000
            requests = 0
            failed = False
            url, status, headers, body = site.fetch_page(url)
            if status != 200:
                raise HTTPError(url, status, "Rendered page unavailable", None, None)
            initial = (status, headers, body)
            context = browser.new_context(service_workers="block", user_agent=source_http.USER_AGENT,
                                          accept_downloads=False, java_script_enabled=True)
            try:
                page = context.new_page()

                def route_request(route):
                    nonlocal requests, failed
                    request = route.request
                    check_worker_stopping()
                    if (request.method != "GET" or request.resource_type not in RESOURCE_TYPES
                            or (request.resource_type == "document" and request.frame != page.main_frame)):
                        route.abort()
                        return
                    try:
                        target = extracted.site_url(site.root, url, request.url)
                    except extracted.Drift:
                        route.abort()
                        return
                    if requests >= RENDER_REQUESTS or monotonic() >= deadline:
                        failed = True
                        route.abort()
                        return
                    requests += 1
                    try:
                        if requests == 1 and target == url:
                            status, headers, body = initial
                        else:
                            _, status, headers, body = site.fetch_page(target)
                        if not 200 <= status < 300:
                            failed = True
                        allowed = {key: value for key, value in headers.items() if key in (
                            "content-type", "content-security-policy", "access-control-allow-origin")}
                        route.fulfill(status=status, headers=allowed, body=body)
                    except (ValueError, OSError):
                        failed = True
                        route.abort()

                context.route("**/*", route_request)
                context.route_web_socket("**/*", lambda socket: socket.close())
                try:
                    response = page.goto(url, wait_until="networkidle", timeout=RENDER_TIMEOUT_MS)
                    if (response is None or response.status != 200 or failed
                            or extracted.public_url(page.url) != url):
                        raise extracted.Unavailable("Rendered page did not return a complete response.")
                    body = page.content()
                except Error as error:
                    raise extracted.Unavailable("Rendered page did not finish loading.") from error
                if len(body.encode()) > extracted.MAX_PAGE_BYTES:
                    raise extracted.Unavailable("Rendered page exceeded the extractor's read limit.")
                return extracted.PageSample(url=url, body=body)
            finally:
                context.close()

        try:
            yield read
        finally:
            browser.close()
