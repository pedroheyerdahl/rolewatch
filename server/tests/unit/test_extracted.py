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
        "detail": {"format": "html", "script": None, "title": "h1",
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


@pytest.mark.parametrize(("status", "error"), [(403, extracted.Unsupported), (500, extracted.Unavailable)])
def test_a_robots_txt_the_site_refuses_or_cannot_answer_stops_the_read(monkeypatch, status, error):
    site = extracted.PublicSite(HOST + "/")
    monkeypatch.setattr(site, "_fetch", lambda _url: (status, {}, b""))
    with pytest.raises(error, match="robots.txt"):
        site.read(LISTING)


def test_incomplete_http_body_cannot_be_used_as_a_listing(monkeypatch):
    wire = BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 80\r\n\r\n<main></main>")
    response = HTTPResponse(SimpleNamespace(makefile=lambda _mode: wire))
    response.begin()
    monkeypatch.setattr(source_http, "open_response", lambda *_: nullcontext(response))
    with pytest.raises(source_http.TruncatedResponse, match="declared length"):
        extracted.PublicSite(HOST)._fetch(LISTING)


@pytest.mark.parametrize(("branding", "grounded"), [
    ('<meta property="og:site_name" content="A.C.M.E.">', True),
    ("<title>Careers at Acme</title>", True),
    ("<footer>Build data products at Acme.</footer>", True),
    ("<footer>Acmeology</footer><script>Acme</script>", False),
])
def test_employer_must_be_named_on_the_detail_page(branding, grounded):
    listing = '<li class="job"><a href="/careers/one">Data Engineer</a></li>'
    page = detail("Data Engineer").replace("<header>Acme</header>", branding)
    result = extracted.crawl(extracted.ExtractorSpec.model_validate(spec()), "Acme", LISTING,
                            reader({LISTING: listing, DETAIL: page}))
    assert [posting["company"] for posting in result] == (["Acme"] if grounded else [])
