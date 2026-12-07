import json
from contextlib import nullcontext
from unittest.mock import MagicMock, Mock

import pytest

from rolewatch import discovery, discovery_leads, graph, paid_usage, preferred, worker
from rolewatch.criteria import criteria_from
from rolewatch.web_postings import LivePage


URL = "https://acme.com/jobs/42"
WORK = {"titles": ["Data Engineer"], "skills": ["Build data pipelines"], "avoid": ["Support sales"]}


@pytest.fixture
def profile():
    return {
        "criteria": {
            **WORK,
            "avoid_required_duties": ["on-call"], "target_levels": ["senior"],
            "preferred_employers": ["Acme"], "residence": "BR", "authorized": ["CA"],
            "employer_locations": ["CA", "EUROPE"], "employment_types": ["contract"],
            "work_arrangements": ["remote"], "excluded_posting_languages": ["de"],
            "exclude_local_payroll": True, "salary_minimum": 100_000, "salary_target": 140_000,
            "pay_currency": "USD", "pay_period": "monthly",
        },
        "languages": ["Português (native)"], "missing_skills": ["Kubernetes"],
    }


@pytest.fixture
def capture_payload():
    class PayloadCaptured(BaseException):
        """Stop at the provider boundary, outside production error handling."""

    def capture(action, step, expected):
        actual = None

        def intercept(provider, actual_step, request, _maximum, _live_call):
            nonlocal actual
            actual = (provider, actual_step, request["payload"])
            raise PayloadCaptured

        with paid_usage.replay_provider_calls(intercept, providers={"openai", "exa"}):
            with pytest.raises(PayloadCaptured):
                action()
        assert actual == ("openai", step, json.dumps(expected, ensure_ascii=False))

    return capture


@pytest.fixture
def stub_db(monkeypatch, profile):
    def stub(module):
        conn = Mock()
        conn.execute.return_value = cursor = MagicMock()
        cursor.fetchall.return_value = []
        cursor.fetchone.return_value = None
        monkeypatch.setattr(module, "db", lambda: nullcontext(conn))
        monkeypatch.setattr(module, "check_run_cancelled", Mock())
        monkeypatch.setattr(module, "profile_data", lambda _: profile)
        return cursor

    return stub


def test_title_triage_payload(stub_db, monkeypatch, capture_payload):
    stub_db(worker).fetchall.return_value = [
        {"id": "board", "url": URL, "kind": "workday", "title_triage": None}
    ]

    def collect_boards(checks, *_args, **_kwargs):
        checks[0][1]["skip_titles"](["Data Engineer"])

    monkeypatch.setattr(worker, "collect_boards", collect_boards)
    capture_payload(lambda: worker.source_run({"id": "run"}), "title_triage",
                    {"search_brief": WORK, "titles": {0: "Data Engineer"}})


def test_preferred_search_payload(stub_db, monkeypatch, capture_payload):
    stub_db(preferred)
    monkeypatch.setattr(preferred, "lead_suppression", lambda *_: False)
    monkeypatch.setattr(preferred, "reserve_preferred_discovery", lambda *_: True)
    hit = {"url": URL, "title": "Data Engineer"}
    monkeypatch.setattr(preferred.exa, "search", lambda *_args, **_kwargs: [hit])
    capture_payload(lambda: preferred.search_companies({"id": "run"}), "preferred_selection",
                    {"company": "Acme", "search_brief": WORK, "results": [{"id": 1, **hit}]})


def test_discovery_planner_payload(stub_db, monkeypatch, capture_payload):
    stub_db(discovery)
    monkeypatch.setattr(discovery_leads, "remaining_inspections", lambda *_: 4)
    capture_payload(lambda: discovery.run_search_agent("run"), "discovery_planner", {
        "brief": {
            **WORK, "avoid_required_duties": ["on-call"], "target_levels": ["senior"],
            "employer_locations": ["Canada", "Europe"], "employment_types": ["contract"],
            "excluded_posting_languages": ["de"], "exclude_local_payroll": True,
            "work_arrangements": ["remote"], "residence_country": "Brazil",
        },
        "searches_left": discovery.DISCOVERY_MAX_SEARCHES, "inspections_left": 4,
        "jobgether_lookups_left": discovery.DISCOVERY_MAX_JOBGETHER_LOOKUPS,
        "jobgether_offers": [], "previous_searches": [], "lead_states": [], "leads": [],
    })


@pytest.mark.parametrize("company", [None, "Acme"])
def test_page_reader_payload(company, stub_db, monkeypatch, profile, capture_payload):
    stub_db(discovery_leads)
    monkeypatch.setattr(discovery_leads.screening_runs, "save_run_step", Mock())
    text = "Build data pipelines."
    monkeypatch.setattr(discovery_leads, "_read_web_pages", lambda *_: ({URL: LivePage(URL, text, "Data Engineer")}, None))
    step = {"payload": {"company": company} if company else {}}
    brief = {**WORK, "residence": "BR"}
    if company:
        brief["preferred_employer"] = company
    capture_payload(lambda: discovery_leads._verify_web_leads(
        "run", criteria_from(profile), [{"url": URL, "query": "search"}], None, 1, None,
        step, [], None, preferred=bool(company),
    ), "page_reader", {"brief": brief, "pages": [{"url": URL, "text": text, "title": "Data Engineer", "links": []}]})


def test_screening_payload(profile, capture_payload):
    posting = {"url": URL, "title": "Data Engineer", "company": "Acme", "description": "Build data pipelines."}
    capture_payload(lambda: graph.evaluate({"input": {"posting": posting, "profile": profile}, "profile_facts": []}),
                    "screening_assessment", {
        "title": "Data Engineer", "company": "Acme", "workplace": None, "advertised_location": None,
        "published_pay": None, "advertised_employment": None,
        "search_criteria": {
            **WORK, "avoid_required_duties": ["on-call"], "residence": "BR", "authorized": ["CA"],
            "employer_locations": ["CA", "EUROPE"], "employment_types": ["contract"], "work_arrangements": ["remote"],
            "excluded_posting_languages": ["de"], "exclude_local_payroll": True,
            "salary_minimum": 100_000, "salary_target": 140_000, "pay_currency": "USD",
        },
        "work_arrangements": ["remote"], "residence_country": "Brazil",
        "candidate_languages": ["Português (native)"], "candidate_missing_skills": ["Kubernetes"],
        "requirement_checks": graph.REQUIREMENT_RULES,
        "sources": [{"url": URL, "advertised_location": None, "workplace": None,
                     "text": "Build data pipelines.\nData Engineer"}],
        "profile_facts": [], "work_history": [], "education": [], "certifications": [],
    })
