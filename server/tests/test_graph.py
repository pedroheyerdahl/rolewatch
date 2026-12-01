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


UNKNOWN_ELIGIBILITY = {
    "remote": {"status": "unknown", "quote": None, "source": None},
    "employer": {"country": None, "quote": None, "source": None},
}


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
        primary_work="target", central_duty=quote, review_question=None, eligibility=UNKNOWN_ELIGIBILITY))
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", reviewer)
    wanted = SearchCriteria(titles=["Site Reliability Engineer"], skills=["Incident response"], avoid=["Agent runtimes"])
    profile = {**DEMO_PROFILE, "criteria": wanted.model_dump()}
    state = {"input": {"mode": "model", "posting": postings["agent"], "profile": profile},
             "profile_facts": DEMO_PROFILE["facts"]}
    output = graph.evaluate(state)
    assert output["assessment"]["outcome"] == "strong"
    assert (output["model_calls"], output["input_tokens"], output["output_tokens"]) == (1, 6, 2)
    (system, prompt), (_, payload) = sent[0]
    assert json.loads(payload)["search_criteria"] == wanted.model_dump()
    # The instructions stay generic. Any role named in them would override the criteria.
    for term in wanted.titles + wanted.skills + SearchCriteria().titles + SearchCriteria().avoid:
        assert term.casefold() not in prompt.casefold()


def test_ungrounded_model_output_raises_so_the_worker_retries(monkeypatch, postings):
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", model_reply(None)[1])
    state = {"input": {"mode": "model", "posting": postings["agent"], "profile": DEMO_PROFILE}, "profile_facts": []}
    with pytest.raises(ValueError):
        graph.evaluate(state)


def test_primary_work_decides_before_overlap_and_review_needs_a_question_and_evidence():
    primary = "Own the core service architecture."
    adjacent = "Lead adoption of agentic tooling."
    model = dict(outcome="plausible", reason="There is overlap with agent tooling.",
                 evidence=[{"quote": adjacent, "fact_ids": ["context"]}], uncertainties=[],
                 primary_work="target", central_duty=primary, review_question=None, eligibility=UNKNOWN_ELIGIBILITY)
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


@pytest.mark.parametrize(("published", "quote", "excluded"), [
    ("The salary range is $4,500 – $6,000 per month (Gross in USD).", None, True),
    ("Base salary is USD 80k to 105k annually.", None, True),
    ("Base salary is 105,000 US dollars per year.", None, True),
    ("Salary of $8,000 to $9,000 USD per month.", None, False),
    ("The total compensation range is $90,000 - $105,000, plus equity.", None, False),
    ("Salary starts at USD 4,500 per month.", None, False),
    ("Base salary is USD 5,000+ monthly.", None, False),
    ("Base salary is more than USD 5,000 per month.", None, False),
    ("Base salary is up to US$8,000 monthly.", None, True),
    ("Salary range is $5,000 USD–$12,000 per month.", "$5,000 USD", False),
    ("Salary range is $5,000–$12,000 USD per month.", "$5,000–$6,000 USD per month", False),
])
def test_grounded_prose_salary_is_compared_in_annual_usd(monkeypatch, postings, published, quote, excluded):
    import json

    duty = "Build and own production agent orchestration"
    location = "Location: São Paulo, Brazil (remote)."
    posting = {**postings["agent"], "location": "São Paulo, Brazil", "workplace": "remote",
               "description": f"{location}\n{duty}.\n{published}", "salary": "Not disclosed", "salary_usd_max": None}
    seen, reviewer = model_reply(dict(
        outcome="strong", reason="Central production agent ownership.", uncertainties=[],
        evidence=[{"quote": duty, "fact_ids": ["agents"]}], primary_work="target", central_duty=duty,
        review_question=None, eligibility={**UNKNOWN_ELIGIBILITY, "remote": {
            "status": "eligible", "quote": location, "source": 0}},
        pay_quote=quote or published))
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", reviewer)
    state = {"input": {"mode": "model", "posting": posting, "profile": DEMO_PROFILE},
             "profile_facts": DEMO_PROFILE["facts"]}
    output = graph.evaluate(state)
    assert output["assessment"]["outcome"] == ("excluded" if excluded else "strong")
    if excluded:
        assert output["assessment"]["evidence"][0]["quote"] == published
    context = json.loads(seen[0][1][1])
    assert context["workplace"] == "remote" and context["advertised_location"] == "São Paulo, Brazil"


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


