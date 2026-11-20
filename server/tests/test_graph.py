from copy import deepcopy

import pytest

from rolewatch.demo import DEMO_PROFILE, DEMO_SOURCES, demo_postings
from rolewatch import graph
from rolewatch.graph import facts_gate, validated
from rolewatch.retrieval import local_embedding


@pytest.fixture
def postings():
    return {posting["key"]: posting for posting in demo_postings(DEMO_SOURCES[0])}


def test_confirmed_foreign_location_and_low_annual_pay_are_excluded(postings):
    assert facts_gate(postings["german"], DEMO_PROFILE)["outcome"] == "excluded"
    assert facts_gate(postings["lowpay"], DEMO_PROFILE)["outcome"] == "excluded"


def test_missing_eligibility_and_pay_preserve_candidate(postings):
    assert facts_gate(postings["ambiguous"], DEMO_PROFILE) is None
    assert facts_gate(postings["data"], DEMO_PROFILE) is None
    assert facts_gate(postings["modest"], DEMO_PROFILE) is None


def test_primary_sre_craft_fails_before_the_model_even_on_an_ai_team(postings):
    required = "Extensive experience in site reliability, infrastructure or platform engineering."
    posting = {**postings["agent"], "title": "Staff Site Reliability Engineer - Dev Platform",
               "description": "Own the reliability of the AI Gateway and agent runtime.\n"
                              "Set the SLOs and own the error budgets.\n" + required}
    decision = facts_gate(posting, DEMO_PROFILE)
    assert decision["outcome"] == "excluded"
    assert decision["evidence"][0]["quote"] == required
    assert facts_gate({**posting, "title": "Staff Applied AI Engineer"}, DEMO_PROFILE) is None
    assert facts_gate({**posting, "description": "Build LLM agents for the SRE team."}, DEMO_PROFILE) is None


def test_explicit_primary_presales_focus_fails_but_customer_delivery_survives(postings):
    posting = {**postings["agent"], "description": "This role primarily focuses on supporting presales.\n"
                                                  "Build MCP tools and agentic workflows."}
    assert facts_gate(posting, DEMO_PROFILE)["outcome"] == "excluded"
    delivery = {**posting, "description": "Build MCP tools and agentic workflows.\nOccasionally support presales."}
    assert facts_gate(delivery, DEMO_PROFILE) is None


def test_language_only_fails_with_literal_requirement_and_verified_profile(postings):
    posting = deepcopy(postings["german"])
    posting["location_scope"] = "unknown"
    assert facts_gate(posting, DEMO_PROFILE)["outcome"] == "excluded"
    assert facts_gate(posting, {**DEMO_PROFILE, "languages": []})["outcome"] == "needs_review"
    assert facts_gate(posting, {**DEMO_PROFILE, "languages": ["german"]}) is None


def test_fabricated_quote_and_profile_anchor_are_rejected():
    good = dict(outcome="strong", reason="Central production retrieval ownership.",
                evidence=[{"quote": "Own production retrieval", "fact_ids": ["context"]}], uncertainties=[])
    assert validated(good, "Own production retrieval", DEMO_PROFILE["facts"])["outcome"] == "strong"
    with pytest.raises(ValueError, match="outside"):
        validated(good, "Own marketing campaigns", DEMO_PROFILE["facts"])
    with pytest.raises(ValueError, match="outside"):
        validated(good, "Own production retrieval", [{"id": "other"}])


def test_key_free_embeddings_are_reproducible_and_distinct():
    assert local_embedding("RAG and evaluation") == local_embedding("rag and evaluation")
    assert local_embedding("finance") != local_embedding("agent evaluation")
    assert len(local_embedding("RAG")) == 256


def test_ungrounded_output_is_a_screening_error_in_both_passes(monkeypatch, postings):
    from types import SimpleNamespace

    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", lambda _: SimpleNamespace(invoke=lambda _: {
        "raw": SimpleNamespace(usage_metadata={"input_tokens": 6, "output_tokens": 2}),
        "parsed": None,
    }))
    state = {"input": {"mode": "model", "posting": postings["agent"], "profile": DEMO_PROFILE}}
    failed, usage = graph.evaluate(state, 0)
    assert failed["outcome"] == "error" and usage["model_calls"] == 1
    result = graph.verify({**state, "first": {"outcome": "strong"}, **usage})
    assert result["result"]["outcome"] == "error" and result["model_calls"] == 2
    assert "review_question" not in result


