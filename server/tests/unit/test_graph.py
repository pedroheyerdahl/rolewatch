import json
from contextlib import contextmanager
from datetime import date

import pytest
from langchain_core.messages import AIMessage

from rolewatch import application_facts, description_facts, employer, graph, location_facts
from rolewatch.ai_steps import digests, reading_digests
from rolewatch.boards.application import Form
from rolewatch.paid_usage import MONTHLY_RESERVATION_PENDING, PaidUsageLimit
from rolewatch.posting_facts import Fact, PostingFacts
from rolewatch.store import posting_board_facts
from tests.screening_cases import DEMO_PROFILE

DUTY = "Build and own production agent orchestration."
LOCATION_SILENT = description_facts.location_silent
REMOTE = {**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "work_arrangements": ["remote"]}}


def opening(payload=None, description=DUTY, **fields):
    posting = {"key": "lever:example:1", "title": "Agent Systems Engineer", "company": "Northstar AI",
               "url": "https://example.test/jobs/1", "description": description, **fields}
    return {**posting, "board_facts": posting_board_facts("lever", payload or {}, posting)}


def claim(value, quote, source="description"):
    return {"claims": [{"value": value, "source": source, "ref": source, "quote": quote}]}


def fit_reply(**fields):
    return {"outcome": "strong", "reason": "Owns production agent orchestration.", "uncertainties": [],
            "evidence": [{"quote": DUTY, "fact_ids": ["agents"]}], "primary_work": "target",
            "requirements_fit": "met", "central_duty": DUTY, **fields}


class Model:
    """Replies for the fit step and its confirmations, recording each call's step and payload."""

    def __init__(self, reply=None, *, confirmed=True):
        self.reply, self.confirmed, self.calls = reply or fit_reply(), confirmed, []

    def __call__(self, schema, _prompt, data, *, step, model=None):
        self.calls.append((step, data))
        parsed = self.reply if schema is graph.FitAssessment else {"confirmed": self.confirmed}
        return {"parsed": parsed, "raw": None}


@pytest.fixture
def model(monkeypatch):
    replies = Model()
    monkeypatch.setattr(graph, "invoke_screening", replies)
    return replies


@pytest.fixture
def reads(monkeypatch):
    """Counts the description and location reads, which return the facts and the location options a test sets."""
    seen = {"description": 0, "facts": PostingFacts(), "location": 0, "located": []}

    def locate(posting):
        seen["location"] += 1
        if isinstance(seen["located"], Exception):
            raise seen["located"]
        return location_facts.ground(location_facts.LocationReading.model_validate({"options": [
            {"quote": quote, "mode": mode, "places": [{"words": words, "country": code} for words, code in places]}
            for quote, mode, places in seen["located"]]}), posting)

    monkeypatch.setattr(location_facts, "read", locate)

    def extract(_posting, step):
        seen["description"] += 1
        location = step == description_facts.LOCATION_STEP
        if isinstance(seen["facts"], Exception):
            if location:
                return PostingFacts(), {}
            raise seen["facts"]
        values = seen["facts"].model_dump()
        return PostingFacts.model_validate({name: fact for name, fact in values.items()
                                            if (name == "work_options") == location}), {}

    monkeypatch.setattr(description_facts, "extract", extract)
    # The fake reads stand in for the model on any text, so no description is silent here.
    monkeypatch.setattr(description_facts, "location_silent", lambda _posting: False)
    return seen


def screen(posting, profile=REMOTE, **attempt):
    attempt = {"read_form": lambda _url: Form(state="no_reader"), "research": lambda *_a, **_k: (None, None)} | attempt
    return graph.build_graph().invoke({"input": {"posting": posting, "profile": profile}},
                                      context=graph.ScreeningAttempt(**attempt))


def test_a_board_conflict_on_a_fact_no_other_source_reads_excludes_with_no_model_call(model, reads):
    result = screen(opening(), {**REMOTE, "blocked_employers": ["Northstar AI"]})["result"]
    assert (result["outcome"], result["screening_criterion"], result["screening_stage"]) == (
        "excluded", "blocked_employers", "board_facts")
    assert (result["model_calls"], reads["description"], model.calls) == (0, 0, [])
    # `check` stopped before the location rules ran, so where the role hires is unknown.
    assert result["location_scope"] == "unknown"


PORTUGUESE = ("Estamos em busca de uma pessoa engenheira de dados para construir pipelines de ingestão e "
              "disponibilização de dados em larga escala, com foco em confiabilidade e governança.")
ENGLISH = ("We are looking for a data engineer to build ingestion pipelines and deliver data at scale, with a focus "
           "on reliability and governance across the whole platform.")


