import json
from types import SimpleNamespace

import pytest

from rolewatch import config, web_postings
from rolewatch.web_postings import Opening, Openings, public_url, verify_pages


def test_public_url_preserves_identity_and_removes_tracking():
    assert public_url("https://Jobs.Example.com/role?id=42&utm_source=x#apply") == "https://jobs.example.com/role?id=42"
    assert public_url("https://example.com/job?source=team&ref=123&gh_src=board") == "https://example.com/job?source=team&ref=123"
    assert public_url("https://acme.com/jobs?id=" + "é" * 400) is None


@pytest.mark.parametrize("url", ["http://example.com/a", "https://localhost/a", "https://127.0.0.1/a", "https://192.168.1.1/a",
                                 "https://user@example.com/a", "https://example.com:443/a", "https://intranet.local/a", "https://example.invalid/a"])
def test_public_url_rejects_unsafe_or_implausible_hosts(url):
    assert public_url(url) is None


@pytest.mark.parametrize(("link", "apply_url"), [
    (0, "https://hp.com/apply?id=23"), (1, None), (2, None),
], ids=["verified-link", "wrong-link", "out-of-range"])
def test_page_verification_requires_literal_evidence_and_independent_ownership(monkeypatch, link, apply_url):
    monkeypatch.setenv("ROLEWATCH_ENABLE_SEARCH_AI", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    monkeypatch.setitem(config.TRUSTED_EMPLOYER_DOMAINS, "jobs.hp.co.uk", {"hp"})
    monkeypatch.setitem(config.TRUSTED_EMPLOYER_DOMAINS, "hp.com", {"hp"})
    page = ("We at HP need an SRE. Build data pipelines from Remote, Brazil. "
            "[Apply now](https://hp.com/apply?id=23&utm_source=web) "
            "[Careers](https://hp.com/jobs)", "SRE | HP")
    posting_url = "https://jobs.hp.co.uk/openings/23"
    forged_url = "https://hp.com/forged"
    copied_url = "https://hp.net/openings/23"
    good = dict(title="SRE", employer="HP", duty="Build data pipelines", apply="Apply now",
                application_link=link, location="Remote, Brazil")

    def read(messages):
        assert [r["url"] for r in json.loads(messages[-1][1])] == [posting_url, forged_url, copied_url]
        return Openings(openings=[Opening(page=0, **good),
                                  Opening(page=1, **(good | {"duty": "Invented responsibilities"})),
                                  Opening(page=2, **good)])

    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(invoke=read))
    found, _ = verify_pages({posting_url: page, forged_url: page, copied_url: page})
    assert list(found) == [posting_url]
    assert found[posting_url]["application_url"] == apply_url
    assert found[posting_url]["location"] == "Remote, Brazil"


def test_model_closure_requires_literal_quote(monkeypatch):
    monkeypatch.setenv("ROLEWATCH_ENABLE_SEARCH_AI", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    pages = {"https://acme.com/jobs/42": ("We have filled this position.", "Data Engineer"),
             "https://acme.com/jobs/43": ("Applications remain open.", "AI Engineer")}
    findings = SimpleNamespace(openings=[], closures=[
        SimpleNamespace(page=0, quote="We have filled this position."),
        SimpleNamespace(page=1, quote="This position is closed."),
    ])
    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(invoke=lambda _: findings))
    postings, closed = verify_pages(pages)
    assert postings == {}
    assert closed == {"https://acme.com/jobs/42": "We have filled this position."}


def test_conflicting_closure_and_opening_preserves_existing_presence(monkeypatch):
    monkeypatch.setenv("ROLEWATCH_ENABLE_SEARCH_AI", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    url = "https://acme.com/jobs/42"
    text = "Acme Data Engineer. Build data pipelines. Apply now. We have filled this position."
    finding = Opening(page=0, title="Data Engineer", employer="Acme", duty="Build data pipelines",
                      apply="Apply now", application_link=None, location=None)
    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(invoke=lambda _: Openings(
        openings=[finding], closures=[web_postings.Closure(page=0, quote="We have filled this position.")]
    )))
    assert verify_pages({url: (text, "Data Engineer | Acme")}) == ({}, {})


@pytest.mark.parametrize(("employer", "url"), [
    ("Scale AI", "https://scale.com/careers/42"),
    ("dbt Labs", "https://www.getdbt.com/careers/42"),
])
def test_first_party_openings_do_not_require_brand_matching_domain(monkeypatch, employer, url):
    monkeypatch.setenv("ROLEWATCH_ENABLE_SEARCH_AI", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    text = f"{employer} needs a Data Engineer. Build data pipelines. Apply now."
    opening = Opening(page=0, title="Data Engineer", employer=employer, duty="Build data pipelines",
                      apply="Apply now", application_link=None, location=None)
    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(
        invoke=lambda _: Openings(openings=[opening])))
    postings, _ = verify_pages({url: (text, f"Data Engineer | {employer}")})
    assert url in postings
