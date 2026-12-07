import json
from contextvars import ContextVar
from datetime import date

import httpx
import pytest
from openai import RateLimitError

from tests.screening_cases import DEMO_PROFILE, screening_postings
from rolewatch import graph, screening_facts
from rolewatch.graph import facts_gate
from rolewatch.paid_usage import PaidUsageLimit
from rolewatch.boards import posting_employment
from rolewatch.screening_facts import quoted_annual_maximum
from rolewatch.telemetry import LIFETIME_BUDGET_ERROR


@pytest.fixture
def postings():
    return {posting["key"]: posting for posting in screening_postings()}


def test_known_low_annual_pay_is_excluded(postings):
    lowpay = facts_gate(postings["lowpay"], DEMO_PROFILE)
    assert lowpay["outcome"] == "excluded"
    assert lowpay["pay_fit"] == "below_minimum"
    assert lowpay["exclusion_basis"] == "criteria"


def test_missing_eligibility_and_pay_preserve_candidate(postings):
    assert facts_gate(postings["ambiguous"], DEMO_PROFILE) is None
    assert facts_gate(postings["data"], DEMO_PROFILE) is None
    assert facts_gate(postings["modest"], DEMO_PROFILE) is None
    assert facts_gate({**postings["data"], "salary_cap": {"currency": "USD", "annual_maximum": 85000}}, DEMO_PROFILE) is None


@pytest.mark.parametrize("remote_option", [False, True])
def test_posting_wide_mode_yields_to_a_grounded_remote_alternative(remote_option):
    posting = {"title": "Data Engineer", "url": "https://example.test/work", "workplace": "hybrid",
               "description": "Candidates in Brazil can work fully remotely." if remote_option else "Build production pipelines.",
               "source_facts": {"workplace": [{"value": "hybrid", "source": "workplaceType"}]}}
    options = [graph.WorkOption(arrangement="remote", status="eligible", source=0, quote=posting["description"])] if remote_option else []
    eligibility = graph.Eligibility(**UNKNOWN_ELIGIBILITY, work_options=options)
    criteria = {**DEMO_PROFILE["criteria"], "residence": "BR", "work_arrangements": ["remote"]}
    card = graph.eligibility_result(graph.result("plausible", "The work fits."), eligibility, criteria, graph.posting_sources(posting), posting["description"])
    assert card["location_scope"] == ("eligible" if remote_option else "unknown")
    assert card["outcome"] == "plausible"


def test_archived_smartrecruiters_nonremote_flag_does_not_prove_onsite_only():
    posting = {"url": "https://jobs.smartrecruiters.com/Example/123", "description": "Build data pipelines.",
               "source_facts": {"workplace": [{"value": "onsite", "source": "location.remote"}]}}
    eligibility = graph.Eligibility(**UNKNOWN_ELIGIBILITY, work_options=[
        {"arrangement": "hybrid", "status": "unavailable", "source": 0, "quote": "onsite"},
    ])
    criteria = {"residence": "BR", "work_arrangements": ["hybrid"]}
    card = graph.eligibility_result(graph.result("plausible", "The work fits."), eligibility, criteria, graph.posting_sources(posting), posting["description"])
    assert card["outcome"] == "plausible"
    assert card["location_scope"] == "unknown"


@pytest.mark.parametrize(("amount", "maximum"), [("160 thousand", 160000), ("0.16 million", 160000), ("160k", 160000)])
def test_quoted_cap_uses_the_full_numeric_unit(amount, maximum):
    line = f"Base salary is USD {amount} per year."
    pay = graph.PayFinding(quote=line, maximum=amount, period="year", period_quote="per year")
    assert quoted_annual_maximum(pay, line, "USD") == maximum
    incomplete = pay.model_copy(update={"maximum": amount.split()[0]})
    if incomplete.maximum != amount:
        assert quoted_annual_maximum(incomplete, line, "USD") is None