@pytest.mark.parametrize(("label", "text", "excluded"), [
    # The text decides when code can tell its language, even against the board's label.
    ("en", PORTUGUESE, True),
    # A text too short to tell leaves the board's label in force.
    ("pt", "Engenheiro de dados.", True),
    # A bilingual posting has no language of its text, so the board's label stands.
    ("en", PORTUGUESE * 8 + "\n" + ENGLISH * 8, False),
    # A few sections of another language, such as an English closing statement, do not change it.
    ("en", PORTUGUESE * 8 + "\n" + ENGLISH * 2, True),
])
def test_the_text_decides_the_posting_language_only_when_its_sections_agree(model, reads, label, text, excluded):
    posting = {"key": "smartrecruiters:example:1", "title": "Engenheiro de Dados", "company": "Northstar AI",
               "url": "https://example.test/jobs/1", "description": text}
    posting["board_facts"] = posting_board_facts("smartrecruiters", {"language": {"code": label}}, posting)
    result = screen(posting, {**REMOTE, "criteria": {**REMOTE["criteria"], "excluded_posting_languages": ["pt"]}})["result"]
    assert (result.get("screening_criterion") == "excluded_posting_languages") is excluded


@pytest.mark.parametrize(("brazil_range", "outcome"), [(False, "excluded"), (True, "strong")])
def test_a_board_pay_conflict_stands_only_when_the_description_sets_no_range_for_the_candidate(model, reads,
                                                                                              brazil_range, outcome):
    """A board range with no stated market may be another market's, and the description can publish the candidate's."""
    if brazil_range:
        reads["facts"] = PostingFacts.model_validate({"pay": claim(
            {"minimum": 160000, "maximum": 180000, "currency": "USD", "period": "annual", "market": ["BR"]},
            "In Brazil, annual base pay is USD 160,000 to 180,000.")})
    pay = {"salaryRange": {"min": 85000, "max": 85000, "currency": "USD", "interval": "per-year-salary"}}
    result = screen(opening(pay, workplaceType="remote"))["result"]
    assert (result["outcome"], reads["description"]) == (outcome, 2)
    if outcome == "excluded":
        assert (result["screening_criterion"], result["screening_stage"]) == ("salary_minimum", "board_facts")
        assert model.calls == []


@pytest.mark.parametrize(("offered", "outcome"), [(None, "excluded"), ("remote", "strong")])
def test_a_board_location_conflict_stands_only_when_the_description_offers_no_other_option(model, reads, offered,
                                                                                           outcome):
    """A board that lists only an on-site office excludes a remote search, unless the description offers remote."""
    if offered:
        reads["facts"] = PostingFacts.model_validate({"work_options": claim(
            {"mode": "remote", "hiring_area": ["BR"]}, "Fully remote work from Brazil is also open.")})
    result = screen(opening({"workplaceType": "onsite", "categories": {"location": "Toronto, Canada"}}))["result"]
    assert (result["outcome"], reads["description"]) == (outcome, 2)
    if outcome == "excluded":
        assert (result["screening_criterion"], result["screening_stage"]) == ("work_arrangements", "board_facts")
        assert result["remote_evidence"]["quote"] == "onsite\nToronto, Canada"
        assert model.calls == []


@pytest.mark.parametrize("described", [
    [], [{"mode": "onsite"}], [{"mode": "hybrid"}, {"mode": "onsite"}],
    [{"mode": "onsite", "worksites": ["JTC Summit"]}]])
def test_a_worksite_no_rule_places_holds_the_job_out_of_the_inbox_without_the_fit_step(model, reads, described):
    """A label no place rule reads is a failed read, so the job is held as screened out, never shown as uncertain. A
    description that names only office modes, one or both, or repeats the same site places nothing."""
    if described:
        reads["facts"] = PostingFacts.model_validate({"work_options": {"claims": [
            claim(option, f"This role can be {option['mode']}.")["claims"][0] for option in described]}})
    office = {**REMOTE, "criteria": {**REMOTE["criteria"], "work_arrangements": ["hybrid", "onsite"]}}
    result = screen(opening({"categories": {"location": "JTC Summit"}}), office)["result"]
    assert (result["outcome"], result["screening_criterion"], result["location_scope"]) == (
        "excluded", "residence", "unread")
    assert "unplaced" in [unknown["unread_cause"] for unknown in result["unknowns"]]
    # The description is still read, since it may place the job, but the fit step never runs.
    assert (reads["description"], model.calls) == (2, [])


def test_the_form_decides_residence_without_the_fit_step(monkeypatch, model, reads):
    question = "Do you currently reside in the USA?"
    form = Form(state="read", questions=[{"id": "q1", "label": question, "required": True, "options": ["Yes", "No"]}])
    monkeypatch.setattr(application_facts, "application_facts", lambda _form: PostingFacts.model_validate(
        {"application_requirements": claim({"kind": "residency", "country": "US"}, question, "application_form")}))
    output = screen(opening({"workplaceType": "remote"}), read_form=lambda _url: form)
    result = output["result"]
    assert (result["outcome"], result["screening_criterion"], result["screening_stage"]) == (
        "excluded", "residence", "application_facts")
    assert result["evidence"] == [{"quote": question, "fact_ids": [], "source_url": "https://example.test/jobs/1"}]
    # The description is read before a location exclusion stands, and the fit step never runs.
    assert (result["model_calls"], reads["description"], model.calls) == (3, 2, [])


