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


def test_language_only_fails_with_literal_requirement_and_verified_profile(postings):
    posting = deepcopy(postings["german"])
    posting["location_scope"] = "unknown"
    posting["location"] = "Remote"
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


def model_reply(parsed):
    from types import SimpleNamespace

    sent = []
    reply = {"raw": SimpleNamespace(usage_metadata={"input_tokens": 6, "output_tokens": 2}), "parsed": parsed}
    return sent, lambda _name: SimpleNamespace(invoke=lambda messages: sent.append(messages) or reply)


def test_the_model_screens_against_the_saved_criteria_and_nothing_else(monkeypatch, postings):
    import json
    from rolewatch.criteria import SearchCriteria

    quote = "Build and own production agent orchestration"
    sent, reviewer = model_reply(dict(
        outcome="strong", reason="Central production agent ownership.", uncertainties=[],
        evidence=[{"quote": quote, "fact_ids": ["agents"]}],
        primary_work="target", central_duty=quote, matched_target="Incident response", review_question=None))
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", reviewer)
    wanted = SearchCriteria(titles=["Site Reliability Engineer"], skills=["Incident response"], avoid=["Agent runtimes"])
    profile = {**DEMO_PROFILE, "criteria": wanted.model_dump()}
    state = {"input": {"mode": "model", "posting": postings["agent"], "profile": profile},
             "profile_facts": DEMO_PROFILE["facts"]}
    card, usage = graph.evaluate(state, 0)
    assert card["outcome"] == "strong" and usage == {"model_calls": 1, "input_tokens": 6, "output_tokens": 2}
    (system, prompt), (_, payload) = sent[0]
    assert json.loads(payload)["search_criteria"] == wanted.model_dump()
    # The instructions stay generic. Any role named in them would override the criteria.
    for term in wanted.titles + wanted.skills + SearchCriteria().titles + SearchCriteria().avoid:
        assert term.casefold() not in prompt.casefold()


def test_ungrounded_model_output_raises_so_the_worker_retries(monkeypatch, postings):
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", model_reply(None)[1])
    state = {"input": {"mode": "model", "posting": postings["agent"], "profile": DEMO_PROFILE}}
    with pytest.raises(ValueError):
        graph.evaluate(state, 0)


def test_primary_work_decides_before_overlap_and_review_needs_a_question_and_evidence():
    primary = "Own the core service architecture."
    adjacent = "Lead adoption of agentic tooling."
    model = dict(outcome="plausible", reason="There is overlap with agent tooling.",
                 evidence=[{"quote": adjacent, "fact_ids": ["context"]}], uncertainties=[],
                 primary_work="target", central_duty=primary, matched_target="Agent runtimes", review_question=None)
    assess = lambda **updates: graph.grounded_model_result(model | updates, primary + "\n" + adjacent, DEMO_PROFILE["facts"], ["Agent runtimes"])

    assert assess()["outcome"] == "plausible"
    assert assess()["matched_target"] == "Agent runtimes"
    assert assess(matched_target=None)["outcome"] == "deferred"
    assert assess(matched_target="Predictive models")["outcome"] == "deferred"
    other = assess(primary_work="other")
    assert other["outcome"] == "excluded"
    assert other["evidence"] == [{"quote": primary, "fact_ids": []}]
    assert assess(primary_work="unclear")["outcome"] == "deferred"
    assert assess(primary_work="unclear", outcome="excluded")["outcome"] == "excluded"

    question = "Can you travel weekly?"
    assert assess(outcome="needs_review", review_question=question)["review_question"] == question
    assert assess(outcome="needs_review")["outcome"] == "plausible"
    assert assess(outcome="needs_review", review_question=question, evidence=[])["outcome"] == "deferred"

    with pytest.raises(ValueError, match="primary duty"):
        assess(central_duty="Own a different output.")
    with pytest.raises(ValueError, match="literal quote"):
        assess(outcome="excluded", evidence=[])
    with pytest.raises(ValueError, match="cited profile fact"):
        assess(evidence=[{"quote": adjacent, "fact_ids": []}])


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
    initial = {"input": {"mode": "model", "posting": postings["agent"], "profile": DEMO_PROFILE}}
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