def test_model_selects_the_applicable_ashby_pay_tier(monkeypatch, postings):
    title = "Brazil - Remote: USD 130000 - 160000 per year"
    description = "Build and own production agent orchestration\nLATAM: USD 80000 - 95000 per year\n" + title
    posting = {**postings["agent"], "description": description, "salary_cap": None}
    _, create_model = model_reply(dict(outcome="strong", reason="Production agent ownership.", uncertainties=[],
        evidence=[{"quote": "Build and own production agent orchestration", "fact_ids": ["agents"]}],
        primary_work="target", requirements_fit="met", central_duty="Build and own production agent orchestration",
        eligibility=UNKNOWN_ELIGIBILITY, pay={"quote": title, "maximum": "160000", "period": "year", "period_quote": "per year"}))
    monkeypatch.setattr(graph, "structured_model", create_model)
    profile = {**DEMO_PROFILE, "criteria": {"pay_currency": "USD", "salary_minimum": 144000}}
    assert graph.evaluate({"input": {"posting": posting, "profile": profile}, "profile_facts": profile["facts"]})["assessment"]["outcome"] == "strong"


def test_posting_language_filter_is_opt_in(postings):
    description = (
        "Buscamos uma pessoa para desenvolver soluções sustentáveis para nossos clientes. "
        "Você terá a oportunidade de atuar com uma equipe colaborativa e construir novas ferramentas. "
        "Conheça nossos benefícios e participe do processo seletivo."
    )
    posting = {**postings["data"], "description": description}
    assert facts_gate(posting, DEMO_PROFILE) is None

    language = {**DEMO_PROFILE, "criteria": {"excluded_posting_languages": ["pt"]}}
    excluded = facts_gate(posting, language)
    assert "language" in excluded["reason"]
    assert excluded["exclusion_basis"] == "criteria"
    assert facts_gate({**posting, "description": "Descrição em português"}, language) is None


def test_empty_language_probabilities_leave_the_posting_eligible(monkeypatch, postings):
    from types import SimpleNamespace

    detector = screening_facts.language_detector().create()
    detector.langprob = [1 / len(detector.langlist)] * len(detector.langlist)
    monkeypatch.setattr(screening_facts, "language_detector", lambda: SimpleNamespace(create=lambda: detector))
    posting = {**postings["data"], "description": "Build reliable data pipelines for internal analytics teams. " * 3}
    profile = {**DEMO_PROFILE, "criteria": {"excluded_posting_languages": ["pt"]}}
    assert detector.get_probabilities() == []
    assert facts_gate(posting, profile) is None


UNKNOWN_ELIGIBILITY = {
    "employer": {"country": None, "quote": None, "source": None},
}


@pytest.mark.parametrize("location_scope", ["eligible", "excluded"])
def test_title_only_brief_screens_work_and_eligibility(monkeypatch, postings, location_scope):
    duty = "Build and maintain data pipelines."
    restriction = "Remote within Brazil." if location_scope == "eligible" else "Remote within Canada only."
    posting = {**postings["data"], "description": f"{duty} {restriction}"}
    profile = {"criteria": {"titles": ["Data Engineer"], "residence": "BR"}, "facts": [], "languages": []}
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    sent, model = model_reply(dict(
        outcome="strong", reason="Matches the target work.", uncertainties=[],
        evidence=[{"quote": duty, "fact_ids": []}], primary_work="target", central_duty=duty,
        requirements_fit="met", eligibility={**UNKNOWN_ELIGIBILITY, "work_options": [
            {"arrangement": None, "status": location_scope, "quote": restriction, "source": 0},
        ]},
    ))
    monkeypatch.setattr(graph, "structured_model", model)
    output = graph.build_graph().invoke({"input": {"posting": posting, "profile": profile, "mode": "model"}})
    assert len(sent) == 1
    decision = output["result"]
    assert (decision["primary_work"], decision["requirements_fit"]) == ("target", "unknown")
    assert decision["location_scope"] == location_scope
    assert decision["outcome"] == ("excluded" if location_scope == "excluded" else "needs_review")


def model_reply(parsed, *, confirmed=True, conflict_confirmed=True):
    from types import SimpleNamespace

    sent = []

    def create_model(_name, schema, _prompt, *, timeout, include_raw):
        assert timeout == 40 and include_raw
        output = parsed
        if schema is graph.PayConfirmation:
            output = {"confirmed": confirmed}
        elif schema is graph.PreferenceConflictConfirmation:
            output = {"confirmed": conflict_confirmed}
        reply = {"raw": SimpleNamespace(usage_metadata={"input_tokens": 6, "output_tokens": 2}), "parsed": output}
        return SimpleNamespace(invoke=lambda messages: sent.append(messages) or reply)

    return sent, create_model


