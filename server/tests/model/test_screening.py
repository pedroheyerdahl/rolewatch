"""Opt-in replay against the configured screening model."""
import os

import pytest

from rolewatch.graph import build_graph
from rolewatch.evals.posting_facts_sample import posting_board_facts
from tests.screening_cases import DEMO_PROFILE, screening_postings


def screened(posting, profile, kind="web", payload=None):
    posting = {**posting, "board_facts": posting_board_facts(kind, payload or {}, posting)}
    return build_graph().invoke({"input": {"posting": posting, "profile": profile}})["result"]


pytestmark = pytest.mark.skipif(os.getenv("ROLEWATCH_TEST_LIVE_MODEL") != "1",
                                reason="set ROLEWATCH_TEST_LIVE_MODEL=1 to make paid model calls")


@pytest.mark.parametrize(("locations", "terms", "arrangements", "expected"), [
    ("United States", "We are a globally distributed, remote-friendly company.", [], "excluded"),
    ("Canada | Brazil", "", ["remote"], "eligible"),
    ("Canada | Remote", "", ["remote"], "unknown"),
    ("Canada", "For this opening, we hire remotely from anywhere in Latin America.", ["remote"], "eligible"),
    ("Canada", "We also offer this same opening as a hybrid role in São Paulo, Brazil.", [], "eligible"),
])
def test_remote_board_locations_are_screened_as_a_complete_scope(monkeypatch, locations, terms, arrangements, expected):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    posting = {**screening_postings()[0], "key": "web:fixture-engineer", "salary": "Not disclosed",
               "url": "https://example.test/fixture/engineer",
               "description": f"Build and operate production agent orchestration and tool execution. {terms}"}
    first, *others = locations.split(" | ")
    payload = {"location": first, "secondaryLocations": [{"location": place} for place in others],
               "workplaceType": "remote"}
    profile = {**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "work_arrangements": arrangements}}
    result = screened(posting, profile, "ashby", payload)
    assert result["location_scope"] == expected, result


@pytest.mark.parametrize(("case", "title", "description", "mode", "expected"), [
    ("listed_city", "Senior Agent Systems Engineer", "", None, "excluded"),
    ("title_remote", "Senior Agent Systems Engineer (Remote)", "", None, "excluded"),
    ("remote_area_unknown", "Senior Agent Systems Engineer",
     "This role is fully remote. You will have teammates spread across five countries.", "remote", "unknown"),
    ("remote_us_only", "Senior Agent Systems Engineer",
     "This role is fully remote within the United States.", "remote", "excluded"),
    ("remote_worldwide", "Senior Agent Systems Engineer",
     "This opening is fully remote and we hire worldwide.", "remote", "eligible"),
    ("hybrid_cities_only", "Senior Agent Systems Engineer",
     "Location: Belgrade Serbia or Lisboa/Porto/Braga, Portugal. Working Model: Hybrid with three office days.",
     "remote", "excluded"),
])
def test_location_screening_replay(monkeypatch, case, title, description, mode, expected):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    posting = {
        "key": case, "title": title, "company": "Example Systems", "url": "https://example.test/job",
        "salary": "Not disclosed",
        "description": "Build production agent orchestration, context retrieval and tool execution. " + description,
    }
    payload = {"categories": {"location": "San Francisco, United States"}, **({"workplaceType": mode} if mode else {})}
    result = screened(posting, DEMO_PROFILE, "lever", payload)
    assert result["location_scope"] == expected, result
    assert (result["outcome"] == "excluded") == (expected == "excluded"), result
    if case in ("listed_city", "title_remote"):
        assert any("San Francisco" in place for place in result["work_location"]["places"]), result
    if case == "title_remote":
        assert result["work_location"]["arrangement"] == "remote", result
    if case == "remote_area_unknown":
        assert result["work_location"]["arrangement"] == "remote"
        assert result["work_location"]["places"] == []
    if case == "hybrid_cities_only":
        assert result["work_location"]["arrangement"] == "hybrid", result
        places = result["work_location"]["places"]
        assert any("Porto" in place for place in places), result
        assert {place.casefold() for place in places}.isdisjoint({"portugal", "serbia"}), result


def test_known_level_outside_the_target_stays_eligible_for_the_inbox(monkeypatch):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    posting = {**screening_postings()[0], "title": "AI Engineer",
               "description": "This is a mid-level individual contributor role. "
                              "Build production agent orchestration and tool execution. "
                              "We hire worldwide, including Brazil. Annual base salary is USD 190000."}
    profile = {**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "target_levels": ["senior"]}}
    result = screened(posting, profile)
    assert result["outcome"] in ("strong", "plausible"), result
    assert result["role_level"]["level"] == "mid", result
    assert result["role_level"]["quote"] in posting["description"]