@pytest.mark.parametrize(("questions", "excluded"), [
    ([("Qual sua expectativa salarial - CLT?", True)], True),
    ([("What is your salary expectation under CLT?", True)], True),
    ([("Qual sua expectativa salarial - CLT?", False)], False),
    ([("Qual sua expectativa salarial - CLT ou PJ?", True)], False),
    ([("Qual sua expectativa salarial - CLT?", True),
      ("Qual sua expectativa salarial - PJ?", False)], False),
    ([("Qual sua expectativa salarial - CLT?", True),
      ("Would you prefer employment or to work as a contractor?", False)], False),
    ([("Qual sua expectativa salarial - CLT?", True),
      ("Preferred contract type?", True, "CLT", "PJ")], False),
    ([("Qual sua expectativa salarial - CLT?", True),
      ("Have you previously worked as a contractor?", True)], True),
    ([("Qual sua expectativa salarial - CLT?", True),
      ("What was your previous contract type?", True, "CLT", "PJ")], True),
    ([("Você já trabalhou em regime CLT?", True)], False),
    (None, False),
])
def test_brazil_greenhouse_fit_checks_the_required_application_terms(monkeypatch, postings, questions, excluded):
    from rolewatch import collector

    duty = "Build and own production agent orchestration"
    url = "https://job-boards.greenhouse.io/capco/jobs/8179972"
    posting = {**postings["agent"], "url": url, "location": "Brazil - Sao Paulo",
               "location_evidence": "Brazil - Sao Paulo", "description": duty}
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", model_reply(dict(
        outcome="strong", reason="Central production agent ownership.", uncertainties=[],
        evidence=[{"quote": duty, "fact_ids": ["agents"]}], primary_work="target", central_duty=duty,
        review_question=None, eligibility=UNKNOWN_ELIGIBILITY,
    ))[1])
    fetched = []

    def fetch(endpoint, **kwargs):
        fetched.append(endpoint)
        if questions is None:
            raise TimeoutError("Application form unavailable")
        return {"id": 8179972, "questions": [
            {"label": label, "required": required,
             "fields": [{"values": [{"label": option} for option in options]}]}
            for label, required, *options in questions
        ]}

    monkeypatch.setattr(collector, "_fetch_json", fetch)
    output = graph.evaluate({"input": {"posting": posting, "profile": DEMO_PROFILE, "mode": "model"},
                             "profile_facts": DEMO_PROFILE["facts"]})
    card = output["assessment"]
    assert card["outcome"] == ("excluded" if excluded else "strong")
    assert fetched == ["https://boards-api.greenhouse.io/v1/boards/capco/jobs/8179972?questions=true"]
    if excluded:
        assert card["evidence"] == [{"quote": questions[0][0], "fact_ids": [], "source_url": url}]


@pytest.mark.parametrize(("provided_quote", "excluded"), [
    ("Employment type: Brazilian CLT only.", True),
    ("Employment type: Brazilian CLT only.", False),
    ("Employment type: Flexible.", False),
])
def test_clt_only_contract_requires_a_quote_from_the_posting(monkeypatch, postings, provided_quote, excluded):
    duty = "Build and own production agent orchestration"
    terms = "Employment type: Brazilian CLT only." if excluded else "Employment type: Flexible."
    posting = {**postings["agent"], "description": duty + "\n" + terms}
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(graph, "reviewer", model_reply(dict(
        outcome="strong", reason="Central production agent ownership.", uncertainties=[],
        evidence=[{"quote": duty, "fact_ids": ["agents"]}], primary_work="target", central_duty=duty,
        review_question=None, eligibility=UNKNOWN_ELIGIBILITY, clt_only_quote=provided_quote,
    ))[1])
    output = graph.evaluate({"input": {"posting": posting, "profile": DEMO_PROFILE, "mode": "model"},
                             "profile_facts": DEMO_PROFILE["facts"]})
    assert output["assessment"]["outcome"] == ("excluded" if excluded else "strong")
