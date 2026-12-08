import pytest

from rolewatch import graph
from tests.screening_cases import DEMO_PROFILE, assessment_draft, screening_postings
from rolewatch.graph import Eligibility, eligibility_result, result


def assessment(remote="eligible", remote_quote="Remote within Brazil", country=None, country_quote=None):
    return Eligibility.model_validate({
        "work_options": [{"arrangement": None, "status": remote, "quote": remote_quote, "source": 0}] if remote_quote else [],
        "employer": {"country": country, "quote": country_quote, "source": 0 if country_quote else None},
    })


def test_unknown_employer_is_kept_and_portuguese_alone_does_not_exclude():
    card = result("strong", "Owns the production data platform.")
    sources = [{"url": "https://jobs.example.com/a",
                "text": "Remote within Brazil\nConstrua pipelines. Our headquarters are in Canada."}]
    criteria = {"residence": "BR", "employer_locations": ["CA"]}
    kept = eligibility_result(card, assessment(), criteria, sources, sources[0]["text"])
    assert kept["outcome"] == "strong" and kept["reason"] == card["reason"]
    assert kept["uncertainties"] == ["The hiring employer’s home country is unconfirmed."]
    proven = assessment(country="CA", country_quote="Our headquarters are in Canada.")
    assert eligibility_result(card, proven, criteria, sources, sources[0]["text"])["outcome"] == "strong"
    local = assessment(country="BR", country_quote="Our headquarters are in Brazil.")
    local_sources = [{**sources[0], "text": sources[0]["text"].replace("Canada", "Brazil")}]
    excluded = eligibility_result(card, local, criteria, local_sources, local_sources[0]["text"])
    assert (excluded["outcome"], excluded["exclusion_basis"]) == ("excluded", "criteria")
    invented = assessment(country="BR", country_quote="This company is based in Brazil.")
    unsupported = eligibility_result(card, invented, criteria, sources, sources[0]["text"])
    assert unsupported["outcome"] == "strong" and "employer_hq_country" not in unsupported
    assert unsupported["uncertainties"] == kept["uncertainties"]


def test_unknown_remote_scope_is_kept_and_confirmed_conflict_is_excluded():
    card = result("plausible", "Owns the production data platform.")
    criteria = {"residence": "BR"}
    sources = [{"url": "https://jobs.example.com/a", "text": "U.S. only"}]
    unknown = assessment(remote="unknown", remote_quote=None)
    denied = assessment(remote="excluded", remote_quote="U.S. only")
    kept = eligibility_result(card, unknown, criteria, sources, sources[0]["text"])
    assert kept["outcome"] == "plausible" and kept["location_scope"] == "unknown"
    assert kept["uncertainties"] == ["Eligibility from your country of residence is unconfirmed."]
    excluded = eligibility_result(card, denied, criteria, sources, sources[0]["text"])
    assert (excluded["outcome"], excluded["exclusion_basis"]) == ("excluded", "criteria")
    uncertain_mode = graph.WorkOption(arrangement="remote", status="unknown", quote="U.S. only", source=0)
    denied.work_options.append(uncertain_mode)
    assert eligibility_result(card, denied, {**criteria, "work_arrangements": ["remote"]},
                              sources, sources[0]["text"])["outcome"] == "excluded"
    unsupported = assessment(remote="excluded", remote_quote="Invented")
    assert eligibility_result(card, unsupported, criteria, sources, sources[0]["text"]) == kept
    unconfigured = eligibility_result(card, denied, {}, sources, sources[0]["text"])
    assert unconfigured["outcome"] == "plausible" and unconfigured["location_scope"] == "unknown"
    assert unconfigured["uncertainties"] == ["Set your country of residence to confirm location eligibility."]


@pytest.mark.parametrize(("arrangement", "quote"), [
    ("remote", "Work remotely from São Paulo or Rio de Janeiro."),
    (None, "Location: São Paulo or Rio de Janeiro."),
])
def test_work_location_preserves_all_cited_cities_independently_of_eligibility(arrangement, quote):
    sources = [{"url": "https://jobs.example.com/a", "text": f"Mexico City\n{quote}"}]
    data = assessment("unknown", None).model_dump()
    data["work_location"] = {"arrangement": arrangement, "places": ["São Paulo", "Rio de Janeiro"],
                             "quote": quote, "source": 0}
    card = result("plausible", "Owns the production data platform.")
    decision = eligibility_result(card, Eligibility.model_validate(data), {"residence": "BR"}, sources, sources[0]["text"])
    assert decision["location_scope"] == "unknown"
    assert decision["work_location"]["arrangement"] == arrangement
    assert decision["work_location"]["places"] == ["São Paulo", "Rio de Janeiro"]
    assert decision["work_location"]["evidence"]["quote"] == quote
    data["work_location"]["places"] = ["São Paulo", "Mexico City"]
    assert "work_location" not in eligibility_result(card, Eligibility.model_validate(data), {}, sources, sources[0]["text"])


