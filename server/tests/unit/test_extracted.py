import sys
from contextlib import nullcontext
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from rolewatch import extracted, extractor_browser

HOST = "https://acme.com"
LISTING = HOST + "/careers"
DETAIL = LISTING + "/one"
SECOND = LISTING + "/two"


def spec(**changes):
    return {
        "listing_url": LISTING, "render": False,
        "listing": {"format": "html", "script": None, "rows": "li.job", "url": "a",
                    "title": "a", "next": "a.next"},
        "detail": {"format": "html", "script": None, "title": "h1", "employer": "header",
                   "location": ".where", "description": "article", "duty": "article p", "apply": "a.apply"},
    } | changes


def detail(title):
    return f"""<header>Acme</header><h1>{title}</h1><span class="where">Brazil</span>
               <article><p>Maintain the data platform.</p></article><a class="apply" href="/application">Apply</a>"""


def reader(pages):
    return lambda url, _render: SimpleNamespace(url=url, body=pages[url])


@pytest.mark.parametrize(("change", "message"), [
    ("wrong title", "did not substantiate"),
    ("off-site link", "leaves the employer's site"),
    ("pagination cycle", "Pagination repeated"),
])
def test_an_unverified_read_cannot_be_complete(change, message):
    url = "https://other.com/careers/one" if change == "off-site link" else DETAIL
    listing = f'<li class="job"><a href="{url}">Data Engineer</a></li>'
    if change == "pagination cycle":
        listing += f'<a class="next" href="{LISTING}">Next</a>'
    page = detail("News" if change == "wrong title" else "Data Engineer")
    with pytest.raises(extracted.Drift, match=message):
        extracted.crawl(extracted.ExtractorSpec.model_validate(spec()), "Acme", LISTING,
                        reader({LISTING: listing, DETAIL: page}))


@pytest.mark.parametrize(("target", "error", "message"), [
    ("/private/jobs", extracted.Unavailable, "robots.txt"),
    ("https://another.com/jobs", extracted.Drift, "leaves the employer's site"),
])
def test_public_reads_recheck_the_policy_after_a_redirect(monkeypatch, target, error, message):
    site = extracted.PublicSite(HOST + "/")
    requests = []
    responses = {
        HOST + "/robots.txt": (200, {}, b"User-agent: rolewatch\nDisallow: /private"),
        LISTING: (302, {"location": target}, b""),
    }

    def fetch(url):
        requests.append(url)
        return responses[url]

    monkeypatch.setattr(site, "_fetch", fetch)
    with pytest.raises(error, match=message):
        site.read(LISTING)
    assert requests == [HOST + "/robots.txt", LISTING]


@pytest.mark.parametrize("static", ["refused", "ungrounded"])
def test_static_listing_can_lead_to_a_javascript_detail(monkeypatch, static):
    expired = LISTING + "/expired"

    def read(url, render):
        if url == expired:
            raise HTTPError(url, 410, "Gone", None, None)
        if url == LISTING:
            return extracted.PageSample(url=url, body='<li class="job"><a href="/careers/one">Data Engineer</a></li>')
        assert url == DETAIL
        body = detail("Data Engineer") if render else '<main id="app"></main>'
        return extracted.PageSample(url=url, body=body)

    calls = []

    def write(_employer, _listing, _detail, *, rendered):
        calls.append(rendered)
        if not rendered and static == "refused":
            raise extracted.Drift("Static detail has no usable selectors.")
        return extracted.ExtractorSpec.model_validate(spec(render=rendered))

    monkeypatch.setattr(extracted, "write_spec", write)
    source = {"fixture": [], "spec": None, "sample_urls": [expired, DETAIL], "name": "Acme"}
    selected, postings, _ = extracted.generate(SimpleNamespace(root=HOST, read=read), source)
    assert calls == [False, True]
    assert selected.render and [posting["url"] for posting in postings] == [DETAIL]


@pytest.mark.parametrize("uid,expected_launches", [(0, []), (101, [True])])
def test_browser_launch_requests_the_sandbox_and_fails_closed(monkeypatch, uid, expected_launches):
    class BrowserLaunchError(Exception):
        pass

    calls = []

    def launch(**kwargs):
        calls.append(kwargs.get("chromium_sandbox", False))
        raise BrowserLaunchError("Sandbox unavailable")

    driver = SimpleNamespace(chromium=SimpleNamespace(launch=launch))
    monkeypatch.setitem(sys.modules, "playwright.sync_api",
                        SimpleNamespace(Error=BrowserLaunchError, sync_playwright=lambda: nullcontext(driver)))
    monkeypatch.setattr(extractor_browser.os, "geteuid", lambda: uid)
    with pytest.raises(extracted.Unavailable, match="sandbox"):
        with extractor_browser.browser_reader(SimpleNamespace(root=HOST)):
            pytest.fail("Rendering started without a sandbox")
    assert calls == expected_launches


def test_site_name_metadata_can_ground_the_employer(monkeypatch):
    listing = '<li class="job"><a href="/careers/one">Data Engineer</a></li>'
    brand = '<meta property="og:site_name" content="Acme">'
    page = detail("Data Engineer").replace("<header>Acme</header>", brand)
    policy = spec()
    policy["detail"]["employer"] = 'meta[property="og:site_name"]'

    def write(_employer, _listing, sample, *, rendered):
        assert not rendered and 'property="og:site_name"' in sample.body and 'content="Acme"' in sample.body
        return extracted.ExtractorSpec.model_validate(policy)

    monkeypatch.setattr(extracted, "write_spec", write)
    site = SimpleNamespace(root=HOST, read=reader({LISTING: listing, DETAIL: page}))
    source = {"name": "Acme", "fixture": [], "spec": None, "sample_urls": [DETAIL]}
    _, postings, _ = extracted.generate(site, source)
    assert [posting["company"] for posting in postings] == ["Acme"]