@pytest.mark.parametrize(("board", "criteria", "criterion"), [
    ({"workplaceType": "remote",
      "salaryRange": {"min": 85000, "max": 85000, "currency": "USD", "interval": "per-year-salary"}},
     {}, "salary_minimum"),
    ({"workplaceType": "remote", "categories": {"commitment": "Internship"}},
     {"employment_types": ["full-time"]}, "employment_types"),
])
def test_a_board_conflict_stays_unknown_when_the_last_description_read_fails(model, reads, board, criteria, criterion):
    """A failed read is never evidence against a job, so the board's conflict waits as an unknown."""
    reads["facts"] = OSError("Luna connection lost")
    profile = {**REMOTE, "criteria": {**REMOTE["criteria"], **criteria}}
    result = screen(opening(board), profile, final=True)["result"]
    assert result["outcome"] != "excluded"
    assert (criterion, "read_failed") in {(unknown["criterion"], unknown["unread_cause"])
                                          for unknown in result["unknowns"]}


def test_a_board_location_conflict_stands_when_a_spending_limit_defers_the_description(model, reads):
    """A read the account's held budget still blocked on the last attempt is no answer either way, so the board's
    conflict excludes."""
    reads["facts"] = PaidUsageLimit("held", None, reason=MONTHLY_RESERVATION_PENDING)
    result = screen(opening({"workplaceType": "remote", "categories": {"location": "Ukraine"}}), final=True)["result"]
    assert (result["outcome"], result["screening_criterion"]) == ("excluded", "residence")


def test_a_dropped_pay_quote_leaves_the_description_location_in_force(model, reads):
    """Only the fact the description failed to read waits. Its other facts still exclude."""
    reads["facts"] = PostingFacts.model_validate({
        "work_options": claim({"mode": "onsite", "worksites": ["Austin"]}, "On-site in Austin."),
        "pay": {"unread_cause": "read_failed"}})
    result = screen(opening({}), final=True)["result"]
    assert (result["outcome"], result["screening_criterion"]) == ("excluded", "work_arrangements")


def test_a_remote_label_stays_unconfirmed_for_a_remote_only_search_when_its_form_fails(model, reads):
    output = screen(opening({"workplaceType": "remote", "categories": {"location": "Remote, Brazil"}}),
                    read_form=lambda _url: Form(state="read_failed"))
    result = output["result"]
    assert "application_facts_unavailable" in output["screening_issues"]
    assert ("work_arrangements", "read_failed") in {(unknown["criterion"], unknown["unread_cause"])
                                                    for unknown in result["unknowns"]}


def test_a_remote_label_waits_for_the_form_of_a_remote_only_search(monkeypatch, model, reads):
    """Office days that only the application form states rule out the remote option the board labels."""
    question = "Can you work from our São Paulo office three days a week?"
    form = Form(state="read", questions=[{"id": "q1", "label": question, "required": True, "options": ["Yes", "No"]}])
    monkeypatch.setattr(application_facts, "application_facts", lambda _form: PostingFacts.model_validate(
        {"application_requirements": claim({"kind": "onsite_attendance", "country": "BR"}, question,
                                           "application_form")}))
    result = screen(opening({"workplaceType": "remote", "categories": {"location": "Remote, Brazil"}}),
                    read_form=lambda _url: form)["result"]
    assert (result["outcome"], result["screening_criterion"], result["screening_stage"]) == (
        "excluded", "work_arrangements", "application_facts")
    assert model.calls == []


def test_an_unstated_hiring_area_stays_visible_with_its_unknown(model, reads):
    reads["facts"] = PostingFacts.model_validate({"role_level": claim("senior", "Senior hands-on role.")})
    output = screen(opening({"workplaceType": "remote"}, description=f"{DUTY}\nSenior hands-on role."))
    result = output["result"]
    assert (result["outcome"], result["screening_stage"], result["location_scope"]) == ("strong", "fit", "unknown")
    assert result["role_level"] == {"level": "senior", "quote": "Senior hands-on role."}
    assert {(unknown["criterion"], unknown["unread_cause"]) for unknown in result["unknowns"]} >= {
        ("residence", "no_reader")}
    assert (result["model_calls"], reads["description"], reads["location"]) == (4, 2, 1)
    step, payload = model.calls[0]
    # The fit step judges the work and the profile. Settings `check` decides never reach it.
    assert step == "screening_fit"
    assert set(payload["search_criteria"]) <= set(graph.stage_brief(payload["search_criteria"] | {}, "fit"))
    assert "residence" not in json.dumps(payload)