@pytest.mark.parametrize(("description", "location", "expected"), [
    ("Example Robotics is a US-headquartered engineering company.", "LATAM Remote", None),
    ("Example Robotics is a US-headquartered engineering company.", "Remote", "deferred"),
    ("We build a data platform.", "LATAM Remote", "deferred"),
    ("This position is listed on behalf of a partner company. Example Robotics is a US-headquartered engineering company.",
     "LATAM Remote", "deferred"),
    ("Temos sede no Brasil. Você vai trabalhar com engenharia de dados.", "LATAM Remote", "excluded"),
    ("Você vai desenvolver pipelines de dados. Nossos benefícios incluem horário flexível. A vaga é remota.",
     "LATAM Remote", "deferred"),
    ("Example Robotics is a US-headquartered engineering company. Você vai trabalhar com engenharia de dados.",
     "LATAM Remote", None),
])
def test_strict_employer_eligibility(description, location, expected):
    from rolewatch.store import screening_posting

    profile = {"languages": ["english", "portuguese"], "criteria": {"employer_preference": "exclude-local"}}
    posting = screening_posting({"company": "Example Robotics", "location": location,
                                 "description": description, "required_languages": [], "salary": "Not disclosed"}, "BR")
    decision = facts_gate(posting, profile)
    assert (decision or {}).get("outcome") == expected


def test_portuguese_signal_is_attached_to_unverified_employer():
    profile = {"criteria": {"employer_preference": "exclude-local"}, "languages": []}
    posting = {"location": "Remote worldwide", "required_languages": [], "company": "Example",
               "description": "Você terá responsabilidade pelo desenvolvimento de pipelines e pelos requisitos dos dados."}
    decision = facts_gate(posting, profile)
    assert decision["outcome"] == "deferred"
    assert "Portuguese" in decision["reason"]


def test_remote_hiring_evidence_and_linked_employer_site_can_confirm_a_role(monkeypatch):
    from rolewatch import exa_client
    from rolewatch.store import screening_posting

    profile = {"criteria": {"employer_preference": "exclude-local"}, "languages": []}
    posting = {"company": "Example Robotics", "key": "greenhouse:example:1",
               "url": "https://job-boards.greenhouse.io/examplerobotics/jobs/1", "location": "Remote",
               "description": "Build production data pipelines. This role is fully remote across Latin America.",
               "required_languages": [], "salary": "Not disclosed"}
    p = screening_posting(posting, "BR")
    assert p["location_scope"] == "brazil"
    assert facts_gate(p, profile)["outcome"] == "deferred"

    monkeypatch.setenv("EXA_API_KEY", "fixture")
    monkeypatch.setattr(exa_client, "post", lambda *_: {"results": [
        {"url": "https://other.example.org/companies/examplerobotics", "text": "Headquarters: Portugal"},
        {"url": "https://examplerobotics.com/about", "text": "Headquarters: Chicago, Illinois, United States.\n[Careers](https://job-boards.greenhouse.io/examplerobotics/jobs/1)"},
    ]})
    assert graph.gate({"input": {"mode": "model", "posting": p, "profile": profile}}) == {}

    anonymous = {**p, "description": "Our partner is hiring a data engineer. " + p["description"]}
    assert graph.gate({"input": {"mode": "model", "posting": anonymous, "profile": profile}})["result"]["outcome"] == "deferred"


