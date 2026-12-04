"""Opt-in replay against the configured screening model."""
import os

import pytest
from langgraph.checkpoint.memory import MemorySaver

from rolewatch.graph import build_graph
from tests.screening_cases import DEMO_PROFILE, screening_postings


pytestmark = pytest.mark.skipif(os.getenv("ROLEWATCH_TEST_LIVE_MODEL") != "1",
                                reason="set ROLEWATCH_TEST_LIVE_MODEL=1 to make paid model calls")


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
        "location": "San Francisco, United States", "workplace": mode, "salary": "Not disclosed",
        "description": "Build production agent orchestration, context retrieval and tool execution. " + description,
    }
    graph = build_graph(MemorySaver())
    output = graph.invoke({"input": {"posting": posting, "profile": DEMO_PROFILE}},
                          {"configurable": {"thread_id": case}})
    result = output["result"]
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
    output = build_graph(MemorySaver()).invoke({"input": {"posting": posting, "profile": profile}},
                                             {"configurable": {"thread_id": "mid-level-replay"}})
    result = output["result"]
    assert result["outcome"] in ("strong", "plausible"), result
    assert result["role_level"]["level"] == "mid", result
    assert result["role_level"]["quote"] in posting["description"]
