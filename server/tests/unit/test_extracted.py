from contextlib import nullcontext
from http.client import HTTPResponse
from io import BytesIO
from types import SimpleNamespace

import pytest

from rolewatch import extracted, source_http

HOST = "https://acme.com"
LISTING = HOST + "/careers"
DETAIL = LISTING + "/one"
SECOND = LISTING + "/two"


def spec(**changes):
    return {
        "listing_url": LISTING,
        "listing": {"format": "html", "script": None, "rows": "li.job", "url": "a",
                    "title": "a", "next": "a.next"},
        "detail": {"format": "html", "script": None, "title": "h1", "employer": "header",
                   "location": ".where", "description": "article", "apply": "a.apply"},
    } | changes


def detail(title):
    return f"""<header>Acme</header><h1>{title}</h1><span class="where">Brazil</span>
               <article><p>Maintain the data platform.</p></article><a class="apply" href="/application">Apply</a>"""


def reader(pages):
    return lambda url: SimpleNamespace(url=url, body=pages[url])


def test_repeated_next_link_and_a_detail_without_opening_evidence():
    listing = (f'<li class="job"><a href="{DETAIL}">Data Engineer</a></li>'
               f'<li class="job"><a href="{SECOND}">Analytics Engineer</a></li>'
               f'<a class="next" href="{LISTING}">Next</a>')
    page = detail("Data Engineer").replace('<a class="apply" href="/application">Apply</a>',
                                           '<button class="apply">Share</button>')
    postings = extracted.crawl(extracted.ExtractorSpec.model_validate(spec()), "Acme", LISTING,
                              reader({LISTING: listing, DETAIL: page, SECOND: detail("News")}))
    posting, = postings
    assert posting["url"] == DETAIL and posting["application_url"] is None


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


def test_incomplete_http_body_cannot_be_used_as_a_listing(monkeypatch):
    wire = BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 80\r\n\r\n<main></main>")
    response = HTTPResponse(SimpleNamespace(makefile=lambda _mode: wire))
    response.begin()
    monkeypatch.setattr(source_http, "open_response", lambda *_: nullcontext(response))
    with pytest.raises(EOFError, match="declared length"):
        extracted.PublicSite(HOST)._fetch(LISTING)


def test_site_name_metadata_can_ground_the_employer(monkeypatch):
    listing = '<li class="job"><a href="/careers/one">Data Engineer</a></li>'
    brand = '<meta property="og:site_name" content="Acme">'
    page = detail("Data Engineer").replace("<header>Acme</header>", brand)
    policy = spec()
    policy["detail"]["employer"] = 'meta[property="og:site_name"]'

    def write(_employer, _listing, sample):
        assert 'property="og:site_name"' in sample.body and 'content="Acme"' in sample.body
        return extracted.ExtractorSpec.model_validate(policy)

    monkeypatch.setattr(extracted, "write_spec", write)
    site = SimpleNamespace(root=HOST, read=reader({LISTING: listing, DETAIL: page}))
    source = {"name": "Acme", "spec": None, "sample_urls": [DETAIL]}
    _, postings = extracted.generate(site, source, {}, {})
    assert [posting["company"] for posting in postings] == ["Acme"]