@pytest.mark.parametrize(("level_quote", "target_levels", "expected_level"), [
    ("Senior hands-on role.", [], {"level": "senior", "quote": "Senior hands-on role."}),
    ("Leads engineering across three teams.", ["staff_principal"], None),
], ids=["grounded-level-without-preferences", "ungrounded-level-with-preferences"])
def test_screening_uses_the_brief_and_keeps_level_evidence_independent(
    monkeypatch, postings, level_quote, target_levels, expected_level,
):
    import json
    from rolewatch.criteria import SearchCriteria

    quote = "Build and own production agent orchestration"
    sent, create_model = model_reply(dict(
        outcome="strong", reason="Central production agent ownership.", uncertainties=[],
        evidence=[{"quote": quote, "fact_ids": ["agents"]}],
        primary_work="target", requirements_fit="met", central_duty=quote, eligibility=UNKNOWN_ELIGIBILITY,
        role_level={"level": "senior", "quote": level_quote}))
    monkeypatch.setattr(graph, "structured_model", create_model)
    wanted = SearchCriteria(titles=["Site Reliability Engineer"], skills=["Incident response"], avoid=["Agent runtimes"],
                            employment_types=["part-time"], salary_minimum=75000, salary_target=150000, pay_period="monthly",
                            preferred_employers=["Discovery-only Preference"], target_levels=target_levels)
    profile = {**DEMO_PROFILE, "criteria": wanted.model_dump()}
    employment = posting_employment({"employmentType": "Full-time"})
    posting = {**postings["agent"], "board_employment": employment}
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    output = graph.build_graph().invoke({"input": {"mode": "model", "posting": posting, "profile": profile}})
    assert output["result"]["outcome"] == "strong"
    assert output["result"]["requirements_fit"] == "met"
    assert output["result"].get("role_level") == expected_level
    assert (output["model_calls"], output["input_tokens"], output["output_tokens"]) == (1, 6, 2)
    (system, prompt), (_, payload) = sent[0]
    assert payload.count(json.dumps(posting["description"])[1:-1]) == 1
    context = json.loads(payload)
    assert context["search_criteria"] == wanted.model_dump(exclude={"pay_period", "preferred_employers", "target_levels"})
    assert context["advertised_employment"] == employment
    # The instructions stay generic. Any role named in them would override the criteria.
    for term in wanted.titles + wanted.skills + SearchCriteria().titles + SearchCriteria().avoid:
        assert term.casefold() not in prompt.casefold()


def test_missing_model_output_raises_so_the_worker_retries(monkeypatch, postings):
    monkeypatch.setattr(graph, "structured_model", model_reply(None)[1])
    state = {"input": {"mode": "model", "posting": postings["agent"], "profile": DEMO_PROFILE}, "profile_facts": []}
    with pytest.raises(ValueError):
        graph.evaluate(state)


@pytest.mark.parametrize(("authorized", "expected"), [(["BR"], "excluded"), (["US"], "strong"), ([], "strong")])
def test_citizenship_requirement_checks_declared_work_authorization(monkeypatch, postings, authorized, expected):
    duty = "Build and own production agent orchestration"
    terms = "U.S. citizenship is required for this opening."
    posting = {**postings["agent"], "description": f"{duty}.\n{terms}"}
    parsed = dict(outcome="strong", reason="Owns agent orchestration.", uncertainties=[],
                  evidence=[{"quote": duty, "fact_ids": ["agents"]}], primary_work="target", requirements_fit="met",
                  central_duty=duty, eligibility=UNKNOWN_ELIGIBILITY,
                  requirement_conflicts=[{"kind": "work_authorization", "country": "US", "quote": terms}])
    sent, create_model = model_reply(parsed)
    monkeypatch.setattr(graph, "structured_model", create_model)
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    profile = {**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "authorized": authorized}}
    output = graph.build_graph().invoke({"input": {"posting": posting, "profile": profile}})
    assert output["result"]["outcome"] == expected
    assert len(sent) == (2 if expected == "excluded" else 1)


