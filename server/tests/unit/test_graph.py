import json

import pytest

from rolewatch.demo import DEMO_PROFILE, DEMO_SOURCES, demo_postings
from rolewatch import graph
from rolewatch.graph import facts_gate, validated
from rolewatch.collector import posting_employment


@pytest.fixture
def postings():
    return {posting["key"]: posting for posting in demo_postings(DEMO_SOURCES[0])}


def test_known_low_annual_pay_is_excluded(postings):
    lowpay = facts_gate(postings["lowpay"], DEMO_PROFILE)
    assert lowpay["outcome"] == "excluded"
    assert lowpay["pay_fit"] == "below_minimum"


def test_demo_remote_germany_uses_its_grounded_requirement(postings):
    assessment = graph.build_graph(None).invoke({
        "input": {"mode": "fixture", "posting": postings["german"], "profile": DEMO_PROFILE},
    })["result"]
    assert assessment["outcome"] == "excluded"
    assert assessment["evidence"] == [{"quote": "Fluent German required.", "fact_ids": []}]


def test_missing_eligibility_and_pay_preserve_candidate(postings):
    assert facts_gate(postings["ambiguous"], DEMO_PROFILE) is None
    assert facts_gate(postings["data"], DEMO_PROFILE) is None
    assert facts_gate(postings["modest"], DEMO_PROFILE) is None
    assert facts_gate({**postings["data"], "salary_usd_max": 85000}, DEMO_PROFILE) is None


def test_hybrid_label_does_not_preempt_explicit_remote_alternative():
    posting = {"workplace": "hybrid", "location": "Toronto", "description": "Candidates in Brazil can work fully remotely."}
    assert facts_gate(posting, DEMO_PROFILE) is None


@pytest.mark.parametrize(("amount", "maximum"), [("160 thousand", 160000), ("0.16 million", 160000), ("160k", 160000)])
def test_quoted_cap_uses_the_full_numeric_unit(amount, maximum):
    line = f"Base salary is USD {amount} per year."
    pay = graph.PayFinding(quote=line, maximum=amount, period="year", period_quote="per year")
    assert graph.quoted_annual_usd_maximum(pay, line) == maximum
    incomplete = pay.model_copy(update={"maximum": amount.split()[0]})
    if incomplete.maximum != amount:
        assert graph.quoted_annual_usd_maximum(incomplete, line) is None


def test_model_selects_the_applicable_ashby_pay_tier(monkeypatch, postings):
    title = "Brazil - Remote: USD 130000 - 160000 per year"
    description = "Build and own production agent orchestration\nLATAM: USD 80000 - 95000 per year\n" + title
    posting = {**postings["agent"], "description": description, "salary_usd_max": None}
    _, reviewer = model_reply(dict(outcome="strong", reason="Production agent ownership.", uncertainties=[],
        evidence=[{"quote": "Build and own production agent orchestration", "fact_ids": ["agents"]}],
        primary_work="target", requirements_fit="met", central_duty="Build and own production agent orchestration", review_question=None,
        eligibility=UNKNOWN_ELIGIBILITY, pay={"quote": title, "maximum": "160000", "period": "year", "period_quote": "per year"}))
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", reviewer)
    profile = {**DEMO_PROFILE, "criteria": {"salary_minimum": 144000}}
    assert graph.evaluate({"input": {"posting": posting, "profile": profile}, "profile_facts": profile["facts"]})["assessment"]["outcome"] == "strong"


def test_posting_language_and_type_filters_are_opt_in(postings):
    description = (
        "Buscamos uma pessoa para desenvolver soluções sustentáveis para nossos clientes. "
        "Você terá a oportunidade de atuar com uma equipe colaborativa e construir novas ferramentas. "
        "Conheça nossos benefícios e participe do processo seletivo."
    )
    posting = {**postings["data"], "description": description, "raw": {"employmentType": "PART_TIME"}}
    assert facts_gate(posting, DEMO_PROFILE) is None

    language = {**DEMO_PROFILE, "criteria": {"excluded_posting_languages": ["pt"]}}
    assert "language" in facts_gate(posting, language)["reason"]
    assert facts_gate({**posting, "description": "Descrição em português"}, language) is None

    full_time = {**DEMO_PROFILE, "criteria": {"employment_types": ["full-time"]}}
    structured = posting_employment(posting["raw"])
    assert "employment type" in facts_gate({**posting, "board_employment": structured}, full_time)["reason"]
    assert facts_gate(posting, full_time) is None
    structured = posting_employment({"employmentType": ["FULL_TIME", "PART_TIME"]})
    assert facts_gate({**posting, "board_employment": structured}, full_time) is None


