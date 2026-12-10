from contextlib import contextmanager

import pytest


from rolewatch import boards, employer, exa_client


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



def test_no_key_fails_before_network(monkeypatch, exa_transport):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    with pytest.raises(exa_client.ExaError, match="EXA_API_KEY"):
        exa_client.post("search", {"query": "Test"}, step="source_discovery_search")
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


@pytest.mark.parametrize(("text", "country", "expected"), [
    ("Northstar AI is headquartered in Lisbon, Portugal.", "Portugal", "PT"),
    # Research keeps a headquarters only through the description check: a legal entity is not a home base.
    ('"Northstar" means Northstar Pte. Ltd., a Singapore corporate entity, with a place of business in Singapore.',
     "Singapore", None),
])
def test_research_keeps_a_headquarters_only_where_a_page_states_a_home_base(monkeypatch, text, country, expected):
    reading = employer.ResearchReading(
        headquarters={"country": country, "quote": text, "source": 0}, work_options=[])
    monkeypatch.setattr(employer, "structured_model", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(employer, "invoke_openai", lambda *_args, **_kwargs: reading)
    posting = {"title": "Engineer", "company": "Northstar", "description": ""}
    facts = employer.research_facts(posting, [{"url": "https://northstar.example/terms", "text": text}])
    assert [claim.value for claim in facts.employer_hq_country.claims] == ([expected] if expected else [])


REMOTE_PAGE = "Northstar hires engineers remotely from anywhere in Portugal."


@pytest.mark.parametrize(("quote", "source", "areas"), [
    ("hires engineers remotely from anywhere in Portugal", 0, [["PT"]]),
    # A quote its page does not hold, or a page index out of range, states nothing.
    ("hires engineers remotely from anywhere in Spain", 0, []),
    ("hires engineers remotely from anywhere in Portugal", 1, []),
])
def test_research_keeps_a_work_option_only_where_its_own_page_holds_the_quote(monkeypatch, quote, source, areas):
    reading = employer.ResearchReading(headquarters=None, work_options=[{
        "mode": "remote", "hiring_area": ["Portugal"], "worksites": [], "attendance": None, "zone_words": None,
        "quote": quote, "source": source}])
    monkeypatch.setattr(employer, "structured_model", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(employer, "invoke_openai", lambda *_args, **_kwargs: reading)
    posting = {"title": "Engineer", "company": "Northstar", "description": ""}
    facts = employer.research_facts(posting, [{"url": "https://northstar.example/careers", "text": REMOTE_PAGE}])
    assert [claim.value.hiring_area for claim in facts.work_options.claims] == areas


@pytest.mark.parametrize(("text", "kept"), [
    ("Apply at https://jobs.lever.co/acmerobotics/abc-123.", True),
    # A shorter brand's site counts only when it links the posting's own board.
    ("Apply at https://jobs.lever.co/acmeco/abc-123.", False),
])
def test_research_keeps_a_shorter_brand_site_only_when_it_links_the_board(monkeypatch, text, kept):
    monkeypatch.setattr(exa_client, "post", lambda *_args, **_kwargs: {
        "results": [{"url": "https://acme.com/about", "text": text}]})
    sources = employer._research.__wrapped__("Acme Robotics careers", None,
                                             "https://api.lever.co/v0/postings/acmerobotics", "Acme Robotics", 0)
    assert [source["url"] for source in sources] == (["https://acme.com/about"] if kept else [])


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

