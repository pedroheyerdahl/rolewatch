import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError

import pytest

from rolewatch import collector, source_http
from rolewatch.boards import ADAPTERS, jsonld, posting_key, watchable_board

SITES = json.loads((Path(__file__).parents[1] / "fixtures" / "jsonld_sites.json").read_text())
CAREERS = "https://werkenbij.vanderzee.nl"
AGGREGATOR = "https://dewolffwerkt.nl"
SITEMAP = f"{CAREERS}/vacature-sitemap.xml"


@pytest.fixture
def site(monkeypatch):
    """Serve the saved sites. An integer is the page's HTTP error status, and a pair a redirect to a location."""
    pages, reads = {**SITES["careers"], **SITES["aggregator"]}, []

    def fetch(url, _accept, **_options):
        reads.append(url)
        body = pages[url]
        if isinstance(body, int):
            raise HTTPError(url, body, "Error", {}, None)
        if isinstance(body, (list, tuple)):
            raise HTTPError(url, body[0], "Redirect", {"Location": body[1]}, None)
        return body.encode()

    monkeypatch.setattr(source_http, "fetch", fetch)
    return pages, reads


def page_key(slug):
    return posting_key("jsonld", SITEMAP, f"/vacatures/{slug}/")


def test_a_read_keeps_complete_live_postings_and_skips_pages_robots_or_the_host_rule_out(site):
    _, reads = site
    postings = collector.collect({"kind": "jsonld", "url": SITEMAP, "name": "Van der Zee Logistiek"})

    assert [posting["title"] for posting in postings] == ["Chauffeur CE", "Planner", "Heftruckchauffeur"]
    chauffeur = postings[0]
    assert chauffeur["key"] == page_key("chauffeur-ce")
    assert chauffeur["company"] == "Van der Zee Logistiek"
    assert chauffeur["salary_cap"] == {"currency": "EUR", "annual_maximum": 43200}
    assert chauffeur["source_facts"]["worksites"][0]["value"] == {"country": "NL", "region": "OV", "city": "Zwolle"}
    # The page missing datePosted and hiringOrganization, the expired page, and the gone page are not postings.
    assert {f"{CAREERS}/vacatures/{slug}/" for slug in ("magazijnmedewerker", "teamleider", "vervuld")} <= set(reads)
    assert not any("/intern/" in url or "andere-site" in url for url in reads)


def test_a_crawl_reads_new_pages_up_to_the_limit_and_reuses_known_postings(site, monkeypatch):
    _, reads = site
    board = {"kind": "jsonld", "url": SITEMAP, "name": "Van der Zee Logistiek"}
    planner, = [posting for posting in collector.collect(board) if posting["title"] == "Planner"]
    monkeypatch.setitem(ADAPTERS, "jsonld", replace(ADAPTERS["jsonld"], new_detail_limit=1))
    reads.clear()

    postings = collector.collect(board, known_postings={planner["key"]: planner}, refresh=lambda _key: False)

    assert [posting["title"] for posting in postings] == ["Planner", "Chauffeur CE"]
    assert reads == [f"{CAREERS}/robots.txt", SITEMAP, f"{CAREERS}/vacatures/chauffeur-ce/"]


@pytest.mark.parametrize(("valid_through", "now", "is_expired"), [
    ("2026-12-08", datetime(2026, 12, 8, 23, 59, tzinfo=UTC), False),
    ("2026-12-08", datetime(2026, 12, 9, tzinfo=UTC), True),
    ("20261208", datetime(2026, 12, 8, 23, 59, tzinfo=UTC), False),
    ("2026-12-08T12:00:00+01:00", datetime(2026, 12, 8, 11, 30, tzinfo=UTC), True),
    ("2026-12-08T12:00:00", datetime(2026, 12, 8, 11, 30, tzinfo=UTC), False),
    ("soon", datetime(2026, 12, 8, tzinfo=UTC), False),
    (None, datetime(2026, 12, 8, tzinfo=UTC), False),
])
def test_valid_through_expires_a_posting_once_it_has_passed(valid_through, now, is_expired):
    assert jsonld.expired({"validThrough": valid_through}, now) is is_expired


def test_validation_registers_job_sitemaps_from_a_sitemap_index(site):
    assert jsonld.discover("werkenbij.vanderzee.nl") == [
        {"kind": "jsonld", "url": SITEMAP, "name": "Van der Zee Logistiek", "aggregator": False}]


