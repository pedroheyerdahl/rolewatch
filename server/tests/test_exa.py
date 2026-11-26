import json
from unittest.mock import patch

import pytest

from rolewatch.criteria import configured_queries

from rolewatch import exa, exa_client


@pytest.mark.parametrize(("url", "kind", "req"), [
    ("https://jobs.ashbyhq.com/Acme/abc/application?utm_source=foo", "ashby", "abc"),
    ("https://careers.turing.com/job/5819904004", "greenhouse", "5819904004"),
    ("https://careers.turing.com/job/apply/5819904004", "greenhouse", "5819904004"),
    ("https://jobs.eu.lever.co/acme/abc/apply", "lever", "abc"),
    ("https://boards.greenhouse.io/acme/jobs/42?gh_src=x", "greenhouse", "42"),
    ("https://apply.workable.com/acme/j/37A90941C3/apply", "workable", "37a90941c3"),
    ("https://abb.wd3.myworkdayjobs.com/en-US/External_Career_Page/job/Global-AI-Solution-Engineer_JR00051137-1", "workday", "jr00051137"),
    ("https://vigil-global.breezy.hr/p/c4035bc588f101-data-ml-engineer", "breezy", "c4035bc588f101"),
    ("https://jobs.smartrecruiters.com/Talan/744000000000001-staff-data-engineer", "smartrecruiters", "744000000000001"),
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
    "https://abb.wd3.myworkdayjobs.com.evil.test/External/job/Engineer_JR10",
    "https://abb.wd3.myworkdayjobs.com/External/job/%2e%2e/Engineer_JR10",
    "https://vigil-global.breezy.hr/p/%2e%2e",
])
def test_unknown_or_untrusted_urls_are_never_fetched_as_boards(url):
    assert exa.ats_lead(url) is None


def test_search_asks_only_for_new_verifiable_postings_and_deduplicates_aliases(monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "test-fixture-key")
    with patch.object(exa_client.OPENER, "open") as request:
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
        leads, cost, _ = exa.search("Hands-on applied AI roles remote from Brazil", "2026-11-18T00:00:00Z")
        sent = request.call_args.args[0]
        body = json.loads(sent.data)
        assert body["numResults"] == exa.RESULTS_PER_QUERY and body["type"] == "auto" and body["userLocation"] == "BR"
        assert body["startPublishedDate"] == "2026-11-18T00:00:00Z"
        assert set(body["includeDomains"]) == {"jobs.ashbyhq.com", "jobs.lever.co", "jobs.eu.lever.co", "apply.workable.com",
                                               "job-boards.greenhouse.io", "boards.greenhouse.io", "myworkdayjobs.com",
                                               "breezy.hr", "jobs.smartrecruiters.com", "teamtailor.com", "careers.flylance.com", "www.onstrider.com", "hirelitt.codelitt.dev"}
        assert sent.full_url == "https://api.exa.ai/search"
        exa.search("First search")
        assert "startPublishedDate" not in json.loads(request.call_args.args[0].data)
    assert [lead["url"] for lead in leads] == ["https://jobs.lever.co/acme/abc", "https://job-boards.greenhouse.io/acme/jobs/42"]
    assert leads[0]["highlight"] == "Own context retrieval."
    assert cost == 0.007


def test_no_key_fails_before_network(monkeypatch):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    with patch.object(exa_client.OPENER, "open") as opener, pytest.raises(exa.SearchError, match="EXA_API_KEY"):
        exa.search("Test")
    opener.assert_not_called()


def test_hacker_news_checks_only_new_posts_and_requires_an_exact_employer_link(monkeypatch):
    active = "https://jobs.ashbyhq.com/employer/requisition"
    responses = {
        "jobstories.json": [11, 12, 13, 14],
        "12.json": {"id": 12, "type": "job", "url": active, "title": "Staff AI Engineer"},
        "13.json": {"id": 13, "type": "job", "url": "https://employer.test/careers"},
        "14.json": {"id": 14, "type": "job", "url": active, "deleted": True},
    }
    monkeypatch.setattr(exa, "_fetch_json", lambda url: responses[url.rsplit("/", 1)[-1]])
    items, checked, leads = exa.hacker_news({11})
    assert items == [11, 12, 13, 14]
    assert checked == 3
    assert leads == [{"url": active, "title": "Staff AI Engineer", "highlight": "", "hn_id": 12}]


def test_reordered_terms_keep_exa_query_text_and_batches_stable():
    criteria = {"titles": ["AI Engineer", "Data Engineer", "Research Engineer",
                          "Platform Architect", "Technical Lead"],
                "skills": ["Retrieval", "Evaluation", "Orchestration"]}
    reordered = {field: list(reversed(terms)) for field, terms in criteria.items()}
    assert configured_queries({"criteria": criteria}) == configured_queries({"criteria": reordered})


def test_data_roles_have_independent_brazil_regional_searches_without_changing_existing_batches():
    queries = dict(configured_queries({}))
    assert "Principal Data Engineer; Senior Agent Systems Engineer" in queries["Target roles 1"]
    assert "Senior Applied AI Engineer; Staff Data Engineer; Technical Head of Data" in queries["Target roles 2"]
    for title in ("Senior Data Engineer", "Senior Data Platform Engineer", "Data Architect", "Senior Data Scientist"):
        assert queries[f"Target role: {title}"] == f"Employer job postings for {title}. Remote from Brazil, Latin America, LATAM, Americas or worldwide."


def test_independent_data_searches_respect_profile_titles_and_residence():
    queries = dict(configured_queries({"criteria": {"titles": ["Data Architect"], "skills": [], "residence": "PT"}}))
    assert queries == {"Target role: Data Architect": "Employer job postings for Data Architect. Remote from Portugal or worldwide."}


def test_open_search_omits_domain_and_date_filters_and_keeps_new_hosts(monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "test-fixture-key")
    with patch.object(exa_client.OPENER, "open") as request:
        request.return_value.__enter__.return_value.read.return_value = json.dumps({
            "results": [{"url": "https://newemployer.com/openings/123?utm_source=search"},
                        {"url": "https://newemployer.com/openings/123#apply"},
                        {"url": "https://127.0.0.1/internal"}]}).encode()
        leads, _, _ = exa.search("remote research engineering positions", open_web=True)
        body = json.loads(request.call_args.args[0].data)
        assert "includeDomains" not in body and "startPublishedDate" not in body
        assert [lead["url"] for lead in leads] == ["https://newemployer.com/openings/123"]


def test_search_reports_raw_results_and_resolves_employer_greenhouse_alias(monkeypatch):
    monkeypatch.setattr(exa, "post", lambda *_: {"results": [
        {"url": "https://www.phdata.io/jobs?gh_jid=8084122&utm_source=search"},
        {"url": "https://job-boards.greenhouse.io/phdata/jobs/8084122"},
        {"url": "https://careers.cookunity.com/open-roles?gh_jid=8019593003"},
        {"url": "https://unrelated.com/jobs?gh_jid=8084122"},
        {"url": "https://www.phdata.io/jobs?gh_jid=1&gh_jid=2"},
        {"url": "https://jobs.lever.co/acme"},
    ]})
    leads, _, counts = exa.search("Role")
    assert [lead["url"] for lead in leads] == [
        "https://job-boards.greenhouse.io/phdata/jobs/8084122",
        "https://job-boards.greenhouse.io/cookunity/jobs/8019593003",
    ]
    assert counts == {"raw_results": 6, "rejected_results": 3, "duplicate_results": 1}