@pytest.mark.parametrize(("quote", "place", "expected"), [
    ("We hire remotely across LATAM.", "LATAM", ["Latin America"]),
    ("Remote within Brasil", "Brasil", ["Brasil"]),
    ("100% télétravail en France", "France", ["France"]),
    ("Homeoffice in Deutschland", "Deutschland", ["Deutschland"]),
    ("WFH in BR", "BR", ["Brazil"]),
    ("Remote worldwide", "worldwide", ["Anywhere"]),
    ("Remote from anywhere in Brazil", "Brazil", ["Brazil"]),
    ("Remote anywhere in the world", "anywhere", ["Anywhere"]),
    ("Remote anywhere in Canada", "anywhere", None),
    ("Remote worldwide except Canada", "worldwide", None),
    ("Remote in Brazil", "Brazil or Mexico", None),
])
def test_work_location_normalizes_only_grounded_places(quote, place, expected):
    data = assessment("unknown", None).model_dump()
    data["work_location"] = {"arrangement": "remote", "places": [place], "quote": quote, "source": 0}
    sources = [{"url": "https://jobs.example.com/a", "text": quote}]
    card = result("plausible", "Owns the production data platform.")
    decision = eligibility_result(card, Eligibility.model_validate(data), {}, sources, sources[0]["text"])
    assert decision.get("work_location", {}).get("places") == expected


@pytest.mark.parametrize(("published", "quote", "places", "expected"), [
    ("United States | Brazil", "Brazil", ["Brazil"], ["Brazil"]),
    ("United States | Brazil", "United States | Brazil", ["United States", "Brazil"], ["United States", "Brazil"]),
    ("San Francisco, United States", "San Francisco, United States", ["San Francisco", "United States"],
     ["San Francisco, United States"]),
])
def test_work_location_can_use_an_explicit_board_workplace_and_hiring_area(published, quote, places, expected):
    from rolewatch.graph import posting_sources

    posting = {"url": "https://jobs.example.com/a", "workplace": "remote",
               "location_evidence": published, "location": published}
    data = assessment("unknown", None).model_dump()
    data["work_location"] = {"arrangement": "remote", "places": places, "quote": quote, "source": 0}
    card = result("plausible", "Owns the production data platform.")
    decision = eligibility_result(card, Eligibility.model_validate(data), {}, posting_sources(posting), "")
    assert decision["work_location"]["places"] == expected


def test_structured_job_facts_keep_worksites_and_applicant_locations_separate():
    posting = {
        "url": "https://jobs.example.com/a", "description": "General perk: work from anywhere.",
        "source_facts": {
            "workplace": [{"value": "hybrid", "source": "workplaceType"}],
            "worksites": [{"value": {"label": "Buenos Aires", "country": "AR"}, "source": "location"}],
            "applicant_locations": [{"value": {"country": "BR"}, "source": "applicantLocationRequirements"}],
        },
        "raw": {"irrelevant": "provider payload"},
    }
    source, = graph.posting_sources(posting)
    assert source["source_facts"] == posting["source_facts"]
    assert "Buenos Aires" in source["text"].splitlines()
    assert "BR" in source["text"].splitlines()
    assert graph.citation(assessment(remote_quote="BR").work_options[0], [source])["quote"] == "BR"
    assert graph.citation(assessment(remote_quote="Buenos Aires").work_options[0], [source])["quote"] == "Buenos Aires"
    assert graph.citation(assessment(remote_quote="Published applicant locations: Brazil").work_options[0], [source]) is None
    card = result("strong", "Owns the production data platform.")
    criteria = {"residence": "US"}
    for quote, expected in (("Buenos Aires", "strong"), ("BR", "excluded")):
        finding = assessment(remote="excluded", remote_quote=quote)
        assert eligibility_result(card, finding, criteria, [source], posting["description"])["outcome"] == expected
    assert "provider payload" not in str(source)


