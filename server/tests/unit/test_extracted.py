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


def detail(title, *, duty="Maintain the data platform.", apply='<a class="apply" href="/application">Apply</a>'):
    return f"""<header>Acme</header><h1>{title}</h1><span class="where">Brazil</span>
               <article><p>{duty}</p></article>{apply}"""


def reader(pages):
    return lambda url, _render: SimpleNamespace(url=url, body=pages[url])


def test_reads_linked_pages_and_pagination():
    posts = extracted.crawl(extracted.ExtractorSpec.model_validate(spec()), "Acme", LISTING, reader({
        LISTING: '<li class="job"><a href="/careers/one">Data Engineer</a></li>'
                 '<a class="next" href="?page=2">Next</a>',
        LISTING + "?page=2": '<li class="job"><a href="/careers/two">Analytics Engineer</a></li>',
        DETAIL: detail("Data Engineer"), SECOND: detail("Analytics Engineer"),
    }))
    assert [(post["url"], post["title"], post["location"]) for post in posts] == [
        (DETAIL, "Data Engineer", "Brazil"), (SECOND, "Analytics Engineer", "Brazil")
    ]


@pytest.mark.parametrize("change", ["wrong title", "without application", "off-site link", "pagination cycle"])
def test_an_unverified_read_cannot_be_complete(change):
    url = "https://other.com/careers/one" if change == "off-site link" else DETAIL
    listing = f'<li class="job"><a href="{url}">Data Engineer</a></li>'
    if change == "pagination cycle":
        listing += f'<a class="next" href="{LISTING}">Next</a>'
    page = detail("News" if change == "wrong title" else "Data Engineer",
                  apply="" if change == "without application" else '<a class="apply" href="/apply">Apply</a>')
    with pytest.raises(extracted.Drift):
        extracted.crawl(extracted.ExtractorSpec.model_validate(spec()), "Acme", LISTING,
                        reader({LISTING: listing, DETAIL: page}))


def test_reads_json_pointer_fields_and_next_url():
    policy = spec(listing={"format": "json", "script": None, "rows": "/jobs", "url": "/href",
                           "title": "/name", "next": "/links/next"},
                  detail={"format": "json", "script": None, "title": "/name", "employer": "/brand",
                          "location": "/job/location", "description": "/job/description",
                          "duty": "/job/duty", "apply": "/links/application"})
    posts = extracted.crawl(extracted.ExtractorSpec.model_validate(policy), "Acme", LISTING, reader({
        LISTING: '{"jobs":[{"href":"/careers/one","name":"Data Engineer"}],"links":{"next":null}}',
        DETAIL: '{"name":"Data Engineer","brand":"Acme","job":{"location":"Brazil",'
                '"description":"Maintain pipelines.","duty":"Maintain pipelines."},'
                '"links":{"application":"/apply"}}',
    }))
    assert [post["description"] for post in posts] == ["Maintain pipelines."]


def test_public_reads_check_robots_again_after_a_redirect(monkeypatch):
    site = extracted.PublicSite(HOST + "/")
    requests = []
    responses = {
        HOST + "/robots.txt": (200, {}, b"User-agent: rolewatch\nDisallow: /private"),
        LISTING: (302, {"location": "/private/jobs"}, b""),
    }

    def fetch(url):
        requests.append(url)
        return responses[url]

    monkeypatch.setattr(site, "_fetch", fetch)
    with pytest.raises(extracted.Unavailable, match="robots.txt"):
        site.read(LISTING)
    assert requests == [HOST + "/robots.txt", LISTING]


@pytest.mark.parametrize("static", ["refused", "ungrounded"])
def test_static_listing_can_lead_to_a_javascript_detail(monkeypatch, static):
    expired = LISTING + "/expired"

    def read(url, render):
        if url == expired:
            raise HTTPError(url, 410, "Gone", None, None)
        if url == LISTING:
            return extracted.Page(url, '<li class="job"><a href="/careers/one">Data Engineer</a></li>')
        assert url == DETAIL
        body = detail("Data Engineer") if render else '<main id="app"></main>'
        return extracted.Page(url, body)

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