@pytest.mark.parametrize("found", [True, False, "partly"])
def test_research_runs_for_what_it_can_supply_and_its_failure_is_optional(monkeypatch, model, reads, found):
    page = {"url": "https://northstar.example/about", "text": "Northstar AI is headquartered in Lisbon, Portugal."}
    asked = []

    def research(_posting, **needs):
        asked.append(needs)
        if not found:
            raise OSError("search unavailable")
        # A partial result: the headquarters search failed, and another search found a page that does not state it.
        return (page,), "employer_research_unavailable" if found == "partly" else None

    monkeypatch.setattr(employer, "research_facts", lambda _posting, _sources: PostingFacts.model_validate(
        {"employer_hq_country": claim("PT", "headquartered in Lisbon, Portugal", "research")}
        if found is True else {}))
    profile = {**REMOTE, "criteria": {**REMOTE["criteria"], "employer_locations": ["BR"]}}
    output = screen(opening({"workplaceType": "remote", "categories": {"location": "Brazil"}}), profile,
                    research=research)
    result = output["result"]
    assert asked == [{"need_employer": True, "need_hiring_area": False}]
    if found is True:
        assert (result["outcome"], result["screening_criterion"], result["screening_stage"]) == (
            "excluded", "employer_locations", "research_facts")
        assert result["employer_hq_country"] == "PT"
    else:
        assert result["outcome"] == "strong"
        assert output["screening_issues"] == [
            "employer_research_unavailable" if found else "research_facts_unavailable"]
        assert ("employer_locations", "read_failed") in {
            (unknown["criterion"], unknown["unread_cause"]) for unknown in result["unknowns"]}


@pytest.mark.parametrize(("error", "issue", "cause"), [
    (OSError("provider unavailable"), "description_facts_unavailable", "read_failed"),
    # Another assessment's hold on the monthly budget clears shortly, so it retries like an outage.
    (PaidUsageLimit("held", None, reason=MONTHLY_RESERVATION_PENDING), MONTHLY_RESERVATION_PENDING, "deferred"),
])
def test_a_fact_step_outage_retries_and_only_the_last_attempt_publishes(model, reads, error, issue, cause):
    reads["facts"] = error
    posting = opening({"workplaceType": "remote", "categories": {"location": "Brazil"}},
                      description=f"{DUTY}\nBase salary is USD 96,000 per year.")
    with pytest.raises(type(error)):
        screen(posting, final=False)
    assert model.calls == []

    output = screen(posting, final=True)
    result = output["result"]
    assert output["screening_issues"] == [issue]
    assert result["outcome"] == "strong"
    assert ("salary_minimum", cause) in {
        (unknown["criterion"], unknown["unread_cause"]) for unknown in result["unknowns"]}


def test_saved_facts_let_a_settings_change_skip_every_fact_step(model, reads):
    saved = {}
    store = graph.FactStore(lambda step, key: saved.get((step, key)),
                            lambda step, key, facts, _reading: saved.setdefault((step, key), facts))
    reads["facts"] = PostingFacts.model_validate({"role_level": claim("senior", DUTY)})
    posting = opening({"workplaceType": "remote", "categories": {"location": "Brazil"}})
    first = screen(posting, saved_facts=store)
    changed = {**REMOTE, "criteria": {**REMOTE["criteria"], "target_levels": ["staff_principal"]}}
    second = screen(posting, changed, saved_facts=store)
    assert reads["description"] == 2
    assert (first["result"]["model_calls"], second["result"]["model_calls"]) == (3, 1)
    assert second["result"]["role_level"]["level"] == "senior"


def test_a_read_another_assessment_saved_while_this_one_waited_is_not_paid_for_again(model, reads):
    """Two assessments of one posting: the second misses the store, waits on the claim, then finds the saved read."""
    saved, other = {}, PostingFacts.model_validate({"role_level": claim("senior", DUTY)})

    @contextmanager
    def claim_read(step, key):
        saved[(step, key)] = other  # The other assessment finished its read while this one waited.
        yield

    store = graph.FactStore(lambda step, key: saved.get((step, key)), lambda *_: pytest.fail("Read again"), claim_read)
    result = screen(opening({"workplaceType": "remote", "categories": {"location": "Brazil"}}), saved_facts=store)
    assert (reads["description"], result["result"]["role_level"]["level"]) == (0, "senior")


def test_an_earlier_read_that_still_holds_is_carried_instead_of_paid_for(model, reads):
    saved, carried = {}, PostingFacts.model_validate({"role_level": claim("senior", DUTY)})
    store = graph.FactStore(lambda step, key: saved.get((step, key)),
                            lambda step, key, facts, reading: saved.setdefault((step, key), (facts, reading)),
                            carry=lambda step, _key, _posting: carried if step == description_facts.STEP else None)
    result = screen(opening({"workplaceType": "remote", "categories": {"location": "Brazil"}}), saved_facts=store)
    # Only the location step reads, and it saves the reading under the step's reading digest.
    assert (reads["description"], result["result"]["role_level"]["level"]) == (1, "senior")
    step = description_facts.LOCATION_STEP
    assert [reading for _, reading in saved.values()] == [(reading_digests([step])[step], {})]