def test_empty_language_probabilities_leave_the_posting_eligible(monkeypatch, postings):
    from types import SimpleNamespace

    detector = graph.language_detector().create()
    detector.langprob = [1 / len(detector.langlist)] * len(detector.langlist)
    monkeypatch.setattr(graph, "language_detector", lambda: SimpleNamespace(create=lambda: detector))
    posting = {**postings["data"], "description": "Build reliable data pipelines for internal analytics teams. " * 3}
    profile = {**DEMO_PROFILE, "criteria": {"excluded_posting_languages": ["pt"]}}
    assert detector.get_probabilities() == []
    assert facts_gate(posting, profile) is None


def test_fabricated_quote_and_profile_anchor_are_rejected():
    good = dict(outcome="strong", reason="Central production retrieval ownership.",
                evidence=[{"quote": "Own production retrieval", "fact_ids": ["context"]}], uncertainties=[])
    assert validated(good, "Own production retrieval", DEMO_PROFILE["facts"])["outcome"] == "strong"
    with pytest.raises(ValueError, match="outside"):
        validated(good, "Own marketing campaigns", DEMO_PROFILE["facts"])
    with pytest.raises(ValueError, match="outside"):
        validated(good, "Own production retrieval", [{"id": "other"}])


UNKNOWN_ELIGIBILITY = {
    "remote": {"status": "unknown", "quote": None, "source": None},
    "employer": {"country": None, "quote": None, "source": None},
}


def model_reply(parsed, *, confirmed=True):
    from types import SimpleNamespace

    sent = []

    def reviewer(_name, schema=graph.ModelAssessment):
        output = parsed
        if schema is not graph.ModelAssessment:
            output = {key: parsed["pay"][key] if confirmed else None for key in ("maximum", "period")}
        reply = {"raw": SimpleNamespace(usage_metadata={"input_tokens": 6, "output_tokens": 2}), "parsed": output}
        return SimpleNamespace(invoke=lambda messages: sent.append(messages) or reply)

    return sent, reviewer


def test_the_model_screens_against_the_saved_criteria_and_nothing_else(monkeypatch, postings):
    import json
    from rolewatch.criteria import SearchCriteria

    quote = "Build and own production agent orchestration"
    sent, reviewer = model_reply(dict(
        outcome="strong", reason="Central production agent ownership.", uncertainties=[],
        evidence=[{"quote": quote, "fact_ids": ["agents"]}],
        primary_work="target", requirements_fit="met", central_duty=quote, review_question=None, eligibility=UNKNOWN_ELIGIBILITY))
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", reviewer)
    wanted = SearchCriteria(titles=["Site Reliability Engineer"], skills=["Incident response"], avoid=["Agent runtimes"],
                            residence="BR", salary_minimum=75000, salary_target=150000, pay_period="monthly")
    profile = {**DEMO_PROFILE, "criteria": wanted.model_dump()}
    state = {"input": {"mode": "model", "posting": postings["agent"], "profile": profile},
             "profile_facts": DEMO_PROFILE["facts"]}
    output = graph.evaluate(state)
    assert output["assessment"]["outcome"] == "strong"
    assert (output["model_calls"], output["input_tokens"], output["output_tokens"]) == (1, 6, 2)
    (_, prompt), (_, payload) = sent[0]
    data = json.loads(payload)
    assert data["search_criteria"] == wanted.model_dump(exclude={"salary_target", "pay_period"})
    assert data["residence_country"] == "Brazil"
    # The instructions stay generic. Any role named in them would override the criteria.
    for term in wanted.titles + wanted.skills + SearchCriteria().titles + SearchCriteria().avoid:
        assert term.casefold() not in prompt.casefold()


def test_ungrounded_model_output_raises_so_the_worker_retries(monkeypatch, postings):
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", model_reply(None)[1])
    state = {"input": {"mode": "model", "posting": postings["agent"], "profile": DEMO_PROFILE}, "profile_facts": []}
    with pytest.raises(ValueError):
        graph.evaluate(state)


def test_local_payroll_requires_opt_in_and_a_posting_quote(monkeypatch, postings):
    duty = "Build and own production agent orchestration"
    terms = "Contratação exclusivamente CLT no Brasil."
    posting = {**postings["agent"], "description": duty + "\n" + terms}
    parsed = dict(outcome="strong", reason="Owns agent orchestration.", uncertainties=[],
                  evidence=[{"quote": duty, "fact_ids": ["agents"]}], primary_work="target", requirements_fit="met",
                  central_duty=duty, review_question=None, eligibility=UNKNOWN_ELIGIBILITY,
                  local_payroll_quote=terms)
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", model_reply(parsed)[1])

    def assess(exclude):
        return graph.evaluate({
            "input": {"posting": posting, "profile": {**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "exclude_local_payroll": exclude}}},
            "profile_facts": DEMO_PROFILE["facts"],
        })["assessment"]

    assert assess(False)["outcome"] == "strong"
    assert assess(True)["evidence"][0]["quote"] == terms
    parsed["local_payroll_quote"] = "This line was invented."
    assert assess(True)["outcome"] == "strong"