def test_local_payroll_requires_opt_in_and_a_posting_quote(monkeypatch, postings):
    duty = "Build and own production agent orchestration"
    terms = "Contratação exclusivamente CLT no Brasil."
    posting = {**postings["agent"], "description": duty + "\n" + terms}
    parsed = dict(outcome="strong", reason="Owns agent orchestration.", uncertainties=[],
                  evidence=[{"quote": duty, "fact_ids": ["agents"]}], primary_work="target", requirements_fit="met",
                  central_duty=duty, eligibility=UNKNOWN_ELIGIBILITY,
                  local_payroll_quote=terms)
    monkeypatch.setattr(graph, "structured_model", model_reply(parsed)[1])

    def assess(exclude):
        return graph.evaluate({
            "input": {"posting": posting, "profile": {**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "exclude_local_payroll": exclude}}},
            "profile_facts": DEMO_PROFILE["facts"],
        })["assessment"]

    assert assess(False)["outcome"] == "strong"
    excluded = assess(True)
    assert excluded["evidence"][0]["quote"] == terms
    assert excluded["exclusion_basis"] == "criteria"
    parsed["local_payroll_quote"] = "This line was invented."
    assert assess(True)["outcome"] == "strong"


@pytest.mark.parametrize(("grounded", "already_answered"), [(True, False), (False, False), (True, True)])
def test_profile_question_requires_a_grounded_unanswered_requirement(grounded, already_answered):
    duty = "Build and operate data platforms."
    requirement = "Production API maintenance is required."
    experience = "maintaining production APIs"
    facts = DEMO_PROFILE["facts"].copy()
    if already_answered:
        facts.append({"id": graph.experience_fact_id(experience), "text": f"No experience with {experience}."})
    model = dict(
        outcome="needs_review", reason="The API maintenance requirement is unresolved.", uncertainties=[],
        evidence=[{"quote": duty, "fact_ids": ["context"]}], primary_work="target", requirements_fit="unknown",
        central_duty=duty, eligibility=UNKNOWN_ELIGIBILITY,
        profile_question={"experience": experience, "quote": requirement if grounded else "Invented requirement"},
    )

    assessment = graph.grounded_model_result(model, f"{duty}\n{requirement}", facts)

    assert assessment["outcome"] == "needs_review"
    if grounded and not already_answered:
        assert assessment["profile_question"] == {
            "experience": experience, "quote": requirement, "fact_id": graph.experience_fact_id(experience),
        }
    else:
        assert "profile_question" not in assessment


def test_primary_work_decides_before_overlap_and_match_needs_evidence():
    primary = "领导团队"  # Lead a team.
    adjacent = "带领团队采用智能体工具。"
    model = dict(outcome="plausible", reason="There is overlap with agent tooling.",
                 evidence=[{"quote": adjacent, "fact_ids": ["context"]}], uncertainties=[],
                 primary_work="target", requirements_fit="gaps", central_duty=primary,
                 eligibility=UNKNOWN_ELIGIBILITY)
    assess = lambda **updates: graph.grounded_model_result(model | updates, primary + "\n" + adjacent, DEMO_PROFILE["facts"])

    assert assess()["outcome"] == "plausible"
    assert assess()["requirements_fit"] == "gaps"
    other = assess(primary_work="other")
    assert other["outcome"] == "excluded"
    assert other["evidence"] == [{"quote": primary, "fact_ids": []}]
    assert assess(primary_work="other", outcome="excluded", requirements_fit="conflict") == other
    assert assess(primary_work="other", central_duty="Invented duty")["outcome"] == "needs_review"
    assert assess(primary_work="unclear")["outcome"] == "needs_review"

    assert assess(outcome="needs_review")["outcome"] == "needs_review"

    assert assess(evidence=[{"quote": adjacent, "fact_ids": []}])["outcome"] == "needs_review"
    ungrounded = assess(evidence=[{"quote": "Invented reason", "fact_ids": ["context"]}])
    assert ungrounded["outcome"] == "needs_review"
    assert ungrounded["primary_work"] == "target"
    assert ungrounded["requirements_fit"] == "unknown"
    assert ungrounded["evidence"] == []


def test_model_evidence_matches_across_case_and_whitespace_and_drops_bad_citations():
    duty = "Own the production\n  retrieval service."
    quote = "own the production retrieval service."
    model = dict(outcome="strong", reason="Owns production retrieval.", uncertainties=[],
                 evidence=[{"quote": quote, "fact_ids": ["context"]},
                           {"quote": "Own the production search service.", "fact_ids": ["context"]},
                           {"quote": quote, "fact_ids": ["unknown"]}],
                 primary_work="target", requirements_fit="met", central_duty=quote,
                 eligibility=UNKNOWN_ELIGIBILITY)
    card = graph.grounded_model_result(model, duty, DEMO_PROFILE["facts"])

    assert card["outcome"] == "strong"
    assert card["central_duty"] == duty
    assert card["evidence"] == [{"quote": duty, "fact_ids": ["context"]}]


