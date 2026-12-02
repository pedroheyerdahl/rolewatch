import pytest

from rolewatch.graph import Eligibility, eligibility_result, result


def assessment(remote="eligible", remote_quote="Remote within Brazil", country=None, country_quote=None):
    return Eligibility.model_validate({
        "remote": {"status": remote, "quote": remote_quote, "source": 0 if remote_quote else None},
        "employer": {"country": country, "quote": country_quote, "source": 0 if country_quote else None},
    })


def test_unknown_employer_is_kept_and_portuguese_alone_does_not_exclude():
    card = result("strong", "Owns the production data platform.")
    sources = [{"url": "https://jobs.example.com/a",
                "text": "Remote within Brazil\nConstrua pipelines. Our headquarters are in Canada."}]
    criteria = {"residence": "BR", "employer_location_mode": "exclude", "employer_locations": ["BR"]}
    kept = eligibility_result(card, assessment(), criteria, sources)
    assert kept["outcome"] == "strong" and kept["reason"] == card["reason"]
    assert kept["uncertainties"] == ["The hiring employer’s home country is unconfirmed."]
    proven = assessment(country="CA", country_quote="Our headquarters are in Canada.")
    assert eligibility_result(card, proven, criteria, sources)["outcome"] == "strong"
    local = assessment(country="BR", country_quote="Our headquarters are in Brazil.")
    local_sources = [{**sources[0], "text": sources[0]["text"].replace("Canada", "Brazil")}]
    assert eligibility_result(card, local, criteria, local_sources)["outcome"] == "excluded"
    invented = assessment(country="BR", country_quote="This company is based in Brazil.")
    unsupported = eligibility_result(card, invented, criteria, sources)
    assert unsupported["outcome"] == "strong" and "employer_hq_country" not in unsupported
    assert unsupported["uncertainties"] == kept["uncertainties"]


def test_unknown_remote_scope_is_kept_and_confirmed_conflict_is_excluded():
    card = result("plausible", "Owns the production data platform.")
    criteria = {"residence": "BR"}
    sources = [{"url": "https://jobs.example.com/a", "text": "U.S. only"}]
    unknown = assessment(remote="unknown", remote_quote=None)
    denied = assessment(remote="excluded", remote_quote="U.S. only")
    kept = eligibility_result(card, unknown, criteria, sources)
    assert kept["outcome"] == "plausible" and kept["location_scope"] == "unknown"
    assert kept["uncertainties"] == ["Remote eligibility from your country of residence is unconfirmed."]
    assert eligibility_result(card, denied, criteria, sources)["outcome"] == "excluded"
    unsupported = denied.model_copy(update={"remote": denied.remote.model_copy(update={"quote": "Invented"})})
    assert eligibility_result(card, unsupported, criteria, sources) == kept


def test_model_can_ground_remote_eligibility_in_local_wording():
    from rolewatch.graph import posting_sources

    quote = "For this opening, you can do the job from your home in Pelotas."
    posting = {"url": "https://jobs.example.com/a", "location_evidence": "India - Bengaluru", "description": quote}
    decision = eligibility_result(result("strong", "Owns the production data platform."),
                                  assessment(remote_quote=quote),
                                  {"residence": "BR", "employer_preference": "any"}, posting_sources(posting))
    assert decision["outcome"] == "strong" and decision["location_scope"] == "brazil"
    assert decision["remote_evidence"] == {"quote": quote, "source_url": posting["url"], "fact_ids": []}


def test_employer_countries_and_regions_filter_only_confirmed_headquarters():
    from rolewatch.criteria import SearchCriteria

    old = SearchCriteria(residence="PT", employer_preference="exclude-local").model_dump()
    assert (old["employer_location_mode"], old["employer_locations"]) == ("exclude", ["PT"])
    brief = SearchCriteria(employer_location_mode="include", employer_locations=["EUROPE", "CA"]).model_dump()
    card = result("strong", "Owns the production data platform.")
    quote = "Our headquarters are in Portugal."
    sources = [{"url": "https://jobs.example.com/a", "text": "Remote within Brazil\n" + quote}]
    portuguese = assessment(country="PT", country_quote=quote)
    assert eligibility_result(card, portuguese, brief, sources)["outcome"] == "strong"
    assert eligibility_result(card, portuguese, {**brief, "employer_location_mode": "exclude"}, sources)["outcome"] == "excluded"
    assert eligibility_result(card, portuguese, {**brief, "employer_locations": ["CA"]}, sources)["outcome"] == "excluded"
    assert eligibility_result(card, assessment(), brief, sources)["outcome"] == "strong"


def test_employer_location_picker_uses_geographic_groups_and_preserves_saved_filters():
    from rolewatch.api import countries
    from rolewatch.criteria import SearchCriteria, employer_location_rule

    catalog = countries(include_regions=True)
    assert set(catalog["regions"].values()) == {"Africa", "Americas", "Antarctica", "Asia", "Europe", "Oceania"}
    assert catalog["subregions"]["SOUTH_AMERICA"] == "South America"
    assert catalog["subregions"]["NORTHERN_AMERICA"] == "Northern America"
    for key in ("LATAM", "EMEA", "APAC", "NORTH_AMERICA"):
        assert key in catalog["legacy_regions"] and key not in catalog["regions"] | catalog["subregions"]
    choices = ["SOUTH_AMERICA", "CA"]
    mode, locations = employer_location_rule(SearchCriteria(
        employer_location_mode="exclude", employer_locations=choices,
    ).model_dump())
    assert mode == "exclude" and {"BR", "CA"} <= locations and "US" not in locations
    _, saved = employer_location_rule(SearchCriteria(
        employer_location_mode="include", employer_locations=["LATAM"],
    ).model_dump())
    assert {"BR", "MX"} <= saved and "CA" not in saved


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