def test_a_description_that_names_no_work_mode_takes_no_location_read(model, reads, monkeypatch):
    monkeypatch.setattr(description_facts, "location_silent", LOCATION_SILENT)
    saved = {}
    store = graph.FactStore(lambda step, key: saved.get((step, key)),
                            lambda step, key, facts, _reading: saved.setdefault((step, key), facts))
    screen(opening({"workplaceType": "remote", "categories": {"location": "Brazil"}}), saved_facts=store)
    # Only the detail step reads and saves.
    assert (reads["description"], [step for step, _ in saved]) == (1, [digests([description_facts.STEP])[description_facts.STEP]])


@pytest.mark.parametrize(("grounded", "already_answered"), [(True, False), (False, False), (True, True)])
def test_profile_question_requires_a_grounded_unanswered_requirement(grounded, already_answered):
    duty = "Build and operate data platforms."
    requirement = "Production API maintenance is required."
    experience = "maintaining production APIs"
    facts = DEMO_PROFILE["facts"].copy()
    if already_answered:
        facts.append({"id": graph.experience_fact_id(experience), "text": f"No experience with {experience}."})
    reply = graph.FitAssessment(**fit_reply(
        outcome="needs_review", reason="The API maintenance requirement is unresolved.", requirements_fit="unknown",
        evidence=[{"quote": duty, "fact_ids": ["context"]}], central_duty=duty,
        profile_question={"experience": experience, "quote": requirement if grounded else "Invented requirement"}))
    card = graph.grounded_fit(reply, opening(description=f"{duty}\n{requirement}"), facts)
    if grounded and not already_answered:
        assert card["outcome"] == "needs_review"
        assert card["profile_question"] == {
            "experience": experience, "quote": requirement, "fact_id": graph.experience_fact_id(experience)}
    else:
        # Needs review is kept for a question the candidate can answer.
        assert card["outcome"] == "plausible"
        assert "profile_question" not in card


def test_primary_work_decides_before_overlap_and_match_needs_evidence():
    primary = "领导团队"  # Lead a team.
    adjacent = "带领团队采用智能体工具。"
    base = fit_reply(outcome="plausible", reason="There is overlap with agent tooling.", requirements_fit="gaps",
                     evidence=[{"quote": adjacent, "fact_ids": ["context"]}], central_duty=primary)
    assess = lambda **updates: graph.grounded_fit(graph.FitAssessment(**base | updates),
                                                  opening(description=primary + "\n" + adjacent), DEMO_PROFILE["facts"])

    assert (assess()["outcome"], assess()["requirements_fit"]) == ("plausible", "gaps")
    other = assess(primary_work="other")
    assert (other["outcome"], other["screening_criterion"]) == ("excluded", "skills")
    assert other["evidence"] == [{"quote": primary, "fact_ids": [], "source_url": "https://example.test/jobs/1"}]
    assert assess(primary_work="other", outcome="excluded", requirements_fit="conflict") == other
    # An opening the step cannot place outside the brief is shown, never flagged for review.
    assert assess(primary_work="other", central_duty="Invented duty")["outcome"] == "plausible"
    assert assess(primary_work="unclear", outcome="strong")["outcome"] == "plausible"
    assert assess(outcome="excluded")["outcome"] == "plausible"
    assert assess(outcome="strong", evidence=[{"quote": adjacent, "fact_ids": []}])["outcome"] == "plausible"
    ungrounded = assess(evidence=[{"quote": "Invented reason", "fact_ids": ["context"]}])
    assert (ungrounded["outcome"], ungrounded["requirements_fit"], ungrounded["evidence"]) == (
        "plausible", "unknown", [])
    assert "The assessment could not verify evidence of fit with your experience." in ungrounded["uncertainties"]


def test_fit_evidence_matches_across_case_and_whitespace_and_drops_bad_citations():
    duty = "Own the production\n  retrieval service."
    quote = "own the production retrieval service."
    reply = graph.FitAssessment(**fit_reply(central_duty=quote, evidence=[
        {"quote": quote, "fact_ids": ["context"]}, {"quote": "Own the production search service.", "fact_ids": ["context"]},
        {"quote": quote, "fact_ids": ["unknown"]}]))
    card = graph.grounded_fit(reply, opening(description=duty), DEMO_PROFILE["facts"])
    assert (card["outcome"], card["central_duty"]) == ("strong", duty)
    assert card["evidence"] == [{"quote": duty, "fact_ids": ["context"]}]


