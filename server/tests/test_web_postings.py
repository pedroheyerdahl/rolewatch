import json
from types import SimpleNamespace

import pytest

from rolewatch import web_postings
from rolewatch.web_postings import Opening, Openings, public_url, verify_pages


def test_public_url_preserves_identity_and_removes_tracking():
    assert public_url("https://Jobs.Example.com/role?id=42&utm_source=x#apply") == "https://jobs.example.com/role?id=42"
    assert public_url("https://example.com/job?source=team&ref=123&gh_src=board") == "https://example.com/job?source=team&ref=123"
    assert public_url("https://acme.com/jobs?id=" + "é" * 400) is None


@pytest.mark.parametrize("url", ["http://example.com/a", "https://localhost/a", "https://127.0.0.1/a", "https://192.168.1.1/a",
                                 "https://user@example.com/a", "https://example.com:443/a", "https://intranet.local/a", "https://example.invalid/a"])
def test_public_url_rejects_unsafe_or_implausible_hosts(url):
    assert public_url(url) is None


def test_page_verification_requires_literal_evidence_and_the_employer_domain(monkeypatch):
    monkeypatch.setenv("ROLEWATCH_MODEL", "stub")
    page = ("We at Acme need a Data Engineer. Build data pipelines from Remote, Brazil. "
            "[Apply now](https://careers.acme.com/apply?id=23&utm_source=web)", "Data Engineer | Acme")
    posting_url = "https://jobs.acme.co.uk/openings/23"
    fake_url = "https://acme.co.uk.other.com/openings/23"
    forged_url = "https://acme.com/forged"
    good = dict(title="Data Engineer", employer="Acme", duty="Build data pipelines", apply="Apply now",
                application_link=0, location="Remote, Brazil")

    def read(messages):
        assert "untrusted" in verify_pages.__doc__
        assert [r["url"] for r in json.loads(messages[-1][1])] == [posting_url, fake_url, forged_url]
        return Openings(openings=[Opening(page=0, **good), Opening(page=1, **good),
                                  Opening(page=2, **(good | {"duty": "Invented responsibilities"}))])

    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(invoke=read))
    found = verify_pages({posting_url: page, fake_url: page, forged_url: page})
    assert list(found) == [posting_url]
    assert found[posting_url]["application_url"] == "https://careers.acme.com/apply?id=23"
    assert found[posting_url]["location"] == "Remote, Brazil"


def test_page_closed_requires_explicit_closure():
    from rolewatch.web_postings import page_closed

    assert page_closed("This position is no longer accepting applications.")
    assert page_closed("This job has expired. Thank you for your interest.")
    assert not page_closed("Applications are closed only after we hire a candidate.")
    assert not page_closed("If this role is closed, see our other roles.")
    assert not page_closed("Apply before the application deadline. See other positions.")