@pytest.mark.parametrize(("finding", "confirm", "known_missing", "expected"), [
    (None, True, False, "needs_review"),
    ({"quote": "Invented mandatory experience.", "fact_ids": ["context"]}, True, False, "needs_review"),
    ({"quote": "Clinical data experience is required.", "fact_ids": ["unknown"]}, True, False, "needs_review"),
    ({"quote": "Clinical data experience is required.", "fact_ids": ["context"]}, False, False, "needs_review"),
    ({"quote": "Clinical data experience is required.", "fact_ids": ["context"]}, False, True, "needs_review"),
    ({"quote": "Clinical data experience is required.", "fact_ids": ["context"]}, True, False, "excluded"),
    pytest.param({"quote": "Clinical data experience is required.", "fact_ids": ["context"]}, None, False,
                 "needs_review", id="lifetime-cap-during-confirmation"),
])
def test_profile_exclusion_requires_verified_mandatory_conflict(monkeypatch, postings, finding, confirm, known_missing, expected):
    import json

    duty = "Build and own production agent orchestration."
    requirement = "Clinical data experience is required."
    posting = {**postings["agent"], "description": f"{duty}\n{requirement}"}
    fact = {"id": "context", "text": "I have never worked with clinical data."}
    profile = {**DEMO_PROFILE, "facts": [fact], "missing_skills": ["clinical data"] if known_missing else []}
    seen, create_model = model_reply(dict(
        outcome="excluded", reason="The required clinical experience is missing.", uncertainties=[],
        evidence=[{"quote": duty, "fact_ids": ["context"]}], primary_work="target", requirements_fit="conflict",
        central_duty=duty, eligibility=UNKNOWN_ELIGIBILITY, qualification_conflict=finding,
        preference_conflicts=[{"kind": "missing_skill", "preference": "clinical data", "quote": requirement}] if known_missing else [],
    ), conflict_confirmed=confirm)
    monkeypatch.setattr(graph, "structured_model", create_model)
    monkeypatch.setattr(graph, "exa_configured", lambda: False)
    if confirm is None:
        def guard():
            if seen:
                raise PaidUsageLimit("Lifetime budget reached", None, reason=LIFETIME_BUDGET_ERROR)

        monkeypatch.setattr(graph, "screening_call_guard", ContextVar("screening_call_guard", default=guard))
    output = graph.build_graph().invoke({"input": {"posting": posting, "profile": profile}})
    result = output["result"]

    assert result["outcome"] == expected
    valid = finding == {"quote": requirement, "fact_ids": ["context"]}
    assert len(seen) == (2 if valid and confirm is not None else 1)
    if confirm is None:
        assert output["screening_issues"] == [LIFETIME_BUDGET_ERROR]
    elif valid and not known_missing:
        verification = json.loads(seen[1][1][1])
        assert verification["quote"] == requirement
        assert verification["profile_facts"] == [fact]
    if expected == "excluded":
        assert result["requirements_fit"] == "conflict"
        assert result["evidence"] == [{"quote": requirement, "fact_ids": ["context"], "source_url": posting["url"]}]
    else:
        assert result["requirements_fit"] == "unknown"