def test_review_requires_target_work_a_question_and_profile_evidence():
    quote = "Own production retrieval"
    model = dict(outcome="needs_review", reason="The reason for the assessment.",
                 evidence=[{"quote": quote, "fact_ids": ["context"]}], uncertainties=[],
                 dominant_work="outside", work_family="production_ai", central_duty=quote,
                 review_question="Can you travel weekly?",
                 review_basis="mandatory_candidate_fact")
    assess = lambda **updates: graph.grounded_model_result(model | updates, quote, DEMO_PROFILE["facts"])

    assert assess()["outcome"] == "excluded"
    assert assess(dominant_work="unclear")["outcome"] == "deferred"
    assert assess(dominant_work="target", review_question=None)["outcome"] == "plausible"
    assert assess(dominant_work="target", evidence=[])["outcome"] == "deferred"
    assert assess(dominant_work="target")["review_question"] == model["review_question"]
    tenure = assess(dominant_work="target", review_question="Do you have two years of RAG experience?", review_basis="tenure")
    assert tenure["outcome"] == "plausible" and "review_question" not in tenure and tenure["uncertainties"]
    with pytest.raises(ValueError, match="literal quote"):
        assess(evidence=[])


@pytest.mark.parametrize("family", ["reliability_operations", "business_product", "other"])
def test_overlap_cannot_override_an_out_of_scope_primary_deliverable(family):
    primary = "Own the core service architecture."
    adjacent = "Lead adoption of agentic tooling."
    proposal = dict(outcome="plausible", reason="There is overlap with agent tooling.",
                    dominant_work="target", work_family=family, central_duty=primary,
                    evidence=[{"quote": adjacent, "fact_ids": ["context"]}], uncertainties=[],
                    review_question=None, review_basis="none")
    card = graph.grounded_model_result(proposal, primary + "\n" + adjacent, DEMO_PROFILE["facts"])
    assert card["outcome"] == "excluded"
    assert card["evidence"][0]["quote"] == primary
    assert not card["evidence"][0]["fact_ids"]


def test_match_requires_grounded_primary_deliverable_distinct_from_title():
    primary = "Build and own the agent execution platform."
    proposal = dict(outcome="plausible", reason="The primary platform overlaps with agent tooling.",
                    dominant_work="target", work_family="production_ai", central_duty=primary,
                    evidence=[{"quote": primary, "fact_ids": ["context"]}], uncertainties=[],
                    review_question=None, review_basis="none")
    assert graph.grounded_model_result(proposal, primary, DEMO_PROFILE["facts"])["outcome"] == "plausible"
    assert graph.grounded_model_result(proposal | {"work_family": "unclear"}, primary,
                                       DEMO_PROFILE["facts"])["outcome"] == "deferred"
    with pytest.raises(ValueError, match="primary duty"):
        graph.grounded_model_result(proposal | {"central_duty": "Own a different output."}, primary,
                                    DEMO_PROFILE["facts"])


def test_first_pass_review_goes_to_verifier_before_human(monkeypatch, postings):
    from contextlib import nullcontext
    from langgraph.checkpoint.memory import InMemorySaver

    question = "Can you travel weekly?"
    first = graph.result("needs_review", question) | {"review_question": question}
    monkeypatch.setattr(graph, "db", nullcontext)
    monkeypatch.setattr(graph, "retrieve", lambda *_: DEMO_PROFILE["facts"][:1])
    calls = []

    def evaluate(state, stage):
        if stage == 1:
            assert state["profile_facts"] == DEMO_PROFILE["facts"]
        calls.append(stage)
        return (first if stage == 0 else second), {}

    monkeypatch.setattr(graph, "evaluate", evaluate)
    workflow = graph.build_graph(InMemorySaver())
    initial = {"input": {"mode": "model", "posting": postings["agent"], "profile": DEMO_PROFILE, "namespace": "test"}}
    second = graph.result("plausible", "The central work fits.")
    reviewed = workflow.invoke(initial, {"configurable": {"thread_id": "agrees"}})
    assert calls == [0, 1]
    assert reviewed["result"]["outcome"] == "plausible"
    assert "__interrupt__" not in reviewed

    second = first
    reviewed = workflow.invoke(initial, {"configurable": {"thread_id": "needs-review"}})
    assert calls == [0, 1, 0, 1]
    assert reviewed["__interrupt__"][0].value["question"] == question

    second = graph.result("excluded", "Independent reader found unrelated central work.")
    held = workflow.invoke(initial, {"configurable": {"thread_id": "disagrees"}})
    assert calls == [0, 1, 0, 1, 0, 1]
    assert held["result"]["outcome"] == "deferred"
    assert "__interrupt__" not in held