@pytest.fixture
def classify_primary_work():
    primary = "Own the core service architecture."
    adjacent = "Lead adoption of agentic tooling."
    model = dict(outcome="plausible", reason="There is overlap with agent tooling.",
                 evidence=[{"quote": adjacent, "fact_ids": ["context"]}], uncertainties=[],
                 primary_work="target", requirements_fit="gaps", central_duty=primary,
                 review_question=None, eligibility=UNKNOWN_ELIGIBILITY)
    return lambda **updates: graph.grounded_model_result(
        model | updates, primary + "\n" + adjacent, DEMO_PROFILE["facts"],
    )


@pytest.mark.parametrize(("primary", "outcome"), [("target", "plausible"), ("other", "excluded"), ("unclear", "needs_review")])
def test_primary_work_decides_before_secondary_overlap(classify_primary_work, primary, outcome):
    result = classify_primary_work(primary_work=primary)
    assert result["outcome"] == outcome
    if primary == "other":
        assert result["evidence"] == [{"quote": "Own the core service architecture.", "fact_ids": []}]


def test_review_question_requires_cited_profile_experience(classify_primary_work):
    question = "Can you travel weekly?"
    assert classify_primary_work(outcome="needs_review", review_question=question)["review_question"] == question
    assert classify_primary_work(outcome="needs_review")["outcome"] == "plausible"
    result = classify_primary_work(outcome="needs_review", review_question=question, evidence=[])
    assert result["outcome"] == "needs_review"
    assert result["requirements_fit"] == "unknown"
    assert "review_question" not in result


def test_reported_primary_duty_requires_a_posting_quote(classify_primary_work):
    with pytest.raises(ValueError, match="primary duty"):
        classify_primary_work(central_duty="Own a different output.")


@pytest.mark.parametrize("evidence", [[], [{"quote": "Invented reason", "fact_ids": []}]])
def test_uncited_exclusion_returns_needs_review(classify_primary_work, evidence):
    assert classify_primary_work(outcome="excluded", evidence=evidence)["outcome"] == "needs_review"


def test_grounded_exclusion_survives_unclear_primary_work(classify_primary_work):
    assert classify_primary_work(primary_work="unclear", outcome="excluded")["outcome"] == "excluded"


def test_gaps_require_a_cited_profile_fact(classify_primary_work):
    assert classify_primary_work()["requirements_fit"] == "gaps"
    with pytest.raises(ValueError, match="cited profile fact"):
        classify_primary_work(evidence=[{"quote": "Lead adoption of agentic tooling.", "fact_ids": []}])


