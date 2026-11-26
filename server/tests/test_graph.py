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
        primary_work="target", central_duty=quote, review_question=None))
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
                 primary_work="target", central_duty=primary, review_question=None)
    assess = lambda **updates: graph.grounded_model_result(model | updates, primary + "\n" + adjacent, DEMO_PROFILE["facts"])

    assert assess()["outcome"] == "plausible"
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


def test_portuguese_description_is_excluded_before_model_screening(monkeypatch, postings):
    description = (
        "Você vai desenvolver e manter pipelines de dados para apoiar as áreas de negócio. "
        "Buscamos uma pessoa com experiência na construção de soluções escaláveis e na definição "
        "de boas práticas de engenharia. Participe das decisões de arquitetura e colabore com outras equipes."
    )
    posting = {**postings["data"], "description": description, "title": "Senior Data Engineer"}
    monkeypatch.setattr(graph, "evaluate", lambda *_: pytest.fail("Portuguese postings must bypass fit assessment"))
    output = graph.build_graph(None).invoke({
        "input": {"posting": posting, "profile": DEMO_PROFILE, "mode": "model"},
    })
    assert output["result"]["outcome"] == "excluded"
    assert output["result"]["reason"] == "The job description is in Portuguese."
    assert output["result"]["evidence"][0]["quote"] in description


@pytest.mark.parametrize("description", [
    "Design and maintain our data platform. You will build reliable pipelines, review "
    "architecture proposals, and work with international teams. Portuguese fluency is a plus.",
    "Desarrollarás y mantendrás sistemas de datos fiables. Colaborarás con el equipo de ingeniería "
    "para definir la arquitectura, mejorar el rendimiento y resolver problemas de producción.",
    "Engenharia de dados",
    "",
])
def test_posting_language_requires_confident_portuguese_body(postings, description):
    posting = {**postings["data"], "description": description, "title": "Engenheiro de Dados"}
    assert facts_gate(posting, DEMO_PROFILE) is None
