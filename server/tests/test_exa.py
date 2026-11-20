import json
from unittest.mock import patch

import pytest

from rolewatch.criteria import configured_queries

from rolewatch import exa


@pytest.mark.parametrize(("url", "kind", "req"), [
    ("https://jobs.ashbyhq.com/Acme/abc/application?utm_source=foo", "ashby", "abc"),
    ("https://jobs.eu.lever.co/acme/abc/apply", "lever", "abc"),
    ("https://boards.greenhouse.io/acme/jobs/42?gh_src=x", "greenhouse", "42"),
    ("https://apply.workable.com/acme/j/37A90941C3/apply", "workable", "37a90941c3"),
])
def test_resolves_exact_supported_opening(url, kind, req):
    board, requisition = exa.ats_lead(url)
    assert board["kind"] == kind
    assert requisition == req
    assert "api.eu.lever.co" in board["url"] if ".eu." in url else True


@pytest.mark.parametrize("url", [
    "https://jobs.ashbyhq.com.evil.test/acme/abc",
    "https://jobs.ashbyhq.com/acme",
    "https://job-boards.greenhouse.io/acme/jobs/not-an-id",
    "https://user@jobs.lever.co/acme/abc",
    "https://jobs.lever.co/acme/%2Fetc",
    "https://apply.workable.com/j/6AFC2BDFA3",
])
def test_unknown_or_untrusted_urls_are_never_fetched_as_boards(url):
    assert exa.ats_lead(url) is None


def test_search_asks_only_for_new_verifiable_postings_and_deduplicates_aliases(monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "test-fixture-key")
    with patch.object(exa.OPENER, "open") as request:
        response = request.return_value.__enter__.return_value
        response.read.return_value = json.dumps({
            "results": [
                {"url": "https://jobs.lever.co/acme/abc?utm_campaign=x", "title": "Platform engineer",
                 "highlights": ["Own context retrieval."]},
                {"url": "https://jobs.lever.co/acme/abc/apply", "title": "Parallel link"},
                {"url": "https://boards.greenhouse.io/acme/jobs/42?gh_src=x", "title": "Old host"},
                {"url": "https://jobs.lever.co/acme", "title": "Board page, no opening"},
                {"url": "https://acme.test/careers/job?id=32", "title": "Custom careers site"},
                {"url": "javascript:alert(1)", "title": "Invalid link"},
            ],
            "costDollars": {"total": 0.007},
        }).encode()
        leads, cost = exa.search("Hands-on applied AI roles remote from Brazil", "2026-11-18T00:00:00Z")
        sent = request.call_args.args[0]
        body = json.loads(sent.data)
        assert body["numResults"] == 20 and body["type"] == "auto" and body["userLocation"] == "BR"
        assert body["startPublishedDate"] == "2026-11-18T00:00:00Z"
        assert set(body["includeDomains"]) == {"jobs.ashbyhq.com", "jobs.lever.co", "jobs.eu.lever.co", "apply.workable.com",
                                               "job-boards.greenhouse.io", "boards.greenhouse.io"}
        assert sent.full_url == "https://api.exa.ai/search"
        exa.search("First search")
        assert "startPublishedDate" not in json.loads(request.call_args.args[0].data)
    assert [lead["url"] for lead in leads] == ["https://jobs.lever.co/acme/abc", "https://job-boards.greenhouse.io/acme/jobs/42"]
    assert leads[0]["highlight"] == "Own context retrieval."
    assert cost == 0.007


def test_no_key_fails_before_network(monkeypatch):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    with patch.object(exa.OPENER, "open") as opener, pytest.raises(exa.SearchError, match="EXA_API_KEY"):
        exa.search("Test")
    opener.assert_not_called()


def test_reordered_terms_keep_exa_query_text_and_batches_stable():
    criteria = {"titles": ["AI Engineer", "Data Engineer", "Research Engineer",
                          "Platform Architect", "Technical Lead"],
                "skills": ["Retrieval", "Evaluation", "Orchestration"]}
    reordered = {field: list(reversed(terms)) for field, terms in criteria.items()}
    assert configured_queries({"criteria": criteria}) == configured_queries({"criteria": reordered})
