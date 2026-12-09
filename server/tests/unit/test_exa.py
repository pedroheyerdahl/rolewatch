from contextlib import contextmanager
import json

import pytest


from rolewatch import ai_steps, boards, discovery, employer, exa, exa_client, paid_usage, source_http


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
    board, requisition = boards.ats_lead(url)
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
    assert boards.ats_lead(url) is None


def test_search_asks_only_for_new_verifiable_postings_and_deduplicates_aliases(monkeypatch, exa_transport):
    monkeypatch.setenv("EXA_API_KEY", "test-fixture-key")
    exa_transport.body = json.dumps({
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
    leads = exa.search("Hands-on applied AI roles remote from Portugal", residence="PT", step="discovery_search")
    sent = exa_transport.requests[0]
    body = json.loads(sent.data)
    assert body["numResults"] == 25 and body["type"] == "auto" and body["userLocation"] == "PT"
    assert set(body["includeDomains"]) == {"jobs.ashbyhq.com", "jobs.lever.co", "jobs.eu.lever.co", "apply.workable.com",
                                           "job-boards.greenhouse.io", "boards.greenhouse.io", "myworkdayjobs.com",
                                           "breezy.hr", "jobs.smartrecruiters.com", "teamtailor.com"}
    assert sent.full_url == "https://api.exa.ai/search"
    assert [lead["url"] for lead in leads] == ["https://jobs.lever.co/acme/abc", "https://job-boards.greenhouse.io/acme/jobs/42"]
    assert leads[0]["highlight"] == "Own context retrieval."


def test_search_removes_nul_from_lead_text(monkeypatch, exa_transport):
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    url = "https://jobs.lever.co/acme/abc"
    exa_transport.body = json.dumps({"results": [{
        "url": url, "title": "Platform\x00 engineer", "highlights": ["\x00", "Own context\x00 retrieval."],
    }]}).encode()

    assert exa.search("Platform engineer", step="discovery_search") == [{
        "url": url, "title": "Platform engineer", "highlight": "Own context retrieval.",
    }]


def test_verified_careers_subpages_keep_employer_and_supported_ats_leads(
    exa_transport, monkeypatch, record_provider_replies, capsys,
):
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    exa_transport.body = json.dumps({"results": [{
        "url": "https://alpha.com/careers",
        "subpages": [
            {"url": "https://jobs.alpha.com/jobs/engineer", "title": "Data Engineer"},
            {"url": "https://jobs.lever.co/alpha/a", "title": "Applied AI Engineer"},
            {"url": "https://unrelated.com/jobs/engineer", "title": "An unrelated opening"},
        ],
    }], "costDollars": {"total": 0.006}}).encode()

    def find():
        return exa.career_subpages("https://alpha.com/careers", ["Data Engineer"], step="preferred_careers")

    with record_provider_replies() as (records, replay):
        leads = find()
    with monkeypatch.context() as offline:
        offline.delenv("EXA_API_KEY")
        with paid_usage.replay_provider_calls(replay, providers={"exa"}):
            assert find() == leads
    assert len(exa_transport.requests) == 1
    maximum, reply = next(iter(records.values()))
    assert maximum > 0 and reply["dollars"] == 0.006 and reply["latency_ms"] >= 0
    event, = [event for event in map(json.loads, capsys.readouterr().out.splitlines()) if event.get("stage") == "exa_request"]
    assert event["step"] == "preferred_careers"

    payload = json.loads(exa_transport.requests[0].data)
    assert payload["maxAgeHours"] == 6
    assert payload["subpages"] == 5
    assert payload["subpageTarget"] == ["Data Engineer", "job openings"]
    assert [lead["url"] for lead in leads] == [
        "https://jobs.alpha.com/jobs/engineer", "https://jobs.lever.co/alpha/a",
    ]

    original = ai_steps.digests()["preferred_careers"]
    monkeypatch.setattr(exa, "CAREER_SUBPAGE_LIMIT", 4)
    find()
    assert json.loads(exa_transport.requests[-1].data)["subpages"] == 4
    assert ai_steps.digests()["preferred_careers"] != original


def test_no_key_fails_before_network(monkeypatch, exa_transport):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    with pytest.raises(exa_client.ExaError, match="EXA_API_KEY"):
        exa.search("Test", step="discovery_search")
    assert not exa_transport.requests


def test_employer_research_retries_a_failed_query_and_caches_success(monkeypatch, record_provider_replies):
    monkeypatch.setattr(employer, "time", lambda: 0)
    company = "Research Fixture"
    url = "https://jobs.ashbyhq.com/research-fixture/123"
    posting = {"key": "ashby:api.ashbyhq.com:research-fixture:123", "company": company,
               "title": "Engineer", "url": url}
    headquarters = "https://researchfixture.com/contact"
    remote = "https://researchfixture.com/careers"
    calls = []
    limits = []

    def search(endpoint, payload, *, step):
        assert endpoint == "search"
        about_employer = "headquarters" in payload["query"]
        calls.append(about_employer)
        limits.append(payload["numResults"])
        if len(calls) == 1:
            raise employer.exa_client.ExaError("Rate limited", stop=True)
        return {"results": [{"url": headquarters if about_employer else remote, "text": "Evidence"}]}

    monkeypatch.setenv("EXA_API_KEY", "test-exa")
    monkeypatch.setattr(employer.exa_client, "post", search)

    def find_sources():
        sources, unavailable = employer.research(posting, need_hiring_area=True, need_employer=True)
        return [source["url"] for source in sources], unavailable

    assert find_sources() == ([remote], "employer_research_unavailable")
    assert find_sources() == ([headquarters, remote], None)
    assert find_sources() == ([headquarters, remote], None)
    assert calls == [True, False, True]

    with record_provider_replies():
        monkeypatch.setattr(employer, "RESEARCH_RESULT_LIMIT", 1)
        assert find_sources() == ([headquarters, remote], None)
    assert limits == [8, 8, 8, 1, 1]


def test_a_saved_headquarters_search_serves_every_posting_of_the_company(monkeypatch):
    url = "https://jobs.ashbyhq.com/research-fixture/{}"
    posting = {"key": "ashby:api.ashbyhq.com:research-fixture:{}", "company": "Research Fixture", "title": "Engineer"}
    saved, claims, searches = {}, [], []

    @contextmanager
    def claim(key):
        claims.append(key)
        yield

    pages = employer.PageStore(saved.get, saved.__setitem__, claim)

    def search(endpoint, payload, *, step):
        searches.append(payload["query"])
        return {"results": [{"url": "https://researchfixture.com/contact", "text": "Evi\x00dence",
                             "highlights": ["Head\x00quarters"]}]}

    monkeypatch.setenv("EXA_API_KEY", "test-exa")
    monkeypatch.setattr(employer.exa_client, "post", search)
    for job in ("1", "2", "3"):
        found = employer.research({**posting, "key": posting["key"].format(job), "url": url.format(job),
                                   "title": f"Engineer {job}"}, need_employer=True, need_hiring_area=True, pages=pages)
        assert [source["url"] for source in found[0]] == ["https://researchfixture.com/contact"]
        assert all("\x00" not in source["text"] for source in found[0])
    # One headquarters search for the company, and a hiring-area search for each posting's title.
    assert [("headquarters" in query) for query in searches] == [True, False, False, False]
    assert len(saved) == len(set(claims)) == 1


@pytest.mark.parametrize("publisher", [True, False])
def test_employer_research_uses_verified_homepage_for_custom_posting(monkeypatch, publisher):
    url = "https://careers.fixturehiring.com/jobs/123"
    domain = "researchfixture.com" if publisher else "fixturehiring.com"
    official = f"https://{domain}/contact"
    posting = {"key": f"web:{url}", "company": "Research Fixture", "title": "Engineer", "url": url,
               "raw": {"publisher": {"homepage": "https://researchfixture.com/"}} if publisher else {}}

    def search(endpoint, payload, *, step):
        assert payload["includeDomains"] == [domain]
        return {"results": [{"url": official, "text": "Headquarters evidence"}]}

    monkeypatch.setenv("EXA_API_KEY", "test-exa")
    monkeypatch.setattr(employer.exa_client, "post", search)
    sources, unavailable = employer.research(posting, need_hiring_area=False, need_employer=True)
    assert not unavailable
    assert [source["url"] for source in sources] == [official]


@pytest.mark.parametrize(("answer", "text", "resolved"), [
    ({"type": "choice", "choice": "DE", "probabilities": {"DE": 0.97}}, "Contact. Our headquarters are in Germany.", "DE"),
    ({"type": "choice", "choice": "DE", "probabilities": {"DE": 0.6}}, "Our headquarters are in Germany.", None),
    ({"type": "choice", "choice": "DE", "probabilities": {"DE": 0.97}}, "We hire in Germany. Offices worldwide.", None),
    ({"type": "refusal"}, "Our headquarters are in Germany.", None),
])
def test_headquarters_decision_stands_only_with_a_first_party_sentence(monkeypatch, answer, text, resolved):
    url = "https://jobs.ashbyhq.com/research-fixture/123"
    posting = {"key": "ashby:api.ashbyhq.com:research-fixture:123", "company": "Research Fixture", "title": "Engineer",
               "url": url, "description": "Research Fixture builds pipelines."}

    def search(endpoint, payload, *, step):
        assert payload["decisions"]["questions"]["headquarters"] is employer.HEADQUARTERS_QUESTION
        assert "Research Fixture builds pipelines." in payload["decisions"]["decisionPrompt"]
        return {"results": [{"url": "https://researchfixture.com/contact", "text": text}],
                "decisions": {"answers": {"headquarters": answer}}}

    monkeypatch.setenv("EXA_API_KEY", "test-exa")
    monkeypatch.setattr(employer, "HEADQUARTERS_SOURCE", "decisions")
    monkeypatch.setattr(employer.exa_client, "post", search)
    employer._research.cache_clear()
    sources, _ = employer.research(posting, need_hiring_area=False, need_employer=True)
    fact = employer.decided_headquarters(sources)
    assert (fact.claims[0].value if fact else None) == resolved
    if fact:
        assert fact.claims[0].ref == "https://researchfixture.com/contact"
        assert fact.claims[0].quote == "Our headquarters are in Germany."


@pytest.mark.parametrize("missing", [None, "EXA_API_KEY", "OPENAI_API_KEY"])
def test_hacker_news_keeps_public_leads_when_web_verification_is_available(monkeypatch, missing):
    active = "https://jobs.ashbyhq.com/employer/requisition"
    new_employer = "https://www.employer.com/careers/role"
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    if missing:
        monkeypatch.delenv(missing)
    responses = {
        "jobstories.json": [11, 12, 13, 14, 15],
        "12.json": {"id": 12, "type": "job", "url": active, "title": "Staff AI Engineer"},
        "13.json": {"id": 13, "type": "job", "url": new_employer},
        "14.json": {"id": 14, "type": "job", "url": active, "deleted": True},
        "15.json": {"id": 15, "type": "job", "url": "https://untrusted.com/careers/role"},
    }
    monkeypatch.setattr(source_http, "fetch_json", lambda url: responses[url.rsplit("/", 1)[-1]])
    items, checked, leads = discovery.hacker_news({11})
    assert items == [11, 12, 13, 14, 15]
    assert checked == 4
    expected = [active] if missing else [active, new_employer, responses["15.json"]["url"]]
    assert [lead["url"] for lead in leads] == expected


def test_open_search_omits_domain_and_date_filters_and_keeps_new_hosts(monkeypatch, exa_transport):
    monkeypatch.setenv("EXA_API_KEY", "test-fixture-key")
    exa_transport.body = json.dumps({
        "results": [{"url": "https://newemployer.com/openings/123?utm_source=search"},
                    {"url": "https://newemployer.com/openings/123#apply"},
                    {"url": "https://127.0.0.1/internal"}]}).encode()
    leads = exa.search("remote research engineering positions", open_web=True, step="discovery_search")
    body = json.loads(exa_transport.requests[0].data)
    assert "includeDomains" not in body and "startPublishedDate" not in body
    assert [lead["url"] for lead in leads] == ["https://newemployer.com/openings/123"]


def test_search_resolves_employer_greenhouse_alias(monkeypatch):
    monkeypatch.setattr(exa, "post", lambda *_, step: {"results": [
        {"url": "https://www.phdata.io/jobs?gh_jid=8084122&utm_source=search"},
        {"url": "https://job-boards.greenhouse.io/phdata/jobs/8084122"},
        {"url": "https://careers.cookunity.com/open-roles?gh_jid=8019593003"},
        {"url": "https://unrelated.com/jobs?gh_jid=8084122"},
        {"url": "https://www.phdata.io/jobs?gh_jid=1&gh_jid=2"},
        {"url": "https://jobs.lever.co/acme"},
    ]})
    leads = exa.search("Role", step="discovery_search")
    assert [lead["url"] for lead in leads] == [
        "https://job-boards.greenhouse.io/phdata/jobs/8084122",
        "https://job-boards.greenhouse.io/cookunity/jobs/8019593003",
    ]


def test_site_search_includes_employer_subdomains_but_rejects_lookalikes(monkeypatch, exa_transport):
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    url = "https://www.tulipsoftware.com/careers/engineer"
    exa_transport.body = json.dumps({"results": [
        {"url": url + "?utm_source=search"},
        {"url": "https://careers.tulipsoftware.com/jobs/42"},
        {"url": "https://tulipsoftware.com.lookalike.net/careers/engineer"},
        {"url": "https://jobs.ashbyhq.com/other/engineer"},
    ]}).encode()
    leads = exa.search("Data Engineer openings", site="tulipsoftware.com", step="discovery_search")
    assert json.loads(exa_transport.requests[0].data)["includeDomains"] == ["tulipsoftware.com", "*.tulipsoftware.com"]
    assert [lead["url"] for lead in leads] == [url, "https://careers.tulipsoftware.com/jobs/42"]