@pytest.mark.parametrize(("workplace", "applicants", "expected"), [
    (None, [{"country": "US", "label": "United States"}], "excluded"),
    ("remote", [{"country": "United States"}], "excluded"),
    (None, [{"country": "US"}, {"country": "BR"}], "strong"),
    (None, [{"country": "US"}, {"region": "Latin America"}], "strong"),
    ("hybrid", [{"country": "US"}], "strong"),
])
def test_structured_applicant_countries_decide_remote_eligibility(workplace, applicants, expected):
    posting = {"url": "https://jobs.example.com/a", "workplace": workplace, "description": "Build data systems.",
               "source_facts": {"applicant_locations": [{"value": value, "source": "applicantLocationRequirements"}
                                                        for value in applicants]}}
    decision = eligibility_result(result("strong", "Owns the production data platform."), assessment("unknown", None),
                                  {"residence": "BR"}, graph.posting_sources(posting), posting["description"])
    assert decision["outcome"] == expected
    if expected == "excluded":
        assert decision["evidence"][0]["quote"] == applicants[0].get("label", applicants[0]["country"])


@pytest.mark.parametrize(("location", "quote", "place", "residence", "expected"), [
    ("Remote US", "Remote US", "US", "BR", "excluded"),
    ("Remote US", "This opening can be worked remotely from Brazil.", None, "BR", "unknown"),
    ("Remote US", "This opening can be worked remotely from Brazil.", "Brazil", "BR", "eligible"),
    ("Remote US", "Our Brazil-based hires can work remotely.\nThis opening is remote in Brazil.", "Brazil", "BR", "eligible"),
    ("Remote US", "We hire for this role remotely across LATAM.", "LATAM", "BR", "eligible"),
    ("Remote US", "We hire for this role remotely across North America.", "North America", "CA", "eligible"),
    ("Remote, CA", None, None, "BR", "unknown"),
    ("United States, Remote", None, None, "BR", "excluded"),
    ("United States - Remote", None, None, "BR", "unknown"),
    ("Remote US | Brazil (Remote)", None, None, "BR", "unknown"),
    ("Remote/Boston/San Francisco | San Francisco, United States", None, None, "BR", "unknown"),
])
def test_advertised_remote_countries_are_grounded_in_the_opening(location, quote, place, residence, expected):
    posting = {"url": "https://jobs.example.com/a", "location": location, "description": quote or "Build data systems."}
    option_quote, _, location_quote = (quote or "").partition("\n")
    finding = assessment(remote_quote=option_quote or None)
    if quote:
        finding.work_options[0].arrangement = "remote"
    if place:
        finding.work_location = graph.WorkLocationFinding(
            arrangement="remote", places=[place], quote=location_quote or quote, source=0,
        )
    if expected == "eligible":
        finding.work_options.insert(0, graph.WorkOption(
            arrangement="remote", status="eligible", quote="Remote US", source=0,
        ))
    decision = eligibility_result(result("strong", "Matches the role."), finding,
                                  {"residence": residence, "work_arrangements": ["remote"]},
                                  graph.posting_sources(posting), posting["description"])
    assert decision["location_scope"] == expected
    evidence = decision.get("remote_evidence")
    assert (evidence and evidence["quote"]) == {"eligible": location_quote or quote, "excluded": location}.get(expected)


@pytest.mark.parametrize(("location", "worksites", "residence", "expected"), [
    ("San Francisco, CA, United States | US Remote | New York, NY",
     [("San Francisco, CA", "US"), ("US Remote", None), ("New York, NY", "US")], "BR", "excluded"),
    ("San Francisco, CA, United States | US Remote | Perth, WA",
     [("San Francisco, CA", "US"), ("US Remote", None), ("Perth, WA", None)], "AU", "unknown"),
    ("San Francisco, CA, United States | US Remote | Toronto, Canada",
     [("San Francisco, CA", "US"), ("US Remote", None), ("Toronto, Canada", "CA")], "CA", "unknown"),
    ("San Francisco, CA, United States | US Remote | Remote",
     [("San Francisco, CA", "US"), ("US Remote", None), ("Remote", None)], "BR", "unknown"),
])
def test_remote_country_scope_preserves_unresolved_alternative_worksites(location, worksites, residence, expected):
    facts = [{"value": {"label": label, "country": country},
              "source": f"jobPostingInfo.additionalLocations[{index - 1}]" if index else
              "jobPostingInfo.location, jobRequisitionLocation.country"}
             for index, (label, country) in enumerate(worksites)]
    posting = {"url": "https://jobs.example.com/a", "location": location, "description": "Build data systems.",
               "source_facts": {"worksites": facts}}
    decision = eligibility_result(result("strong", "Matches the role."), assessment("unknown", None),
                                  {"residence": residence, "work_arrangements": ["remote"]},
                                  graph.posting_sources(posting), posting["description"])
    assert decision["location_scope"] == expected


