import json
from unittest.mock import patch

import pytest

from rolewatch import exa


@pytest.mark.parametrize(("url", "kind", "req"), [
    ("https://jobs.ashbyhq.com/Acme/abc/application?utm_source=foo", "ashby", "abc"),
    ("https://jobs.eu.lever.co/acme/abc/apply", "lever", "abc"),
    ("https://boards.greenhouse.io/acme/jobs/42?gh_src=x", "greenhouse", "42"),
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
])
def test_unknown_or_untrusted_urls_are_never_fetched_as_boards(url):
    assert exa.ats_lead(url) is None


def test_search_is_bounded_and_deduplicates_tracking_aliases(monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "test-fixture-key")
    with patch.object(exa.OPENER, "open") as request:
        response = request.return_value.__enter__.return_value
        response.read.return_value = json.dumps({
            "results": [
                {"url": "https://jobs.lever.co/acme/abc?utm_campaign=x", "title": "Platform engineer",
                 "highlights": ["Own context retrieval."]},
                {"url": "https://jobs.lever.co/acme/abc/apply", "title": "Parallel link"},
                {"url": "https://acme.test/careers/job?id=32", "title": "Custom careers site"},
                {"url": "https://board.test/jobs/first", "title": "Mirror",
                 "extras": {"links": ["https://jobs.lever.co/acme/abc/apply"]}},
                {"url": "https://board.test/jobs/second", "title": "Another role",
                 "extras": {"links": ["https://jobs.lever.co/acme/def/apply"]}},
                {"url": "javascript:alert(1)", "title": "Invalid link"},
            ],
            "costDollars": {"total": 0.007},
        }).encode()
        leads, cost = exa.search("Hands-on applied AI roles remote from Brazil", include_domains=["board.test"])
        sent = request.call_args.args[0]
        body = json.loads(sent.data)
        assert body["numResults"] == 20 and body["type"] == "auto"
        assert body["userLocation"] == "BR" and body["includeDomains"] == ["board.test"]
        assert body["contents"] == {"highlights": True, "extras": {"links": 20}}
        assert sent.full_url == "https://api.exa.ai/search"
    assert len(leads) == 3
    assert leads[0]["highlight"] == "Own context retrieval."
    assert leads[1]["url"].endswith("?id=32")
    assert leads[2]["url"] == "https://jobs.lever.co/acme/def"
    assert cost == 0.007


def test_no_key_fails_before_network(monkeypatch):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    with patch.object(exa.OPENER, "open") as opener, pytest.raises(exa.SearchError, match="EXA_API_KEY"):
        exa.search("Test")
    opener.assert_not_called()