@pytest.mark.parametrize(("kind", "preference", "quote", "confirmed", "expected"), [
    # A skill you said you lack is flagged on a visible card, never confirmed or excluded.
    ("missing_skill", "cloud platform", "Proficiency with Cloud Platform pipelines is required.", True, "plausible"),
    ("missing_skill", "other platform", "Proficiency with Cloud Platform pipelines is required.", True, "plausible"),
    ("required_duty", "on-call", "Join the on-call rotation.", True, "excluded"),
    ("required_duty", "on-call", "Join the on-call rotation.", False, "plausible"),
])
def test_a_fit_exclusion_applies_only_once_confirmed_against_its_quote(
    monkeypatch, reads, kind, preference, quote, confirmed, expected,
):
    replies = Model(fit_reply(outcome="plausible", requirements_fit="gaps",
                              preference_conflicts=[{"kind": kind, "preference": preference, "quote": quote}]),
                    confirmed=confirmed)
    monkeypatch.setattr(graph, "invoke_screening", replies)
    profile = {**REMOTE, "missing_skills": ["Cloud Platform"],
               "criteria": {**REMOTE["criteria"], "avoid_required_duties": ["on-call"]}}
    posting = opening({"workplaceType": "remote", "categories": {"location": "Brazil"}}, description=f"{DUTY}\n{quote}")
    result = screen(posting, profile)["result"]
    assert result["outcome"] == expected
    proposed = kind == "required_duty"
    assert [step for step, _ in replies.calls] == ["screening_fit", *(["preference_confirmation"] if proposed else [])]
    flag = "The posting requires Cloud Platform, which you listed under Skills you don’t have."
    assert (flag in result["uncertainties"]) == (preference == "cloud platform")
    if expected == "excluded":
        assert result["screening_criterion"] == "avoid_required_duties"
        assert result["preference_conflict"]["quote"] == quote


def test_the_card_shown_when_a_confirmation_cannot_finish_keeps_the_missing_skill_flag(monkeypatch, reads):
    from rolewatch.paid_usage import PaidUsageLimit

    duty, skill = "Join the on-call rotation.", "Proficiency with Cloud Platform pipelines is required."
    fit = fit_reply(outcome="plausible", requirements_fit="gaps", preference_conflicts=[
        {"kind": "required_duty", "preference": "on-call", "quote": duty},
        {"kind": "missing_skill", "preference": "cloud platform", "quote": skill}])

    def invoke(*_args, step, **_kwargs):
        if step == "screening_fit":
            return Model(fit)(*_args, step=step, **_kwargs)
        raise PaidUsageLimit("Monthly allowance used", date.today(), reason="account_monthly")

    monkeypatch.setattr(graph, "invoke_screening", invoke)
    profile = {**REMOTE, "missing_skills": ["Cloud Platform"],
               "criteria": {**REMOTE["criteria"], "avoid_required_duties": ["on-call"]}}
    posting = opening({"workplaceType": "remote", "categories": {"location": "Brazil"}},
                      description=f"{DUTY}\n{duty}\n{skill}")
    attempt = graph.ScreeningAttempt(read_form=lambda _url: Form(state="no_reader"), research=lambda *a, **k: (None, None))
    with pytest.raises(PaidUsageLimit):
        graph.build_graph().invoke({"input": {"posting": posting, "profile": profile}}, context=attempt)
    flag = "The posting requires Cloud Platform, which you listed under Skills you don’t have."
    assert flag in attempt.draft_result["uncertainties"]


def test_a_qualification_conflict_cites_the_profile_fact_it_contradicts(monkeypatch, reads):
    requirement = "Clinical data experience is required."
    fact = {"id": "context", "text": "I have never worked with clinical data."}
    replies = Model(fit_reply(evidence=[{"quote": DUTY, "fact_ids": ["context"]}],
                              qualification_conflict={"quote": requirement, "fact_ids": ["context"]}))
    monkeypatch.setattr(graph, "invoke_screening", replies)
    posting = opening({"workplaceType": "remote", "categories": {"location": "Brazil"}},
                      description=f"{DUTY}\n{requirement}")
    result = screen(posting, {**REMOTE, "facts": [fact]})["result"]
    assert (result["outcome"], result["screening_criterion"], result["requirements_fit"]) == (
        "excluded", "qualification", "conflict")
    step, payload = replies.calls[1]
    assert (step, payload["quote"], payload["profile_facts"]) == ("qualification_confirmation", requirement, [fact])


