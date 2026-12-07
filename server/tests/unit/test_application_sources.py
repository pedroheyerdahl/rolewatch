import json

import pytest

from rolewatch import employer, graph
from rolewatch.boards import application, ats_lead
from rolewatch.paid_usage import replay_provider_calls


JOB_ID = "d8b8eb1d-e278-4cac-b87d-32520b7e10a8"
QUESTION = "What is your authorization to work in the United States?"


@pytest.mark.parametrize("host", ["jobs.ashbyhq.com", "jobs.lever.co", "job-boards.greenhouse.io"])
def test_only_visible_required_hiring_questions_enter_research(monkeypatch, host):
    application._application_source.cache_clear()
    path = "jobs/123" if host == "job-boards.greenhouse.io" else JOB_ID
    slug = "Example%20Careers" if host == "jobs.ashbyhq.com" else "example"
    posting = f"https://{host}/{slug}/{path}"
    board, requisition = ats_lead(posting)
    if host == "job-boards.greenhouse.io":

        def fetch_json(url, **kwargs):
            assert url == "https://boards-api.greenhouse.io/v1/boards/example/jobs/123?questions=true"
            return {"id": 123, "questions": [
                {"label": QUESTION, "required": True,
                 "fields": [{"values": [{"label": "Yes"}, {"label": "Require sponsorship"}]}]},
                {"label": "Are you currently located in France or Spain?", "required": True,
                 "fields": [{"values": [{"label": "Yes"}, {"label": "I prefer to work remotely from another country"}]}]},
                {"label": "Are you a US citizen?", "required": False},
                {"label": "What is your name?", "required": True},
            ]}

        monkeypatch.setattr(application, "fetch_json", fetch_json)
    elif host == "jobs.ashbyhq.com":
        def read(request, timeout, *, max_bytes):
            assert request.full_url == application._ASHBY_API
            assert json.loads(request.data)["variables"] == {
                "organizationHostedJobsPageName": "Example Careers", "jobPostingId": JOB_ID,
            }
            return json.dumps({"data": {"jobPosting": {"id": JOB_ID, "applicationForm": {"sections": [
                {"fieldEntries": [
                    {"field": {"title": QUESTION}, "isRequired": True},
                    {"field": {"title": "Are you a US citizen?"}, "isRequired": True, "isHidden": True},
                ]},
                {"isHidden": True, "fieldEntries": [
                    {"field": {"title": "What is your citizenship?"}, "isRequired": True},
                ]},
            ]}}}}).encode()

        monkeypatch.setattr(application, "read_response", read)
    else:
        def fetch(url, accept, **kwargs):
            assert url == f"{posting}/apply"
            fields = [
                {"text": QUESTION, "required": True, "options": [{"text": "Require sponsorship"}]},
                {"text": "Are you a US citizen?", "required": False},
                {"text": "What is your name?", "required": True},
            ]
            from html import escape
            return f'<input name="cards[abc][baseTemplate]" value="{escape(json.dumps({"fields": fields}))}">'.encode()

        monkeypatch.setattr(application, "fetch", fetch)

    source = application.application_source(posting, board, requisition)
    assert source["kind"] == "application_form"
    assert QUESTION in source["text"]
    assert "citizen" not in source["text"] and "your name" not in source["text"]
    if board["kind"] in ("lever", "greenhouse"):
        assert "Require sponsorship" in source["text"]
    if board["kind"] == "greenhouse":
        assert "I prefer to work remotely from another country" in source["text"]
    if board["kind"] == "ashby":
        assert source["url"] == f"{posting}/application"


@pytest.mark.parametrize("configured", [False, True])
def test_form_research_works_without_employer_search(monkeypatch, configured):
    posting = {"key": "lever:example", "url": f"https://jobs.lever.co/example/{JOB_ID}",
               "title": "AI engineer", "company": "Example"}
    exact_form = {"url": f"{posting['url']}/apply", "text": QUESTION, "kind": "application_form"}
    monkeypatch.setenv("EXA_API_KEY", "test-exa" if configured else "")
    monkeypatch.setattr(employer, "application_source", lambda *_: exact_form)

    def failure(*_args, **_kwargs):
        assert configured
        raise employer.exa_client.ExaError("Provider unavailable", stop=True)

    monkeypatch.setattr(employer.exa_client, "post", failure)
    assert graph.needs_research({"eligibility": {}, "result": {"outcome": "strong", "location_scope": "unknown"},
                                 "input": {"posting": posting, "profile": {"criteria": {"residence": "BR"}}}})
    sources, issue = employer.research(posting, "Brazil", need_remote=True, need_employer=False)
    assert list(sources) == [exact_form]
    assert bool(issue) == configured


def test_pre_form_recordings_do_not_read_the_live_application(monkeypatch):
    posting = f"https://jobs.lever.co/example/{JOB_ID}"
    board, requisition = ats_lead(posting)
    monkeypatch.setattr(application, "fetch", lambda *_args, **_kwargs: pytest.fail("Unexpected live read"))
    with replay_provider_calls(None, providers=("exa", "openai")):
        assert application.application_source(posting, board, requisition) is None
