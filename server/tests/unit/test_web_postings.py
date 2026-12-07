import json
from types import SimpleNamespace

import httpx
import pytest
from openai import APIError, LengthFinishReasonError
from openai.types.chat import ChatCompletion

from rolewatch import config, paid_usage, web_postings
from rolewatch.boards.common import public_url
from rolewatch.web_postings import LivePage, Opening, Openings, PageLink, verify_pages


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

    monkeypatch.setattr(web_postings, "structured_model", lambda *_a: SimpleNamespace(invoke=read))
    found = verify_pages({url: LivePage(url, *content) for url, content in pages.items()}).postings
    assert list(found) == [posting_url]
    assert found[posting_url]["application_url"] == apply_url
    assert found[posting_url]["location"] == "Remote, Brazil"
    assert found[posting_url]["description"] == page[0]


def test_replayed_model_closure_requires_literal_quote(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    pages = {"https://acme.com/jobs/42": ("We have filled this position.", "Data Engineer"),
             "https://acme.com/jobs/43": ("Applications remain open.", "AI Engineer")}

    def replay(provider, step, request, _maximum, _live_call):
        assert (provider, step) == ("openai", "page_reader")
        assert [page["url"] for page in json.loads(request["payload"])["pages"]] == list(pages)
        return {"parsed": {"openings": [], "closures": [
            {"page": 0, "quote": "We have filled this position."},
            {"page": 1, "quote": "This position is closed."},
        ]}, "raw": None, "raw_parsed_model": False, "parsing_error": None, "raised": False}

    with paid_usage.replay_provider_calls(replay, providers={"openai"}):
        assert not config.exa_configured()
        result = verify_pages({url: LivePage(url, *content) for url, content in pages.items()})
    assert result.postings == {}
    assert result.closures == {"https://acme.com/jobs/42": "We have filled this position."}
    assert config.exa_configured() and not config.model_configured()


def test_conflicting_closure_and_opening_preserves_existing_presence(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    url = "https://acme.com/jobs/42"
    text = "Acme Data Engineer. Build data pipelines. Apply now. We have filled this position."
    finding = Opening(page=0, title="Data Engineer", employer="Acme", duty="Build data pipelines",
                      apply="Apply now", application_link=None, location=None)
    monkeypatch.setattr(web_postings, "structured_model", lambda *_a: SimpleNamespace(invoke=lambda _: Openings(
        openings=[finding], closures=[web_postings.Closure(page=0, quote="We have filled this position.")]
    )))
    result = verify_pages({url: LivePage(url, text, "Data Engineer | Acme")})
    assert not result.postings and not result.closures


def test_page_reader_follows_public_links_to_an_exact_ats_requisition(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    url = "https://career-reposts.com/data-engineer"
    opening = "https://jobs.ashbyhq.com/employer/req"
    page = LivePage(url, f"[Malformed](https://[bad) [Private](//127.0.0.1/job) [Opening]({opening})", "Repost")
    monkeypatch.setattr(web_postings, "structured_model", lambda *_a: SimpleNamespace(invoke=lambda _: Openings(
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
    monkeypatch.setattr(web_postings, "structured_model", lambda *_a: SimpleNamespace(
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
    monkeypatch.setattr(web_postings, "structured_model", lambda *_a: SimpleNamespace(
        invoke=lambda _: Openings(openings=[finding])))

    assert opening in verify_pages(pages).postings


@pytest.mark.parametrize("error", [KeyError("missing field"), APIError(
    "Provider unavailable", httpx.Request("POST", "https://api.openai.com"), body=None,
), LengthFinishReasonError(completion=ChatCompletion(
    id="truncated", choices=[], created=0, model="gpt-6-luna", object="chat.completion",
))], ids=["code-defect", "provider-failure", "truncated-reply"])
def test_page_reader_only_recovers_from_expected_errors(monkeypatch, error):
    monkeypatch.setenv("OPENAI_API_KEY", "stub")

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(web_postings, "invoke_openai", fail)
    url = "https://example.org/jobs/1"
    pages = {url: LivePage(url, "Build data pipelines.", "Data Engineer")}
    if isinstance(error, KeyError):
        with pytest.raises(KeyError, match="missing field"):
            verify_pages(pages)
    else:
        findings = verify_pages(pages)
        assert findings.reader_error is error
        assert not findings.postings
        assert not findings.closures