@pytest.mark.parametrize(("offer", "expected"), [(None, "unknown"), ("This is a fully remote role.", "excluded")])
def test_a_bare_worksite_country_requires_a_grounded_remote_offer(offer, expected):
    posting = {"url": "https://jobs.example.com/a", "location": "Latvia",
               "description": offer or "Build data systems.", "source_facts": {"worksites": [{"value": {"label": "Latvia"}}]}}
    finding = assessment("unknown", None)
    finding.work_location = graph.WorkLocationFinding(arrangement="remote", places=["Latvia"], quote="Latvia", source=0)
    sources = [*graph.posting_sources(posting), {"url": "https://jobs.example.com/about", "text": "Founded in 2010."}]
    decision = eligibility_result(result("strong", "Matches the role."), finding,
                                  {"residence": "BR", "work_arrangements": ["remote"]},
                                  sources, posting["description"], remote_offer=offer)
    assert decision["location_scope"] == expected
    if offer:
        assert {item["quote"] for item in decision["evidence"]} == {"Latvia", offer}


@pytest.mark.parametrize(("status", "quote", "expected"), [
    ("excluded", "Hybrid work for this role is only available in Canada.", "excluded"),
    ("unknown", "Hybrid work is available for this role.", "unknown"),
    ("eligible", "This role may be worked on a hybrid schedule in Brazil.", "eligible"),
])
def test_remote_country_conflict_checks_allowed_hybrid_alternative(status, quote, expected):
    posting = {"url": "https://jobs.example.com/a", "location": "Remote US", "description": quote}
    finding = assessment(remote=status, remote_quote=quote)
    finding.work_options[0].arrangement = "hybrid"
    decision = eligibility_result(result("strong", "Matches the role."), finding,
                                  {"residence": "BR", "work_arrangements": ["remote", "hybrid"]},
                                  graph.posting_sources(posting), posting["description"])
    assert decision["location_scope"] == expected


@pytest.mark.parametrize(("board", "mode", "locations", "quote", "arrangement", "expected"), [
    ("ashby", "remote", "Canada", "Canada", "remote", "excluded"),
    ("ashby", "remote", "Canada", "Canada\nremote", "remote", "excluded"),
    ("lever", "remote", "Spain | Poland", "Spain | Poland", None, "excluded"),
    ("ashby", "remote", "Canada | Brazil", "Canada", "remote", "unknown"),
    ("ashby", "remote", "Canada | Remote", "Canada | Remote", "remote", "unknown"),
    ("ashby", "remote", "Canada", "Canada", "hybrid", "unknown"),
    ("ashby", "hybrid", "Canada", "Canada", "remote", "unknown"),
    ("web", "remote", "Canada", "Canada", "remote", "unknown"),
])
def test_remote_board_exclusion_requires_the_full_location_list(board, mode, locations, quote, arrangement, expected):
    host = {"ashby": "jobs.ashbyhq.com", "lever": "jobs.lever.co"}.get(board, "jobs.example.com")
    posting = {
        "key": "ashby:fixture:engineer", "url": f"https://{host}/fixture/engineer", "location": locations,
        "workplace": mode, "description": "Own the production data platform.",
        "source_facts": {"workplace": [{"source": "workplaceType", "value": mode}]},
    }
    finding = assessment(remote="excluded", remote_quote=quote)
    finding.work_options[0].arrangement = arrangement
    criteria = {"residence": "BR", "work_arrangements": ["hybrid", "remote"] if arrangement == "hybrid" else []}
    decision = eligibility_result(result("strong", "Owns the production data platform."), finding,
                                  criteria, graph.posting_sources(posting), posting["description"])
    assert decision["location_scope"] == expected
    assert decision["outcome"] == ("excluded" if expected == "excluded" else "strong")


def test_reported_hybrid_option_keeps_a_remote_board_exclusion_from_applying_to_the_whole_role():
    description = "We also offer hybrid work at a regional office."
    posting = {"url": "https://jobs.ashbyhq.com/fixture/engineer", "location": "Canada", "workplace": "remote",
               "description": description, "source_facts": {"workplace": [{"source": "workplaceType", "value": "remote"}]}}
    finding = assessment(remote="excluded", remote_quote="Canada")
    finding.work_options.append(graph.WorkOption(arrangement="hybrid", status="unknown", quote=description, source=0))
    decision = eligibility_result(result("strong", "Owns the production data platform."), finding,
                                  {"residence": "BR"}, graph.posting_sources(posting), description)
    assert decision["location_scope"] == "unknown"