def test_validation_reads_the_www_host_when_the_bare_domain_lists_its_sitemaps_there(site):
    pages, _ = site
    www = "https://www.vanderzee.nl"
    pages["https://vanderzee.nl/robots.txt"] = f"User-agent: *\nDisallow:\nSitemap: {www}/sitemap_index.xml\n"
    pages |= {url.replace(CAREERS, www): body.replace(CAREERS, www) if isinstance(body, str) else body
              for url, body in SITES["careers"].items()}
    found, = jsonld.discover("vanderzee.nl")
    assert found["url"] == f"{www}/vacature-sitemap.xml"


@pytest.mark.parametrize(("status", "gone"), [(301, True), (308, True), (302, False), (307, False)])
def test_only_a_page_moved_for_good_is_gone(site, status, gone):
    pages, _ = site
    url = f"{CAREERS}/vacatures/planner/"
    pages[url] = (status, f"{CAREERS}/vacatures/")
    if gone:
        assert jsonld.read_page(None, url) is None
    else:
        with pytest.raises(HTTPError):
            jsonld.read_page(None, url)


def test_a_posting_repeated_in_an_seo_graph_is_one_posting(site):
    pages, _ = site
    url = f"{CAREERS}/vacatures/planner/"
    job = json.loads(pages[url].split('<script type="application/ld+json">')[2].split("</script>")[0])
    graph = {"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, {**job, "url": url}]}
    pages[url] = pages[url].replace("</head>", f'<script type="application/ld+json">{json.dumps(graph)}</script></head>')
    assert jsonld.read_page(None, url)["jobPosting"]["url"] == url


@pytest.mark.parametrize(("bare_host", "location"), [
    ("werkenbij.vanderzee.nl", "/sitemap_index.xml"),
    ("vanderzee.nl", "https://www.vanderzee.nl/sitemap.xml"),
])
def test_validation_follows_a_default_sitemap_that_redirects_on_its_host_or_to_www(site, bare_host, location):
    pages, _ = site
    pages[f"https://{bare_host}/robots.txt"] = "User-agent: rolewatch\nDisallow: /vacatures/intern/\n"
    pages[f"https://{bare_host}/sitemap.xml"] = (301, location)
    if bare_host == "vanderzee.nl":
        # The www host serves the careers site's own files.
        www = "https://www.vanderzee.nl"
        pages |= {url.replace(CAREERS, www): body.replace(CAREERS, www) if isinstance(body, str) else body
                  for url, body in SITES["careers"].items()}
        pages["https://www.vanderzee.nl/sitemap.xml"] = (301, "/sitemap_index.xml")
    found, = jsonld.discover(bare_host)
    assert found["url"] == ("https://www.vanderzee.nl" if bare_host == "vanderzee.nl" else CAREERS) + \
        "/vacature-sitemap.xml"


def test_validation_keeps_the_job_sitemaps_found_before_the_sitemap_limit(site, monkeypatch):
    monkeypatch.setattr(jsonld, "MAX_SITEMAP_FILES", 3)
    found, = jsonld.discover("werkenbij.vanderzee.nl")
    assert found["url"] == SITEMAP
    with pytest.raises(jsonld.TooManySitemaps):
        list(jsonld.sitemap_pages(f"{CAREERS}/sitemap_index.xml", jsonld._robots("werkenbij.vanderzee.nl")))


def test_a_site_whose_postings_name_other_employers_is_an_aggregator(site):
    assert jsonld.discover("dewolffwerkt.nl") == [
        {"kind": "jsonld", "url": f"{AGGREGATOR}/job_listing-sitemap.xml", "name": "dewolffwerkt.nl",
         "aggregator": True}]


@pytest.mark.parametrize("refused", ["https://werkenbij.vanderzee.nl/robots.txt", f"{CAREERS}/sitemap_index.xml",
                                     f"{CAREERS}/vacatures/chauffeur-ce/"])
def test_a_site_that_refuses_the_crawler_is_blocked(site, refused):
    pages, _ = site
    pages[refused] = 403
    with pytest.raises(jsonld.SiteBlocked):
        jsonld.discover("werkenbij.vanderzee.nl")


def test_a_jsonld_site_is_never_a_watchable_board():
    with pytest.raises(ValueError):
        watchable_board(SITEMAP)


def test_the_newest_wdc_release_skips_years_not_yet_published(monkeypatch):
    from rolewatch import index_harvest

    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 8, tzinfo=tz)

    def read(url, parse, **_options):
        if "/2024-12/" not in url:
            raise HTTPError(url, 403, "Forbidden", {}, None)
        return parse(b"p")

    monkeypatch.setattr(index_harvest, "datetime", Now)
    monkeypatch.setattr(index_harvest, "_read", read)
    assert index_harvest.newest_wdc_release() == "WDC-2024-12"