@pytest.mark.parametrize(("published", "quote", "maximum", "period", "period_quote", "pay_fit", "budget_error"), [
    ("Base salary is USD 96,000 p.a.", None, "96,000", "year", "p.a.", "below_minimum", None),
    pytest.param("Base salary is USD 96,000 p.a.", None, "96,000", "year", "p.a.", "unknown",
                 PaidUsageLimit("Daily call limit reached.", date(2026, 1, 1)), id="budget-exhausted"),
    pytest.param("Base salary is USD 96,000 p.a.", None, "96,000", "year", "p.a.", "unknown",
                 ValueError("Invalid pay confirmation"), id="pay-confirmation-unavailable"),
    pytest.param("Base salary is USD 96,000 p.a.", None, "96,000", "year", "p.a.", "unknown",
                 RateLimitError("Quota exhausted", response=httpx.Response(429, request=httpx.Request(
                     "POST", "https://api.openai.com/v1/responses")), body={"code": "insufficient_quota"}), id="billing"),
    ("The salary range is $4,500 – $6,000 per month (Gross in USD).", None, "6,000", "month", "per month", "below_minimum", None),
    ("Base salary is USD 80k to 105k annually.", None, "105k", "year", "annually", "below_minimum", None),
    pytest.param("Analytics Engineer Level 2: USD 60000 - 80000 per year", "80000", "80000", "year", "per year",
                 "below_minimum", None, id="uses-the-complete-published-line-for-a-short-quote"),
    ("Alternate EUR 150000: USD 60000 - 80000 per year", None, "80000", "year", "per year", "unknown", None),
    ("Analytics Engineer Level 2: USD 60000 - EUR 80000 per year", None, "80000", "year", "per year", "unknown", None),
    ("Analytics Engineer Level 2: USD 60000 - 100000 GBP per year", None, "100000", "year", "per year", "unknown", None),
    ("Analytics Engineer Level 2: USD 60000 - 100000 (GBP) per year", None, "100000", "year", "per year", "unknown", None),
    ("Analytics Engineer Level 2: USD 60000 - 80000 USD PER YEAR", None, "80000", "year", "PER YEAR", "below_minimum", None),
    ("Base salary is 105,000 US dollars per year.", None, "105,000", "year", "per year", "below_minimum", None),
    ("Salary of $8,000 to $11,000 USD per month.", None, "11,000", "month", "per month", "at_or_above_minimum", None),
    ("The total compensation range is $90,000 - $105,000 annually.", None, "105,000", "year", "annually", "unknown", None),
    ("Base salary is EUR 95,000 per year.", None, "95,000", "year", "per year", "unknown", None),
    ("Salary starts at USD 4,500 per month.", None, "4,500", "month", "per month", "unknown", None),
    ("Base salary is USD 5,000+ monthly.", None, None, None, None, "unknown", None),
    ("Base salary is more than USD 5,000 per month.", None, None, None, None, "unknown", None),
    ("Base salary is up to US$8,000 monthly.", None, "8,000", "month", "monthly", "below_minimum", None),
    ("Salary range is $5,000–$12,000 USD per month.", "$5,000–$6,000 USD per month", "6,000", "month", "per month", "unknown", None),
    ("Salary range is $5,000–$12,000 USD per month.", None, "5,000", "month", "per month", "unknown", None),
    ("Base salary is USD 5,000.", None, "5,000", "month", "per month", "unknown", None),
])
def test_grounded_prose_salary_is_compared_in_annual_usd(
    monkeypatch, postings, published, quote, maximum, period, period_quote, pay_fit, budget_error,
):
    import json

    duty = "Build and own production agent orchestration"
    location = "Location: São Paulo, Brazil (remote)."
    posting = {**postings["agent"], "location": "São Paulo, Brazil", "workplace": "remote",
               "description": f"{location}\n{duty}.\n{published}", "salary": "Not disclosed", "salary_cap": None}
    seen, create_model = model_reply(dict(
        outcome="strong", reason="Central production agent ownership.", uncertainties=[],
        evidence=[{"quote": duty, "fact_ids": ["agents"]}], primary_work="target", requirements_fit="met", central_duty=duty,
        eligibility={**UNKNOWN_ELIGIBILITY, "work_options": [{
            "arrangement": "remote", "status": "eligible", "quote": location, "source": 0}]},
        pay={"quote": quote or published, "maximum": maximum, "period": period, "period_quote": period_quote} if maximum else None,
        published_pay_quote=published),
        confirmed=not published.startswith("Salary starts at"))
    monkeypatch.setattr(graph, "structured_model", create_model)
    if budget_error:
        def reserve():
            if seen:
                raise budget_error

        monkeypatch.setattr(graph, "screening_call_guard", ContextVar("screening_call_guard", default=reserve))
    state = {"input": {"mode": "model", "posting": posting, "profile": DEMO_PROFILE},
             "profile_facts": DEMO_PROFILE["facts"]}
    output = graph.evaluate(state)
    if budget_error:
        assert len(seen) == 1
        issue = {ValueError: "pay_confirmation_unavailable", PaidUsageLimit: "pay_confirmation_deferred",
                 RateLimitError: "openai_billing"}[type(budget_error)]
        assert output["screening_issues"] == [issue]
    excluded = pay_fit == "below_minimum"
    assert output["assessment"]["outcome"] == ("excluded" if excluded else "strong")
    if excluded:
        assert output["assessment"]["evidence"][0]["quote"] == published
        verification = json.loads(seen[1][1][1])
        assert verification["quote"] == published
        assert verification["description"] == posting["description"]
        assert (verification["upper_amount"], verification["period"]) == (maximum, period)
    assert output["assessment"]["pay_fit"] == pay_fit
    context = json.loads(seen[0][1][1])
    assert context["workplace"] == "remote" and context["advertised_location"] == "São Paulo, Brazil"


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

    def invoke(_schema, _prompt, data):
        duty = next(fact for fact in data["profile_facts"] if fact["text"] == "Built Snowflake pipelines.")
        assert data["work_history"] == [
            {**{key: value for key, value in item.items() if key != "responsibilities"},
             "responsibility_fact_ids": [duty["id"]]} for item in (role, other_role)
        ]
        assert json.dumps(data).count("Built Snowflake pipelines.") == 1
        assert data["education"] == profile["education"]
        assert data["certifications"] == profile["certifications"]
        assert data["candidate_languages"] == profile["languages"]
        assert data["profile_facts"][:len(facts) - 1] == facts[:-1]
        assert duty["id"].startswith("work-")
        work_fact = next(fact for fact in data["profile_facts"] if fact["text"].startswith("Work: Data Engineer"))
        return {"parsed": dict(outcome="strong", reason="The candidate meets the experience requirement.",
                    evidence=[{"quote": "Requires eight years of data engineering.", "fact_ids": [work_fact["id"]]}],
                    uncertainties=[], primary_work="target", requirements_fit="met", central_duty="Own data engineering.",
                    eligibility=UNKNOWN_ELIGIBILITY)}, {}

    monkeypatch.setattr(graph, "invoke_screening", invoke)
    output = graph.assess({"input": {"posting": posting, "profile": profile, "mode": "model"}})
    assert output["result"]["outcome"] == "strong"
    assert output["profile_facts"][0]["text"] == "Work: Data Engineer · Example · Remote · 2016 – 2025"


