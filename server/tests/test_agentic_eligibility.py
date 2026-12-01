import pytest

from rolewatch.graph import Eligibility, eligibility_result, result


def assessment(remote="eligible", remote_quote="Remote within Brazil", country=None, country_quote=None):
    return Eligibility.model_validate({
        "remote": {"status": remote, "quote": remote_quote, "source": 0 if remote_quote else None},
        "employer": {"country": country, "quote": country_quote, "source": 0 if country_quote else None},
    })


def test_unknown_employer_is_deferred_and_portuguese_alone_does_not_exclude():
    card = result("strong", "Owns the production data platform.")
    sources = [{"url": "https://jobs.example.com/a",
                "text": "Remote within Brazil\nConstrua pipelines. Our headquarters are in Canada."}]
    criteria = {"residence": "BR", "employer_preference": "exclude-local"}
    assert eligibility_result(card, assessment(), criteria, sources)["outcome"] == "deferred"
    proven = assessment(country="CA", country_quote="Our headquarters are in Canada.")
    assert eligibility_result(card, proven, criteria, sources)["outcome"] == "strong"
    invented = assessment(country="BR", country_quote="This company is based in Brazil.")
    with pytest.raises(ValueError, match="evidence"):
        eligibility_result(card, invented, criteria, sources)


def test_no_positive_remote_scope_can_enter_the_inbox():
    card = result("plausible", "Owns the production data platform.")
    criteria = {"residence": "BR", "employer_preference": "any"}
    sources = [{"url": "https://jobs.example.com/a", "text": "U.S. only"}]
    unknown = assessment(remote="unknown", remote_quote=None)
    denied = assessment(remote="excluded", remote_quote="U.S. only")
    assert eligibility_result(card, unknown, criteria, sources)["outcome"] == "deferred"
    assert eligibility_result(card, denied, criteria, sources)["outcome"] == "excluded"


def test_confirmed_eligibility_asks_applicant_only_the_required_question(monkeypatch):
    from contextlib import nullcontext
    from langgraph.checkpoint.memory import MemorySaver
    from rolewatch import graph
    from rolewatch.demo import DEMO_PROFILE, DEMO_SOURCES, demo_postings

    question = "Can you attend quarterly onsite meetings?"
    posting = demo_postings(DEMO_SOURCES[0])[0]
    proof = assessment(remote_quote=posting["location"])
    card = result("needs_review", question) | {"review_question": question}
    monkeypatch.setattr(graph, "db", nullcontext)
    monkeypatch.setattr(graph, "retrieve", lambda *_: [])
    monkeypatch.setattr(graph, "evaluate", lambda _: {
        "assessment": card, "eligibility": proof.model_dump(), "model_calls": 1,
    })
    monkeypatch.setattr(graph, "research", lambda *_a, **_k: pytest.fail("Eligibility is already established"))
    workflow = graph.build_graph(MemorySaver())
    output = workflow.invoke({"input": {"posting": posting, "profile": DEMO_PROFILE, "mode": "model"}},
                             {"configurable": {"thread_id": "review"}})
    assert output["model_calls"] == 1
    assert output["__interrupt__"][0].value["question"] == question


def test_only_missing_eligibility_is_researched_and_retains_original_remote_proof(monkeypatch):
    from contextlib import nullcontext
    from langgraph.checkpoint.memory import MemorySaver
    from rolewatch import graph
    from rolewatch.demo import DEMO_PROFILE, DEMO_SOURCES, demo_postings

    monkeypatch.setenv("EXA_API_KEY", "stub")
    monkeypatch.setenv("ROLEWATCH_MODEL", "stub")
    posting = demo_postings(DEMO_SOURCES[0])[0]
    profile = {**DEMO_PROFILE, "criteria": {"employer_preference": "exclude-local"}}
    remote = "Worldwide remote"
    address = "Our headquarters are in Canada."
    url = "https://northstarai.com/about"
    calls = []

    def research(_posting, _residence, **missing):
        calls.append(missing)
        return ({"url": url, "text": address},)

    monkeypatch.setattr(graph, "db", nullcontext)
    monkeypatch.setattr(graph, "retrieve", lambda *_: [])
    monkeypatch.setattr(graph, "evaluate", lambda _: {
        "assessment": result("strong", "Owns production agent systems."),
        "eligibility": assessment(remote_quote=remote).model_dump(), "model_calls": 1,
    })
    monkeypatch.setattr(graph, "research", research)
    monkeypatch.setattr(graph, "reviewer", lambda *_: object())
    monkeypatch.setattr(graph, "invoke", lambda *_: ({
        "remote": {"status": "unknown", "quote": None, "source": None},
        "employer": {"country": "CA", "quote": address, "source": 1},
    }, {"model_calls": 1}))

    workflow = graph.build_graph(MemorySaver())
    output = workflow.invoke({"input": {"posting": posting, "profile": profile, "mode": "model"}},
                             {"configurable": {"thread_id": "eligible"}})
    assert calls == [{"need_remote": False, "need_employer": True, "employer_name": None}]
    assert output["result"]["outcome"] == "strong"
    assert output["result"]["employer_evidence"]["source_url"] == url
    assert output["result"]["remote_evidence"]["quote"] == remote
    assert output["model_calls"] == 2