def test_employer_countries_and_regions_filter_only_confirmed_headquarters():
    from rolewatch.criteria import SearchCriteria

    brief = SearchCriteria(employer_locations=["EUROPE", "CA"]).model_dump()
    card = result("strong", "Owns the production data platform.")
    quote = "Our headquarters are in Portugal."
    sources = [{"url": "https://jobs.example.com/a", "text": "Remote within Brazil\n" + quote}]
    portuguese = assessment(country="PT", country_quote=quote)
    assert eligibility_result(card, portuguese, brief, sources, sources[0]["text"])["outcome"] == "strong"
    assert eligibility_result(card, portuguese, {**brief, "employer_locations": ["CA"]}, sources, sources[0]["text"])["outcome"] == "excluded"
    assert eligibility_result(card, portuguese, {}, sources, sources[0]["text"])["outcome"] == "strong"
    assert eligibility_result(card, assessment(), brief, sources, sources[0]["text"])["outcome"] == "strong"


def test_employer_location_picker_uses_geographic_groups():
    from rolewatch.api import countries
    from rolewatch.criteria import employer_countries

    catalog = countries()
    assert set(catalog["regions"].values()) == {"Africa", "Americas", "Antarctica", "Asia", "Europe", "Oceania"}
    assert catalog["subregions"]["SOUTH_AMERICA"] == "South America"
    assert catalog["subregions"]["NORTHERN_AMERICA"] == "Northern America"
    locations = employer_countries(["SOUTH_AMERICA", "CA"])
    assert {"BR", "CA"} <= locations and "US" not in locations


def test_confirmed_eligibility_keeps_the_profile_question_without_research(monkeypatch):
    posting = screening_postings()[0]
    question = {"experience": "maintaining production APIs", "quote": posting["description"].splitlines()[0],
                "fact_id": graph.experience_fact_id("maintaining production APIs")}
    card = result("needs_review", "API experience is unclear.") | {"profile_question": question}
    monkeypatch.setenv("EXA_API_KEY", "stub")
    monkeypatch.setattr(graph, "assess", lambda _: assessment_draft(
        card, assessment(remote_quote=posting["location"]), model_calls=1))
    monkeypatch.setattr(graph, "research_employer", lambda *_a, **_k: pytest.fail("Eligibility is already established"))
    output = graph.build_graph().invoke({"input": {"posting": posting, "profile": DEMO_PROFILE}})
    assert output["model_calls"] == 1
    assert output["result"]["profile_question"] == question


@pytest.mark.parametrize(("mode", "location", "scope", "arrangements", "remote_option", "expected"), [
    ("onsite", "Santa Clara HQ", None, ["remote"], None, "excluded"),
    (None, "Bangalore, Hybrid", None, ["remote"], None, "excluded"),
    (None, "Burlington, MA | Hybrid", None, ["remote"], None, "excluded"),
    (None, "Remote in Canada | Hybrid", None, ["remote"], None, "needs_review"),
    ("hybrid", "Singapore", None, ["remote"], "hybrid_only", "excluded"),
    ("hybrid", "Singapore | Brazil (Fully Remote)", None, ["remote"], "remote_label", "eligible"),
    ("hybrid", "Singapore | Remote", None, ["remote"], "unplaced_remote", "needs_review"),
    ("hybrid", "Singapore | Remote", None, ["remote"], "hybrid_label", "needs_review"),
    ("hybrid", "Singapore", None, ["remote"], "unknown", "needs_review"),
    ("hybrid", "Singapore", None, ["remote", "hybrid"], None, "unknown"),
    ("hybrid", "Singapore", "primary_worksite", ["remote"], None, "unknown"),
    ("remote", "Remote US", None, ["remote"], "company_policy", "excluded"),
    ("remote", "Remote US", None, ["remote", "hybrid"], "allowed_hybrid", "eligible"),
    ("remote", "Remote US", None, ["remote", "hybrid"], "unknown_hybrid", "unknown"),
    ("remote", "Remote US", None, ["remote"], "board_context", "eligible"),
])
def test_full_screening_checks_advertised_work_arrangement(
    monkeypatch, mode, location, scope, arrangements, remote_option, expected,
):
    posting = {**screening_postings()[0], "location": location, "workplace": mode,
               "description": {"unknown": "This role also has a remote option.",
                               "hybrid_only": "This role is hybrid in Singapore.",
                               "company_policy": "We are a remote-first company."}.get(remote_option, "Build data systems."),
               "source_facts": {"workplace": [{"value": mode, "scope": scope}]}}
    hybrid_quote = "This opening also offers a hybrid schedule from Brazil."
    if remote_option in ("allowed_hybrid", "unknown_hybrid"):
        remote_quote = ("Applicants in Brazil can work remotely." if remote_option == "allowed_hybrid"
                        else "We are a remote-first company.")
        posting["description"] = f"{remote_quote}\n{hybrid_quote}"
    if remote_option == "board_context":
        posting["description"] = "Applicants residing in Brazil may apply for this opening."
    quote = {"remote_label": "Brazil (Fully Remote)", "hybrid_label": "Singapore", "unplaced_remote": "Remote",
             "unknown": posting["description"], "hybrid_only": posting["description"],
             "company_policy": posting["description"]}.get(remote_option)
    finding = assessment("eligible" if remote_option in ("remote_label", "hybrid_label", "unplaced_remote", "company_policy")
                         else "unknown", quote)
    if finding.work_options:
        finding.work_options[0].arrangement = "remote"
    if remote_option in ("allowed_hybrid", "unknown_hybrid"):
        finding.work_options = [
            graph.WorkOption(arrangement="remote", status="eligible", source=0, quote=remote_quote),
            graph.WorkOption(arrangement="hybrid", status="eligible" if remote_option == "allowed_hybrid" else "unknown",
                             source=0, quote=hybrid_quote),
        ]
    if remote_option == "board_context":
        finding.work_options = [
            graph.WorkOption(arrangement="remote", status="eligible", source=0, quote=posting["description"]),
        ]
        finding.work_location = graph.WorkLocationFinding(arrangement="remote", places=["Brazil"], source=0,
                                                           quote=posting["description"])
    profile = {**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "work_arrangements": arrangements}}
    monkeypatch.setattr(graph, "assess", lambda _: assessment_draft(
        result("strong", "Owns the production data platform."), finding))
    monkeypatch.setattr(graph, "invoke_screening", lambda *_, **__: (
        {"parsed": {"confirmed": remote_option == "unknown"}}, {"model_calls": 1},
    ))

    output = graph.build_graph(allow_research=False).invoke({"input": {"posting": posting, "profile": profile}})
    decision = output["result"]
    assert output.get("model_calls", 0) == int(remote_option in ("unknown", "hybrid_only", "company_policy"))
    assert decision["location_scope"] == ("unknown" if expected == "needs_review" else expected)
    assert decision["outcome"] == (expected if expected in ("excluded", "needs_review") else "strong")
    if remote_option == "company_policy":
        assert decision["remote_evidence"]["quote"] == "Remote US"
    elif expected == "excluded":
        assert decision["reason"] == graph.ARRANGEMENT_CONFLICT_REASON
        assert decision["remote_evidence"]["quote"] == (f"{location}\n{mode}" if mode else location)