@pytest.mark.parametrize((
    "title", "duties", "requirements", "expected_outcomes", "expected_fit", "profile_fact",
), [
    pytest.param(
        "Principal Product Scientist, Safety",
        "We build AI agents that take drug-development work from intake through expert review.\n"
        "You'll decide what our safety agents should do next and what a trustworthy result looks like.\n"
        "Work with engineering to map how safety teams operate and break their workflows into agent tasks.\n"
        "Design the evaluations with specialists and decide when each agent is ready for customers.\n"
        "Take customer workshops through rollout and turn repeated requests into standard workflows.\n"
        "Set the safety area's roadmap, priorities, and standard for release quality.",
        "You must have eight years in drug safety at a pharma, CRO or safety technology company "
        "and working knowledge of safety regulations.",
        ("excluded",), {"primary_work": "other"}, None, id="domain-ownership-with-overlapping-evals",
    ),
    pytest.param(
        "Senior AI Engineer, Safety",
        "Build and operate the agent evaluation harness, rollout gates, and trace tooling used by safety teams.",
        "Eight years of professional software engineering experience is required. Pharma experience is helpful.",
        ("strong", "plausible"), {"primary_work": "target"}, None, id="transferable-engineering-across-titles-and-industries",
    ),
    pytest.param(
        "Senior Cloud Data Engineer",
        "Own cloud data pipelines and develop Python automations and APIs to support ingestion and delivery. "
        "Maintain the company's existing Northstar Java backend services.",
        "Requirements: hands-on experience maintaining production Java backend services. "
        "Travel to the Example Safety company retreat twice a year is mandatory.",
        ("needs_review",), {"primary_work": "target", "requirements_fit": "unknown"}, None,
        id="related-work-with-unverified-required-tools",
    ),
    pytest.param(
        "Senior AI Engineer, Safety",
        "Build and operate the production evaluation infrastructure and agent rollout gates.",
        "Experience operating production ML systems in a regulated clinical setting is mandatory.",
        ("excluded",), {"primary_work": "target", "requirements_fit": "conflict"},
        "I have never worked in a regulated clinical setting or shipped clinical software.",
        id="relevant-role-with-confirmed-domain-conflict",
    ),
])
def test_screening_prioritizes_primary_ownership_over_tools_and_industry(
        monkeypatch, title, duties, requirements, expected_outcomes, expected_fit, profile_fact):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    posting = {
        **screening_postings()[0], "title": title, "company": "Example Safety",
        "description": f"{duties}\n{requirements}\nWe hire worldwide, including Brazil. Annual base salary USD 190000.",
    }
    profile = {
        **DEMO_PROFILE,
        "criteria": {**DEMO_PROFILE["criteria"], "skills": [
            "Build and own production data systems",
            "Own applied agent orchestration, retrieval, or evaluation",
        ]},
        "work_history": [
            {"id": "application-developer", "title": "Application Developer", "period": "2015-01 - 2020-01",
             "responsibilities": ["Designed, deployed, and maintained software services and APIs."]},
            {"id": "data-platform-lead", "title": "Data Platform Lead", "period": "2020-01 - 2026-01",
             "responsibilities": ["Built and operated production software for agent workflows and evaluation."]},
        ],
    }
    if profile_fact:
        profile["facts"] = [*profile["facts"], {"id": "additional-experience", "text": profile_fact}]
    result = screened(posting, profile)
    assert result["outcome"] in expected_outcomes, result
    assert {field: result[field] for field in expected_fit} == expected_fit, result
    assert result["central_duty"] in duties, result
    if result["primary_work"] == "other":
        assert any(item["quote"] == result["central_duty"] for item in result["evidence"]), result
    if result["outcome"] == "needs_review":
        question = result["profile_question"]
        assert question["quote"] in posting["description"], result
        assert "production Java backend services" in question["quote"], result
        experience = question["experience"].casefold()
        assert all(word in experience for word in ("production", "java", "backend")), result
        assert all(word not in experience for word in ("northstar", "example safety", "travel", "retreat")), result
    if profile_fact:
        assert any(evidence["quote"] in requirements and "additional-experience" in evidence["fact_ids"]
                   for evidence in result["evidence"]), result
