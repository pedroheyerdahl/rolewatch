import json
from types import SimpleNamespace

import pytest

from rolewatch import web_postings
from rolewatch.web_postings import LivePage, Opening, Openings, PageLink, public_url, verify_pages


def test_public_url_preserves_identity_and_removes_tracking():
    assert public_url("https://Jobs.Example.com/role?id=42&utm_source=x#apply") == "https://jobs.example.com/role?id=42"
    assert public_url("https://example.com/job?source=team&ref=123&gh_src=board") == "https://example.com/job?source=team&ref=123"
    assert public_url("https://acme.com/jobs?id=" + "é" * 400) is None


@pytest.mark.parametrize("url", ["http://example.com/a", "https://localhost/a", "https://127.0.0.1/a", "https://192.168.1.1/a",
                                 "https://user@example.com/a", "https://example.com:443/a", "https://intranet.local/a", "https://example.invalid/a"])
def test_public_url_rejects_unsafe_or_implausible_hosts(url):
    assert public_url(url) is None


@pytest.mark.parametrize(("link", "apply_url"), [
    (0, "https://hp.com/apply?id=23"), (1, None), (99, None),
], ids=["verified-link", "wrong-link", "out-of-range"])
def test_page_verification_requires_literal_evidence_and_a_careers_link_path(monkeypatch, link, apply_url):
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    home = "https://hp.com/"
    index = "https://jobs.hp.co.uk/careers"
    posting_url = "https://jobs.hp.co.uk/openings/23"
    forged_url = "https://jobs.hp.co.uk/openings/24"
    copied_url = "https://hp.net/openings/23"
    quote = "HP makes computers"
    page = ("We at HP need an SRE. Build data pipelines from Remote, Brazil.", "SRE | HP",
            (("Apply now", "https://hp.com/apply?id=23"), ("Careers", "https://hp.com/jobs")))
    pages = {
        home: (f"{quote}. [Careers]({index})", "HP"),
        "https://hp.net/": (f"{quote}. [SRE]({copied_url})", "All jobs | Reposts"),
        index: (f"[SRE]({posting_url}) [Other SRE]({forged_url})", "Careers | HP"),
        posting_url: page, forged_url: page, copied_url: page,
    }
    good = dict(title="SRE", employer="HP", duty="Build data pipelines", apply="Apply now",
                application_link=link, location="Remote, Brazil", publisher_quote=quote,
                career_path=[PageLink(page=0, link=0), PageLink(page=2, link=0)])

    def read(messages):
        assert [r["url"] for r in json.loads(messages[-1][1])["pages"]] == list(pages)
        return Openings(openings=[
            Opening(page=3, **good),
            Opening(page=4, **(good | {"duty": "Invented responsibilities",
                                       "career_path": [PageLink(page=0, link=0), PageLink(page=2, link=1)]})),
            Opening(page=5, **(good | {"career_path": [PageLink(page=1, link=0)]})),
        ])

    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(invoke=read))
    found = verify_pages({url: LivePage(url, *content) for url, content in pages.items()}).postings
    assert list(found) == [posting_url]
    assert found[posting_url]["application_url"] == apply_url
    assert found[posting_url]["location"] == "Remote, Brazil"
    assert found[posting_url]["description"] == page[0]


def test_model_closure_requires_literal_quote(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    pages = {"https://acme.com/jobs/42": ("We have filled this position.", "Data Engineer"),
             "https://acme.com/jobs/43": ("Applications remain open.", "AI Engineer")}
    findings = SimpleNamespace(openings=[], closures=[
        SimpleNamespace(page=0, quote="We have filled this position."),
        SimpleNamespace(page=1, quote="This position is closed."),
    ])
    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(invoke=lambda _: findings))
    result = verify_pages({url: LivePage(url, *content) for url, content in pages.items()})
    assert result.postings == {}
    assert result.closures == {"https://acme.com/jobs/42": "We have filled this position."}


def test_conflicting_closure_and_opening_preserves_existing_presence(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    url = "https://acme.com/jobs/42"
    text = "Acme Data Engineer. Build data pipelines. Apply now. We have filled this position."
    finding = Opening(page=0, title="Data Engineer", employer="Acme", duty="Build data pipelines",
                      apply="Apply now", application_link=None, location=None)
    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(invoke=lambda _: Openings(
        openings=[finding], closures=[web_postings.Closure(page=0, quote="We have filled this position.")]
    )))
    result = verify_pages({url: LivePage(url, text, "Data Engineer | Acme")})
    assert not result.postings and not result.closures


def test_page_reader_follows_public_links_to_an_exact_ats_requisition(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    url = "https://career-reposts.com/data-engineer"
    opening = "https://jobs.ashbyhq.com/employer/req"
    page = LivePage(url, f"[Malformed](https://[bad) [Private](//127.0.0.1/job) [Opening]({opening})", "Repost")
    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(invoke=lambda _: Openings(
        openings=[], follow=[PageLink(page=1, link=0), PageLink(page=0, link=1), PageLink(page=0, link=0)],
    )))
    visits = []

    def fetch(urls):
        visits.extend(urls)
        return {}

    result = verify_pages({url: page}, fetch=fetch)
    assert visits == ["https://career-reposts.com/"]
    assert result.boards == {opening}
    assert not result.postings