@pytest.mark.parametrize("proof", [
    "posting", "research", "research_conflict", "research_hybrid", "research_alternative", "missing", "source_error", "model_error",
])
def test_strong_fit_keeps_remote_evidence_or_reports_uncertainty(monkeypatch, proof):
    quote = "For this opening, you can do the job from your home in Pelotas."
    posting = {**screening_postings()[0], "location": "Bengaluru",
               "description": quote if proof == "posting" else "Build production agents."}
    if proof in ("research", "research_conflict", "missing"):
        posting["location"] = "United States - Remote"
    source = {"url": "https://northstarai.com/careers/remote-terms", "text": quote}
    if proof == "research_alternative":
        posting.update(location="Remote US", description="This opening offers fully remote work from Brazil.")
        quote = "This opening offers fully remote work in Brazil."
        boundary_quote = "Applicants residing in Brazil may apply."
        source["text"] = f"{quote}\n{boundary_quote}"
    if proof in ("research_conflict", "research_hybrid"):
        remote = "Remote hiring for this opening is limited to the United States."
        quote = "This role also offers hybrid work in Brazil." if proof == "research_hybrid" else remote
        source["text"] = f"{remote}\n{quote}"
    initial = assessment(remote_quote=quote) if proof == "posting" else assessment("unknown", None)
    if proof == "research_alternative":
        initial.work_options = [
            graph.WorkOption(arrangement="remote", status="eligible", source=0, quote=posting["description"]),
        ] * 2
    followup = initial.model_copy(deep=True)
    if proof in ("research", "research_conflict", "research_hybrid", "research_alternative"):
        followup.work_options = [graph.WorkOption(
            arrangement="hybrid" if proof == "research_hybrid" else "remote",
            status="excluded" if proof == "research_conflict" else "eligible", source=1, quote=quote,
        )]
    if proof == "research_hybrid":
        followup.work_options.append(graph.WorkOption(arrangement="remote", status="excluded", source=1, quote=remote))
    if proof == "research_alternative":
        followup.work_options[0].quote = boundary_quote
        followup.work_location = graph.WorkLocationFinding(arrangement="remote", places=["Brazil"], source=1, quote=quote)
    monkeypatch.setenv("EXA_API_KEY", "stub")
    monkeypatch.setattr(graph, "assess", lambda _: assessment_draft(
        result("strong", "Owns production agent engineering."), initial))
    monkeypatch.setattr(graph, "research_employer", lambda *_args, **_kw:
                        ((), "employer_research_unavailable") if proof == "source_error" else ((source,), None))

    def screen(*args, step):
        if step == "remote_option_confirmation":
            return {"parsed": {"confirmed": "fully remote" in args[2]["quote"]}}, {"model_calls": 1}
        if proof == "model_error":
            raise ValueError("Invalid eligibility response")
        return {"parsed": followup.model_dump()}, {"model_calls": 1}

    monkeypatch.setattr(graph, "invoke_screening", screen)
    profile = DEMO_PROFILE
    if proof == "research_conflict":
        profile = {**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "work_arrangements": ["remote"]}}
    output = graph.build_graph().invoke(
        {"input": {"posting": posting, "profile": profile, "mode": "model"}},
    )
    assert output.get("model_calls", 0) == (3 if proof == "research_alternative" else
                                            int(proof in ("research", "research_conflict", "research_hybrid", "missing")))
    assert output["result"]["outcome"] == ("excluded" if proof == "research_conflict" else "strong")
    issues = {"source_error": "employer_research_unavailable", "model_error": "eligibility_followup_unavailable"}
    assert output.get("screening_issues", []) == ([issues[proof]] if proof in issues else [])
    if proof in ("missing", "source_error", "model_error"):
        assert output["result"]["uncertainties"] == [
            "Eligibility from your country of residence is unconfirmed."
        ]
    else:
        url = posting["url"] if proof == "posting" else source["url"]
        assert output["result"]["remote_evidence"] == {"quote": quote, "source_url": url, "fact_ids": []}