def test_a_language_conflict_is_confirmed_against_the_saved_languages(monkeypatch, reads):
    requirement = "Fluent German is required."
    replies = Model(fit_reply(language_conflict={"quote": requirement}))
    monkeypatch.setattr(graph, "invoke_screening", replies)
    posting = opening({"workplaceType": "remote", "categories": {"location": "Brazil"}},
                      description=f"{DUTY}\n{requirement}")
    result = screen(posting)["result"]
    step, payload = replies.calls[1]
    assert (step, payload["quote"], payload["candidate_languages"]) == (
        "requirement_confirmation", requirement, REMOTE["languages"])
    assert (result["outcome"], result["screening_criterion"], result["requirements_fit"]) == (
        "excluded", "languages", "conflict")
    assert result["evidence"] == [{"quote": requirement, "fact_ids": [], "source_url": posting["url"]}]


def test_code_detects_an_excluded_posting_language_with_no_model_call(model, reads):
    german = ("Wir suchen eine erfahrene Person, die unsere Datenplattform aufbaut, betreibt und gemeinsam mit "
              "den Fachbereichen weiterentwickelt, mit Fokus auf Qualität und Zuverlässigkeit.")
    profile = {**REMOTE, "criteria": {**REMOTE["criteria"], "excluded_posting_languages": ["de"]}}
    result = screen(opening({"workplaceType": "remote"}, description=german), profile)["result"]
    # The board states no language, so the code's detection cites the description.
    assert (result["outcome"], result["screening_criterion"], result["screening_stage"]) == (
        "excluded", "excluded_posting_languages", "description_facts")
    assert (result["model_calls"], reads["description"], model.calls) == (0, 0, [])
    assert result["evidence"][0]["quote"] == german


@pytest.mark.parametrize("still_applies", [True, False])
def test_model_refusal_preserves_an_applicable_saved_preference(monkeypatch, reads, still_applies):
    quote = "Join the on-call rotation."
    criteria = {**REMOTE["criteria"], "avoid_required_duties": ["on-call"] if still_applies else []}
    envelope = {"posting": opening({"workplaceType": "remote", "categories": {"location": "Brazil"}},
                                   description=f"Own data pipelines. {quote}"),
                "profile": {**REMOTE, "criteria": criteria},
                "preference_conflict": {"kind": "required_duty", "preference": "on-call", "quote": quote}}
    # The model returns its refusal as the reply's parsing error, and the step raises it.
    refusal = graph.ModelRefusalError(raw_message=AIMessage(content=""))
    monkeypatch.setattr(graph, "structured_model", lambda *args, **kwargs: None)
    monkeypatch.setattr(graph, "invoke_openai", lambda *args, **kwargs: {"raw": None, "parsed": None,
                                                                          "parsing_error": refusal})
    attempt = graph.ScreeningAttempt(read_form=lambda _url: Form(state="no_reader"), research=lambda *a, **k: (None, None))
    workflow = graph.build_graph()
    if not still_applies:
        with pytest.raises(graph.ModelRefusalError):
            workflow.invoke({"input": envelope}, context=attempt)
        return
    result = workflow.invoke({"input": envelope}, context=attempt)["result"]
    assert (result["outcome"], result["evidence"][0]["quote"]) == ("excluded", quote)


def test_review_content_keeps_hiring_terms_outside_verified_boilerplate():
    body = ("Own production data pipelines that ingest several source feeds and serve analytical models. "
            "Diagnose failures across distributed systems and communicate tradeoffs to business stakeholders.")
    perk = "A learning budget is available."
    ignored = [graph.BoilerplateBlock(first=perk, last=perk)]
    original = graph.review_content(body, ignored)
    assert graph.review_content(f"{body}\n{perk}", ignored) == original
    assert graph.review_content(f"Six-month contract for Client Alpha.\n{body}\n{perk}", ignored) != original


@pytest.mark.parametrize(("board", "description", "options", "scope"), [
    # A description that places the job without a mode word, under a board placeholder.
    ({"categories": {"location": "Not disclosed"}}, f"{DUTY}\nLocation: Israel",
     [("Location: Israel", None, [("Israel", "IL")])], "excluded"),
    # A label with a mode word in a shape no place rule reads.
    ({"categories": {"location": "Poland (Remote-First)"}}, DUTY,
     [("Poland (Remote-First)", "remote", [("Poland", "PL")])], "excluded"),
    # A remote option the description reader tied to an "office" site, beside the board's one German worksite.
    ({"categories": {"location": "Wuerzburg, Schuererstrasse 5a"}}, f"{DUTY}\nWork from an office or remotely.",
     [("Wuerzburg, Schuererstrasse 5a", None, [("Wuerzburg", "DE")]),
      ("Work from an office or remotely.", "remote", [])], "excluded"),
    # One of a label's options in other words for remote is open to the residence.
    ({"categories": {"location": "USA - Virtual - Kansas | BRA - Virtual - Brazil"}}, DUTY,
     [("USA - Virtual - Kansas", "remote", [("USA", "US")]), ("BRA - Virtual - Brazil", "remote", [("Brazil", "BR")])],
     "eligible"),
])
def test_the_location_read_decides_where_the_rules_leave_the_location_undecided(model, reads, board, description,
                                                                                  options, scope):
    posting = opening(board, description=description)
    if "remotely" in description:
        reads["facts"] = PostingFacts.model_validate({"work_options": claim(
            {"mode": "remote", "worksites": ["office"]}, "Work from an office or remotely.")})
    reads["located"] = options
    result = screen(posting)["result"]
    assert (result["location_scope"], reads["location"]) == (scope, 1)
    assert (model.calls != []) is (scope == "eligible")