def test_employer_proof_accepts_matching_company_profile_only(monkeypatch):
    from rolewatch import exa_client
    from rolewatch.employer import verify_employer

    monkeypatch.setenv("EXA_API_KEY", "fixture")
    monkeypatch.setattr(exa_client, "post", lambda *_: {"results": [
        {"url": "https://www.linkedin.com/posts/exampletechnologies_hiring", "text": "Headquarters: Brazil"},
        {"url": "https://www.linkedin.com/company/example-services", "text": "Headquarters: Brazil"},
        {"url": "https://www.linkedin.com/company/example-technologies", "text": "# Example Technologies\n- Headquarters: Austin, Texas, United States.\nWebsite: https://exampletechnologies.com/"},
    ]})
    assert verify_employer({"company": "Example Technologies", "url": "https://exampletechnologies.com/careers/data"}) == (
        "US", "Headquarters: Austin, Texas, United States", "https://www.linkedin.com/company/example-technologies")


@pytest.mark.parametrize(("description", "ats_location", "expected"), [
    ("This job cannot be performed remote from Brazil.", "Remote", "excluded"),
    ("Our support team works remote in Brazil.", "Remote", "unknown"),
    ("This role is remote from the United States. Candidates may also work remote from Brazil.", "Remote", "brazil"),
    ("This role is fully remote across Latin America. Candidates based in Brazil are ineligible.", "Remote LATAM", "excluded"),
    ("This role is remote across Latin America, excluding Brazil.", "Remote LATAM", "excluded"),
    ("This job is onsite. Our support team works remote in Brazil.", "Remote LATAM", "excluded"),
    ("This role is remote from Brazil.", "Remote LATAM excluding Brazil", "excluded"),
])
def test_hiring_area_evidence_belongs_to_this_opening(description, ats_location, expected):
    from rolewatch.store import screening_posting
    assert screening_posting({"location": ats_location, "description": description}, "BR")["location_scope"] == expected


@pytest.mark.parametrize(("description", "country"), [
    ("Our headquarters are in the United States.", "US"),
    ("Our headquarters are in San Francisco and offices in Brazil.", None),
    ("Headquartered in São Paulo, with customers in the United States.", "BR"),
    ("Headquartered in an undisclosed location, with customers in the United States.", None),
    ("Headquarters: Toronto, CA.", None),
])
def test_headquarters_uses_the_address_in_the_employer_statement(description, country):
    from rolewatch.collector import employer_headquarters
    assert employer_headquarters(description, "Example")[0] == country


def test_an_unrelated_same_name_domain_cannot_verify_an_employer(monkeypatch):
    from rolewatch import exa_client
    from rolewatch.employer import verify_employer
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    monkeypatch.setattr(exa_client, "post", lambda *_: {"results": [
        {"url": "https://examplebound.co.uk/about", "text": "Headquarters: United Kingdom."},
    ]})
    assert verify_employer({"company": "Examplebound", "url": "https://examplebound.com.br/jobs/data"}) is None


def test_an_employer_lookup_miss_expires_and_provider_errors_defer(monkeypatch):
    from rolewatch import employer, exa_client
    from unittest.mock import Mock
    from rolewatch.store import screening_posting

    monkeypatch.setenv("EXA_API_KEY", "fixture")
    clock = Mock(return_value=0)
    monkeypatch.setattr(employer, "time", clock, raising=False)
    response = Mock(side_effect=[exa_client.ExaError("Exa returned HTTP 429.", stop=True), {"results": [
        {"url": "https://exampleevidence.com/about", "text": "Our headquarters are in the United States."},
    ]}])
    monkeypatch.setattr(exa_client, "post", response)
    posting = screening_posting({"company": "Exampleevidence", "url": "https://exampleevidence.com/jobs/data",
                                 "description": "Build data pipelines.", "location": "Remote Brazil",
                                 "salary": "Not disclosed", "required_languages": []}, "BR")
    profile = {"criteria": {"employer_preference": "exclude-local"}, "languages": []}
    state = {"input": {"mode": "model", "posting": posting, "profile": profile}}
    first = graph.gate(state)["result"]
    assert first["outcome"] == "deferred" and first["employer_retry"]
    assert graph.gate(state)["result"]["outcome"] == "deferred"
    assert response.call_count == 1
    clock.return_value = 86401
    assert graph.gate(state) == {}