@pytest.mark.parametrize(("employer_country", "usable"), [("CA", True), ("BR", True), (None, True), ("BR", False)])
def test_followup_resolves_missing_eligibility_or_keeps_the_match(monkeypatch, employer_country, usable):
    monkeypatch.setenv("EXA_API_KEY", "stub")
    posting = screening_postings()[0]
    profile = {**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "employer_locations": ["CA"]}}
    remote = "Worldwide remote"
    address = "Our headquarters are in Brazil." if employer_country == "BR" else "Our headquarters are in Canada."
    url = "https://northstarai.com/about"
    calls = []

    def research(_posting, _residence, **missing):
        calls.append(missing)
        return ({"url": url, "text": address},), None

    monkeypatch.setattr(graph, "assess", lambda _: assessment_draft(
        result("needs_review", "Relevant experience is unclear."), assessment(remote_quote=remote),
        model_calls=1, input_tokens=120, output_tokens=30))
    monkeypatch.setattr(graph, "research_employer", research)
    monkeypatch.setattr(graph, "invoke_screening", lambda *_, step: ({"parsed": {
        "employer": {"country": employer_country, "quote": (address if usable else "Unverified evidence") if employer_country else None,
                     "source": 1 if employer_country else None},
    }}, {"model_calls": 1, "input_tokens": 40, "output_tokens": 10}))

    workflow = graph.build_graph()
    output = workflow.invoke({"input": {"posting": posting, "profile": profile, "mode": "model"}})
    assert calls == [{"need_remote": False, "need_employer": True, "employer_name": None, "work_arrangements": []}]
    confirmed_local = employer_country == "BR" and usable
    assert output["result"]["outcome"] == ("excluded" if confirmed_local else "needs_review")
    if employer_country and usable:
        assert output["result"]["employer_evidence"]["source_url"] == url
        assert not output["result"]["uncertainties"]
    else:
        assert output["result"]["uncertainties"] == ["The hiring employer’s home country is unconfirmed."]
    assert output["result"]["location_scope"] == "eligible"
    assert output["result"]["remote_evidence"]["quote"] == remote
    assert (output["model_calls"], output["input_tokens"], output["output_tokens"]) == (2, 160, 40)


@pytest.mark.parametrize(("choices", "conflict", "hybrid_blocked", "expected"), [
    (["onsite", "remote"], "This role is hybrid only.", False, "excluded"),
    (["onsite", "hybrid"], None, False, "strong"),
    (["onsite"], "Unpublished arrangement requirement.", False, "strong"),
    ([], "This role is hybrid only.", False, "strong"),
    ([], "This role is hybrid only.", True, "excluded"),
    (["remote", "hybrid", "onsite"], "This role is hybrid only.", True, "excluded"),
])
def test_work_arrangement_conflict_requires_evidence_for_every_allowed_option(choices, conflict, hybrid_blocked, expected):
    quote = "This role is hybrid only."
    hybrid = "Hybrid applicants must reside in Canada."
    sources = [{"url": "https://jobs.example.com/a", "text": f"{quote} {hybrid}"}]
    eligibility = assessment("unknown", quote).model_dump()
    if conflict:
        eligibility["work_options"].extend({"arrangement": mode, "status": "unavailable", "quote": conflict, "source": 0}
                                           for mode in ("onsite", "remote"))
    if hybrid_blocked:
        eligibility["work_options"].append({"arrangement": "hybrid", "status": "excluded", "quote": hybrid, "source": 0})
    card = result("strong", "Owns the production data platform.")
    decision = eligibility_result(card, Eligibility.model_validate(eligibility),
                                  {"residence": "GB", "work_arrangements": choices}, sources, sources[0]["text"])
    assert decision["outcome"] == expected
    assert decision["location_scope"] == ("excluded" if expected == "excluded" else "unknown")