@pytest.mark.parametrize("host", ["nordicwidgets.com", "global.nordicwidgets.com"])
def test_branded_same_host_careers_index_can_link_to_the_publisher_opening(monkeypatch, host):
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    root = "https://nordicwidgets.com/"
    home = f"https://{host}/"
    index = f"{home}careers"
    opening = "https://hiring.nordicworks.com/jobs/data-engineer"
    pages = {
        home: LivePage(home, "Nordic Widgets makes scientific equipment.", "Nordic Widgets"),
        index: LivePage(index, "Open positions", "Careers | Nordic Widgets", (("Data Engineer", opening),)),
        opening: LivePage(opening, "Nordic Widgets. Build data pipelines.", "Data Engineer"),
    }
    if home != root:
        pages[root] = web_postings.PageRedirect(home)
    finding = Opening(page=2, title="Data Engineer", employer="Nordic Widgets", duty="Build data pipelines",
                      location=None, apply=None, application_link=None, publisher_page=0,
                      publisher_quote="Nordic Widgets makes scientific equipment.", career_path=[PageLink(page=1, link=0)])
    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(
        invoke=lambda _: Openings(openings=[finding])))
    publisher = verify_pages(pages).postings[opening]["raw"]["publisher"]
    assert publisher["homepage"] == home
    assert publisher["links"] == [{"from": index, "label": "Data Engineer", "url": opening}]


def test_branded_careers_subdomain_can_link_to_publisher_opening(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    home = "https://nordicwidgets.com/"
    index = "https://careers.nordicwidgets.com/"
    opening = "https://careers.nordicwidgets.com/jobs/data-engineer"
    pages = {
        home: LivePage(home, "Nordic Widgets makes scientific equipment.", "Nordic Widgets"),
        index: LivePage(index, "Open positions", "Careers | Nordic Widgets", (("Data Engineer", opening),)),
        opening: LivePage(opening, "Nordic Widgets. Build data pipelines.", "Data Engineer"),
    }
    finding = Opening(page=2, title="Data Engineer", employer="Nordic Widgets", duty="Build data pipelines",
                      location=None, apply=None, application_link=None, publisher_page=0,
                      publisher_quote="Nordic Widgets makes scientific equipment.",
                      career_path=[PageLink(page=1, link=0)])
    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(
        invoke=lambda _: Openings(openings=[finding])))

    assert opening in verify_pages(pages).postings


@pytest.mark.parametrize(("homepage_title", "index_link", "expected"), [
    ("Acme", "https://acme.com/careers", True),
    ("Different company", "https://acme.com/careers", False),
    ("Acme", "https://acme.com/unrelated", False),
])
def test_preferred_employer_board_requires_an_observed_homepage_path(monkeypatch, homepage_title, index_link, expected):
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    home = "https://acme.com/"
    careers = "https://acme.com/careers"
    board = "https://jobs.lever.co/acme"
    pages = {
        home: LivePage(home, "Acme builds systems.", homepage_title, (("Careers", index_link),)),
        careers: LivePage(careers, "Open roles", "Careers", (("View jobs", board),)),
    }
    response = {
        "openings": [],
        "publisher_boards": [{
            "publisher_page": 0, "publisher_quote": "Acme builds systems.",
            "career_path": [{"page": 0, "link": 0}, {"page": 1, "link": 0}],
        }],
    }
    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(
        invoke=lambda _: Openings.model_validate(response)))

    result = verify_pages(pages, preferred_company="Acme")

    assert result.publisher_boards == ({("lever", "https://api.lever.co/v0/postings/acme")} if expected else set())
    assert result.postings == {}


def test_preferred_employer_board_rejects_cross_domain_intermediate(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    home = "https://acme.com/"
    unrelated = "https://elsewhere.com/careers"
    board = "https://jobs.lever.co/acme/job-1"
    pages = {
        home: LivePage(home, "Acme builds systems.", "Acme", (("Careers", unrelated),)),
        unrelated: LivePage(unrelated, "Jobs", "Careers", (("Engineer", board),)),
    }
    response = {"openings": [], "publisher_boards": [{
        "publisher_page": 0, "publisher_quote": "Acme builds systems.",
        "career_path": [{"page": 0, "link": 0}, {"page": 1, "link": 0}],
    }]}
    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(
        invoke=lambda _: Openings.model_validate(response)))

    assert verify_pages(pages, preferred_company="Acme").publisher_boards == set()


def test_preferred_employer_board_accepts_an_exact_opening_link(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    home = "https://acme.com/"
    pages = {home: LivePage(home, "Acme builds systems.", "Acme",
                            (("Engineer", "https://jobs.lever.co/acme/job-1"),))}
    response = {"openings": [], "publisher_boards": [{
        "publisher_page": 0, "publisher_quote": "Acme builds systems.",
        "career_path": [{"page": 0, "link": 0}],
    }]}
    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(
        invoke=lambda _: Openings.model_validate(response)))

    assert verify_pages(pages, preferred_company="Acme").publisher_boards == {
        ("lever", "https://api.lever.co/v0/postings/acme"),
    }