@pytest.mark.parametrize(("published", "quote", "maximum", "period", "period_quote", "pay_fit"), [
    ("Base salary is USD 96,000 p.a.", None, "96,000", "year", "p.a.", "below_minimum"),
    ("The salary range is $4,500 – $6,000 per month (Gross in USD).", None, "6,000", "month", "per month", "below_minimum"),
    ("Base salary is USD 80k to 105k annually.", None, "105k", "year", "annually", "below_minimum"),
    ("Base salary is 105,000 US dollars per year.", None, "105,000", "year", "per year", "below_minimum"),
    ("Salary of $8,000 to $11,000 USD per month.", None, "11,000", "month", "per month", "at_or_above_minimum"),
    ("The total compensation range is $90,000 - $105,000 annually.", None, "105,000", "year", "annually", "unknown"),
    ("Salary starts at USD 4,500 per month.", None, "4,500", "month", "per month", "unknown"),
    ("Base salary is USD 5,000+ monthly.", None, None, None, None, "unknown"),
    ("Base salary is more than USD 5,000 per month.", None, None, None, None, "unknown"),
    ("Base salary is up to US$8,000 monthly.", None, "8,000", "month", "monthly", "below_minimum"),
    ("Salary range is $5,000–$12,000 USD per month.", "$5,000–$6,000 USD per month", "6,000", "month", "per month", "unknown"),
    ("Salary range is $5,000–$12,000 USD per month.", None, "5,000", "month", "per month", "unknown"),
    ("Base salary is USD 5,000.", None, "5,000", "month", "per month", "unknown"),
])
def test_grounded_prose_salary_is_compared_in_annual_usd(monkeypatch, postings, published, quote, maximum, period, period_quote, pay_fit):
    import json

    duty = "Build and own production agent orchestration"
    location = "Location: São Paulo, Brazil (remote)."
    posting = {**postings["agent"], "location": "São Paulo, Brazil", "workplace": "remote",
               "description": f"{location}\n{duty}.\n{published}", "salary": "Not disclosed", "salary_usd_max": None}
    seen, reviewer = model_reply(dict(
        outcome="strong", reason="Central production agent ownership.", uncertainties=[],
        evidence=[{"quote": duty, "fact_ids": ["agents"]}], primary_work="target", requirements_fit="met", central_duty=duty,
        review_question=None, eligibility={**UNKNOWN_ELIGIBILITY, "remote": {
            "status": "eligible", "quote": location, "source": 0}},
        pay={"quote": quote or published, "maximum": maximum, "period": period, "period_quote": period_quote} if maximum else None),
        confirmed=not published.startswith("Salary starts at"))
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", reviewer)
    state = {"input": {"mode": "model", "posting": posting, "profile": DEMO_PROFILE},
             "profile_facts": DEMO_PROFILE["facts"]}
    output = graph.evaluate(state)
    excluded = pay_fit == "below_minimum"
    assert output["assessment"]["outcome"] == ("excluded" if excluded else "strong")
    if excluded:
        assert output["assessment"]["evidence"][0]["quote"] == published
    assert output["assessment"]["pay_fit"] == pay_fit
    context = json.loads(seen[0][1][1])
    assert context["workplace"] == "remote" and context["advertised_location"] == "São Paulo, Brazil"


@pytest.mark.parametrize("metadata", [{"timeType": "Full time"}, {"employmentType": "Temporary"}, {}])
def test_ambiguous_employment_labels_do_not_exclude_contract_seekers(postings, metadata):
    profile = {**DEMO_PROFILE, "criteria": {"employment_types": ["contract"]}}
    posting = {**postings["data"], "description": "Employment type: Full-time\nEngaged as an independent contractor.",
               "board_employment": posting_employment(metadata)}
    assert facts_gate(posting, profile) is None


def test_assessment_gets_the_entire_structured_profile(monkeypatch, postings):
    facts = [{"id": f"skill-{index}", "text": f"Skill {index}"} for index in range(20)]
    facts.append({"id": "existing-duty", "text": "Built Snowflake pipelines."})
    role = {"id": "role", "title": "Data Engineer", "company": "Example", "location": "Remote",
            "period": "2016 – 2025", "responsibilities": ["Built Snowflake pipelines."]}
    other_role = {"id": "other", "title": "Engineer", "company": "Other", "location": "Brazil",
                  "period": "2010 – 2015", "responsibilities": ["Built Snowflake pipelines."]}
    profile = {**DEMO_PROFILE, "facts": facts, "work_history": [role, other_role],
               "education": [{"id": "degree", "name": "Computer Science", "organization": "Example University"}],
               "certifications": [{"id": "cert", "name": "Cloud Architecture", "organization": "Example Institute"}]}
    posting = {**postings["data"], "description": "Own data engineering. Requires eight years of data engineering."}
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    sent, reviewer = model_reply(dict(
        outcome="strong", reason="The candidate meets the experience requirement.",
        evidence=[{"quote": "Own data engineering.", "fact_ids": ["existing-duty"]}],
        uncertainties=[], primary_work="target", requirements_fit="met", central_duty="Own data engineering.",
        review_question=None, eligibility=UNKNOWN_ELIGIBILITY,
    ))
    monkeypatch.setattr(graph, "reviewer", reviewer)
    output = graph.assess({"input": {"posting": posting, "profile": profile, "mode": "model"}})
    assert output["result"]["outcome"] == "strong"
    assert output["profile_facts"] == [facts[-1]]
    payload = sent[0][-1][1]
    data = json.loads(payload)
    assert data["work_history"] == [
        {**{key: value for key, value in item.items() if key != "responsibilities"},
         "responsibility_fact_ids": ["existing-duty"]} for item in (role, other_role)
    ]
    assert payload.count("Built Snowflake pipelines.") == 1
    assert data["education"] == profile["education"]
    assert data["certifications"] == profile["certifications"]
    assert data["candidate_languages"] == profile["languages"]
    assert data["profile_facts"][:len(facts)] == facts
    assert data["profile_facts"][len(facts)]["text"] == "Work: Data Engineer · Example · Remote · 2016 – 2025"