@pytest.mark.parametrize("confirmed_after_research", [False, True])
def test_inbox_requires_remote_evidence_after_research(monkeypatch, confirmed_after_research):
    from contextlib import nullcontext
    from langgraph.checkpoint.memory import MemorySaver
    from rolewatch import graph
    from rolewatch.demo import DEMO_PROFILE, DEMO_SOURCES, demo_postings

    posting = {**demo_postings(DEMO_SOURCES[0])[0], "location": "Bengaluru"}
    quote = "For this opening, you can do the job from your home in Pelotas."
    source = {"url": "https://northstarai.com/careers/remote-terms", "text": quote}
    unknown = assessment("unknown", None)
    remote = {"status": "eligible", "quote": quote, "source": 1}
    followup = {**unknown.model_dump(), "remote": remote} if confirmed_after_research else unknown.model_dump()
    monkeypatch.setenv("EXA_API_KEY", "stub")
    monkeypatch.setenv("ROLEWATCH_MODEL", "stub")
    monkeypatch.setattr(graph, "db", nullcontext)
    monkeypatch.setattr(graph, "retrieve", lambda *_: [])
    monkeypatch.setattr(graph, "evaluate", lambda _: {
        "assessment": result("strong", "Owns production agent engineering."), "eligibility": unknown.model_dump(),
    })
    monkeypatch.setattr(graph, "research", lambda *_args, **_kw: [source])
    monkeypatch.setattr(graph, "reviewer", lambda *_: object())
    monkeypatch.setattr(graph, "invoke", lambda *_: (followup, {"model_calls": 1}))
    output = graph.build_graph(MemorySaver()).invoke(
        {"input": {"posting": posting, "profile": DEMO_PROFILE, "mode": "model"}},
        {"configurable": {"thread_id": "remote-proof"}},
    )
    assert output["model_calls"] == 1
    assert output["result"]["outcome"] == ("strong" if confirmed_after_research else "deferred")
    if confirmed_after_research:
        assert output["result"]["remote_evidence"]["quote"] == quote


@pytest.mark.parametrize(("employer_country", "usable"), [("CA", True), ("BR", True), (None, True), ("BR", False)])
def test_followup_resolves_missing_eligibility_or_keeps_the_match(monkeypatch, employer_country, usable):
    from contextlib import nullcontext
    from langgraph.checkpoint.memory import MemorySaver
    from rolewatch import graph
    from rolewatch.demo import DEMO_PROFILE, DEMO_SOURCES, demo_postings

    monkeypatch.setenv("EXA_API_KEY", "stub")
    monkeypatch.setenv("ROLEWATCH_MODEL", "stub")
    posting = demo_postings(DEMO_SOURCES[0])[0]
    profile = {**DEMO_PROFILE, "criteria": {"employer_preference": "exclude-local"}}
    remote = "Worldwide remote"
    address = "Our headquarters are in Brazil." if employer_country == "BR" else "Our headquarters are in Canada."
    url = "https://northstarai.com/about"
    calls = []

    def research(_posting, _residence, **missing):
        calls.append(missing)
        return ({"url": url, "text": address},)

    monkeypatch.setattr(graph, "db", nullcontext)
    monkeypatch.setattr(graph, "retrieve", lambda *_: [])
    monkeypatch.setattr(graph, "evaluate", lambda _: {
        "assessment": result("needs_review", "Can you attend quarterly meetings?") | {
            "review_question": "Can you attend quarterly meetings?",
        },
        "eligibility": assessment(remote_quote=remote).model_dump(), "model_calls": 1,
    })
    monkeypatch.setattr(graph, "research", research)
    monkeypatch.setattr(graph, "reviewer", lambda *_: object())
    monkeypatch.setattr(graph, "invoke", lambda *_: ({
        "remote": {"status": "unknown", "quote": None, "source": None},
        "employer": {"country": employer_country, "quote": (address if usable else "Unverified evidence") if employer_country else None,
                     "source": 1 if employer_country else None},
    }, {"model_calls": 1}))

    workflow = graph.build_graph(MemorySaver())
    output = workflow.invoke({"input": {"posting": posting, "profile": profile, "mode": "model"}},
                             {"configurable": {"thread_id": "eligible"}})
    assert calls == [{"need_remote": False, "need_employer": True, "employer_name": None}]
    confirmed_local = employer_country == "BR" and usable
    assert output["result"]["outcome"] == ("excluded" if confirmed_local else "needs_review")
    assert ("__interrupt__" in output) == (not confirmed_local)
    if employer_country and usable:
        assert output["result"]["employer_evidence"]["source_url"] == url
        assert not output["result"]["uncertainties"]
    else:
        assert output["result"]["uncertainties"] == ["The hiring employer’s home country is unconfirmed."]
    assert output["result"]["remote_evidence"]["quote"] == remote
    assert output["model_calls"] == 2