@pytest.mark.parametrize(("kind", "source_index", "confirmed", "expected"), [
    ("application_form", 1, False, "unknown"),
    ("application_form", 1, True, "excluded"),
    ("application_form", 0, False, "unknown"),
    ("application_form", 0, True, "excluded"),
    ("application_form", 2, False, "unknown"),
    ("incomplete_application_form", 1, None, "unknown"),
])
def test_form_informed_exclusions_need_confirmation(monkeypatch, kind, source_index, confirmed, expected):
    quote = {True: "This role hires applicants based in the United States only.",
             False: "Are you authorized to work in the United States?",
             None: "The required hiring questions could not be read completely."}[confirmed]
    description = quote if confirmed else "Build production systems."
    sources = [{"url": "https://boards.example.com/job", "text": f"New York, United States\n{description}"},
               {"url": "https://boards.example.com/job/apply", "text": quote, "kind": kind},
               {"url": "https://example.com/careers", "text": quote}]
    finding = assessment("excluded", quote if source_index else description)
    finding.work_options[0].source = source_index
    calls = []

    def verify(_, _prompt, payload, *, step):
        calls.append(step)
        assert payload["application"] == quote and payload["residence_country"] == "Brazil"
        return {"parsed": {"confirmed": confirmed, "form_quote": None,
                           "posting_quote": "New York, United States"}}, {}

    monkeypatch.setattr(graph, "invoke_screening", verify)
    graph.confirm_application_boundaries(finding, sources, "Brazil", ["remote"], {})
    decision = eligibility_result(result("strong", "Matches the role."), finding,
                                  {"residence": "BR", "work_arrangements": ["remote"]}, sources, description)
    assert decision["location_scope"] == expected
    if expected == "excluded":
        assert decision["remote_evidence"]["quote"] == quote
    assert calls == ([] if confirmed is None else ["application_boundary_confirmation"])


def test_eligibility_followup_cannot_rebind_citations_or_use_form_for_headquarters(monkeypatch):
    quote = "Do you have authorization to work in Canada?"
    source = {"url": "https://jobs.example.com/a/apply", "text": quote, "kind": "application_form"}
    initial = assessment("excluded", quote)
    initial.work_options[0].source = 1
    employer = {"country": "CA", "quote": quote, "source": 1}

    monkeypatch.setattr(graph, "research_employer", lambda *_args, **_kwargs: ((source,), None))

    def reply(_, _prompt, _payload, *, step):
        assert step == "eligibility_followup"
        return {"parsed": {"employer": employer, "work_options": []}}, {}

    monkeypatch.setattr(graph, "invoke_screening", reply)
    card = result("strong", "Matches the role.")
    posting = {"url": "https://jobs.example.com/a", "company": "Example",
               "title": "Engineer", "description": "Build production systems."}
    update = graph.research({
        "input": {"posting": posting, "profile": {"criteria": {"residence": "BR", "employer_locations": ["US"]}}},
        "assessment": card, "decision": {**card, "location_scope": "unknown"}, "eligibility": initial.model_dump(),
    })
    assert update["decision"]["outcome"] == "strong"
    assert update["decision"]["location_scope"] == "unknown"
    assert "employer_hq_country" not in update["decision"]



def test_incomplete_form_without_other_sources_skips_paid_followup(monkeypatch):
    source = {"url": "https://jobs.example.com/a/apply", "text": "Form unavailable.", "kind": "incomplete_application_form"}
    monkeypatch.setattr(graph, "research_employer", lambda *_args, **_kwargs: ((source,), None))
    monkeypatch.setattr(graph, "invoke_screening", lambda *_args, **_kwargs: pytest.fail("No usable source"))
    posting = {"company": "Example", "title": "Engineer", "description": "Build production systems."}
    update = graph.research({
        "input": {"posting": posting, "profile": {"criteria": {"residence": "BR"}}},
        "decision": {"location_scope": "unknown"}, "eligibility": assessment("unknown", None).model_dump(),
    })
    assert update == {"screening_issues": []}