@pytest.mark.parametrize(("currency", "expected"), [("EUR", True), ("USD", False), (None, False)])
def test_structured_pay_must_match_the_selected_currency(postings, currency, expected):
    posting = {**postings["data"], "salary": "EUR 70,000–80,000 per year",
               "salary_cap": {"currency": "EUR", "annual_maximum": 80000}}
    profile = {"criteria": {"pay_currency": currency, "salary_minimum": 90000}}
    assert bool(facts_gate(posting, profile)) is expected


@pytest.mark.parametrize(("line", "maximum", "period", "cadence", "annual"), [
    ("Salaire de 5.000,50 € par mois", "5.000,50", "month", "par mois", 60006),
    ("Salaire: EUR 40.000 à 50.000 par an", "50.000", "year", "par an", 50000),
])
def test_selected_currency_uses_localized_published_amounts_only(line, maximum, period, cadence, annual):
    pay = graph.PayFinding(quote=line, maximum=maximum, period=period, period_quote=cadence)
    assert quoted_annual_maximum(pay, line, "EUR") == annual
    assert quoted_annual_maximum(pay, line, "USD") is None
    assert quoted_annual_maximum(pay, line, None) is None


def test_currency_and_target_influence_pay_fit_without_a_minimum(monkeypatch, postings):
    duty = "Build and own production agent orchestration"
    posting = {**postings["agent"], "salary": "EUR 92,000 per year",
               "salary_cap": {"currency": "EUR", "annual_maximum": 92000}}
    _, create_model = model_reply(dict(outcome="strong", reason="Central production agent ownership.", uncertainties=[],
        evidence=[{"quote": duty, "fact_ids": ["agents"]}], primary_work="target", requirements_fit="met",
        central_duty=duty, eligibility=UNKNOWN_ELIGIBILITY))
    monkeypatch.setattr(graph, "structured_model", create_model)
    profile = {**DEMO_PROFILE, "criteria": {"pay_currency": "EUR"}}
    for target, expected in ((None, "preferred_currency"), (90000, "at_or_above_target"), (95000, "preferred_currency")):
        profile["criteria"]["salary_target"] = target
        output = graph.evaluate({"input": {"posting": posting, "profile": profile}, "profile_facts": profile["facts"]})
        assert output["assessment"]["pay_fit"] == expected
        assert output["assessment"]["outcome"] == "strong"