def test_a_failed_location_read_holds_the_job_out_of_the_inbox(model, reads):
    reads["located"] = OSError("Luna connection lost")
    result = screen(opening({"workplaceType": "remote"}), final=True)["result"]
    assert (result["outcome"], result["location_scope"], model.calls) == ("excluded", "unread", [])


def test_the_location_read_keeps_the_time_zones_the_description_states():
    described = PostingFacts.model_validate({"work_options": claim(
        {"mode": "remote", "located_utc_range": [-5, 1]}, "Remote within UTC-5 to UTC+1.")})
    located = PostingFacts.model_validate({"work_options": {"claims": [
        {"value": {"mode": "remote"}, "source": "description", "ref": "description", "quote": "Remote"},
        {"value": {"worksites": ["Atlanta"], "worksite_countries": ["US"], "hiring_area": ["US"]},
         "source": "board_field", "ref": "location_label", "quote": "Atlanta, GA"}]}})
    facts = graph.facts_of({"stages": {"description_facts": described, "location_facts": located}})
    assert [claim.value.located_utc_range for claim in facts.work_options.claims] == [(-5, 1), None]
    # Several ranges keep their own remote options beside the read's, since the read can't say which goes with which.
    described.work_options.claims.append(described.work_options.claims[0].model_copy(update={
        "value": described.work_options.claims[0].value.model_copy(update={"located_utc_range": (1, 3)})}))
    facts = graph.facts_of({"stages": {"description_facts": described, "location_facts": located}})
    assert [claim.value.located_utc_range for claim in facts.work_options.claims] == [(-5, 1), (1, 3), None, None]


def test_a_location_read_settles_what_a_failed_description_read_left_open(model, reads):
    reads["facts"] = PostingFacts(work_options=Fact(unread_cause="read_failed"))
    reads["located"] = [("Remote only in Canada", "remote", [("Canada", "CA")])]
    result = screen(opening(description=f"{DUTY}\nRemote only in Canada."), final=True)["result"]
    assert (result["outcome"], result["location_scope"], model.calls) == ("excluded", "excluded", [])


def test_a_board_remote_option_the_location_read_missed_stays():
    board = PostingFacts.model_validate({"work_options": claim({"mode": "remote"}, "remote", "board_field")})
    located = PostingFacts.model_validate({"work_options": claim(
        {"worksites": ["São Paulo"], "worksite_countries": ["BR"], "hiring_area": ["BR"]}, "São Paulo")})
    facts = graph.facts_of({"stages": {"board_facts": board, "location_facts": located}})
    assert [(claim.source, claim.value.mode) for claim in facts.work_options.claims] == [
        ("description", None), ("board_field", "remote")]
    # A remote option the read took only from the description doesn't stand in for the board's.
    located = PostingFacts.model_validate({"work_options": claim({"mode": "remote", "hiring_area": ["CA"]}, "Canada")})
    facts = graph.facts_of({"stages": {"board_facts": board, "location_facts": located}})
    assert [claim.source for claim in facts.work_options.claims] == ["description", "board_field"]
    # A board area the read took only part of stays whole.
    both = PostingFacts.model_validate({"work_options": claim({"mode": "remote", "hiring_area": ["BR", "AR"]},
                                                              "Remote - Brazil; Remote - Argentina", "board_field")})
    located = PostingFacts.model_validate({"work_options": claim(
        {"mode": "remote", "hiring_area": ["AR"]}, "Remote - Argentina", "board_field")})
    facts = graph.facts_of({"stages": {"board_facts": both, "location_facts": located}})
    assert [claim.value.hiring_area for claim in facts.work_options.claims] == [["AR"], ["BR", "AR"]]
    # With no remote option of the read's own from the description, the description's range keeps its own option.
    ranged = PostingFacts.model_validate({"work_options": claim(
        {"mode": "remote", "located_utc_range": [1, 3]}, "Remote within UTC+1 to UTC+3.")})
    located = PostingFacts.model_validate({"work_options": claim({"hiring_area": ["BR"]}, "Brazil", "board_field")})
    facts = graph.facts_of({"stages": {"board_facts": board, "description_facts": ranged, "location_facts": located}})
    assert [(claim.source, claim.value.mode, claim.value.located_utc_range) for claim in facts.work_options.claims] == [
        ("description", "remote", (1, 3)), ("board_field", None, None), ("board_field", "remote", None)]