@pytest.mark.parametrize(("kind", "preference", "quote", "primary_work", "expected"), [
    ("missing_skill", "cloud platform", "Proficiency with Cloud Platform pipelines is required.", "target", "excluded"),
    ("missing_skill", "cloud platform", "Cloud Platform experience is a plus.", "target", "needs_review"),
    ("missing_skill", "cloud platform", "Cloud Platform experience is a plus.", "other", "excluded"),
    ("missing_skill", "other platform", "Proficiency with Cloud Platform pipelines is required.", "target", "plausible"),
    ("required_duty", "on-call", "Join the on-call rotation.", "target", "excluded"),
])
def test_screening_checks_preferences_when_the_work_could_fit(monkeypatch, postings, kind, preference, quote, primary_work, expected):
    duty = "Own the team's incident response rotation."
    required = "Proficiency with Cloud Platform pipelines is required."
    optional = "Cloud Platform experience is a plus."
    finding = {"kind": kind, "preference": preference, "quote": quote}
    parsed = dict(outcome="excluded" if quote == optional else "plausible", reason="The model assessed the candidate's skills.",
                  evidence=[{"quote": duty, "fact_ids": ["agents"]}], uncertainties=[],
                  primary_work=primary_work, requirements_fit="gaps", central_duty=duty,
                  eligibility=UNKNOWN_ELIGIBILITY,
                  preference_conflicts=[finding])
    sent, create_model = model_reply(parsed, conflict_confirmed=quote != optional)
    monkeypatch.setattr(graph, "structured_model", create_model)
    profile = {**DEMO_PROFILE, "missing_skills": ["Cloud Platform"],
               "criteria": {**DEMO_PROFILE["criteria"], "avoid": ["incident operations"], "avoid_required_duties": ["on-call"]}}
    posting = {**postings["agent"], "description": "\n".join(dict.fromkeys([duty, required, quote]))}
    state = {"input": {"posting": posting, "profile": profile}, "profile_facts": DEMO_PROFILE["facts"]}
    if expected == "excluded":
        pay = "Base salary is USD 96,000 p.a."
        posting.update(description=f"{posting['description']}\n{pay}", salary="Not disclosed", salary_cap=None)
        parsed["pay"] = {"quote": pay, "maximum": "96,000", "period": "year", "period_quote": "p.a."}

    if primary_work == "other":
        def reserve():
            if sent:
                raise PaidUsageLimit("Daily call limit reached.", date(2026, 1, 1))

        monkeypatch.setattr(graph, "screening_call_guard", ContextVar("screening_call_guard", default=reserve))

    output = graph.evaluate(state)
    card = output["assessment"]
    assert card["outcome"] == expected
    if primary_work == "other":
        assert card["exclusion_basis"] == "criteria"
        assert card["evidence"] == [{"quote": duty, "fact_ids": []}]
        assert len(sent) == 1
        assert output["screening_issues"] == []
    elif expected == "excluded":
        assert len(sent) == 2
        assert card["preference_conflict"]["quote"] == quote
        assert card["evidence"][0]["quote"] == quote
        parsed["pay"] = None
        parsed["preference_conflicts"] = []
        state["input"]["preference_conflict"] = card["preference_conflict"]
        assert graph.evaluate(state)["assessment"]["outcome"] == "excluded"
        state["input"]["profile"] = {**profile, "missing_skills": [],
                                     "criteria": {**profile["criteria"], "avoid": [], "avoid_required_duties": []}}
        assert graph.evaluate(state)["assessment"]["outcome"] == "plausible"
        if kind == "missing_skill":
            state["input"] = {"posting": posting, "profile": profile}
            parsed["preference_conflicts"] = [finding]
            invoke = graph.invoke_screening

            def model(schema, *args):
                if schema is graph.PreferenceConflictConfirmation:
                    raise PaidUsageLimit("Daily limit", date.today())
                return invoke(schema, *args)

            monkeypatch.setattr(graph, "invoke_screening", model)
            with pytest.raises(PaidUsageLimit):
                graph.evaluate(state)


def test_review_content_keeps_hiring_terms_outside_verified_boilerplate():
    body = ("Own production data pipelines that ingest several source feeds and serve analytical models. "
            "Diagnose failures across distributed systems and communicate tradeoffs to business stakeholders.")
    perk = "A learning budget is available."
    ignored = [graph.BoilerplateBlock(first=perk, last=perk)]
    original = graph.review_content(body, ignored)
    assert graph.review_content(f"{body}\n{perk}", ignored) == original
    assert graph.review_content(f"Six-month contract for Client Alpha.\n{body}\n{perk}", ignored) != original
