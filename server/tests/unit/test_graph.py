import json
from contextlib import contextmanager
from contextlib import nullcontext
from datetime import date

import pytest
from unittest.mock import Mock
from langchain_core.messages import AIMessage

from rolewatch import application_facts, description_facts, employer, graph, guest_preview
from rolewatch.ai_steps import digests, reading_digests
from rolewatch.boards.application import Form
from rolewatch.paid_usage import MONTHLY_RESERVATION_PENDING, PaidUsageLimit
from rolewatch.posting_facts import PostingFacts
from rolewatch.evals.posting_facts_sample import posting_board_facts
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
    """Replies for the fit step, its confirmations and the rank step, recording each call's step and payload."""

    def __init__(self, reply=None, *, confirmed=True):
        self.reply, self.confirmed, self.calls = reply or fit_reply(), confirmed, []

    def __call__(self, schema, _prompt, data, *, step, model=None, key_data=None, context=None, reasoning_effort=None):
        self.calls.append((step, {**(context or {}), **data}))
        parsed = (self.reply if schema is graph.FitAssessment else {"score": 70} if schema is graph.PreferenceRank
                  else {"confirmed": self.confirmed})
        return {"parsed": parsed, "raw": None}


@pytest.fixture
def model(monkeypatch):
    replies = Model()
    monkeypatch.setattr(graph, "invoke_screening", replies)
    return replies


@pytest.fixture
def reads(monkeypatch):
    """Counts the description reads, which return the facts a test sets."""
    seen = {"description": 0, "facts": PostingFacts()}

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
    # A test's areas are invitations to apply unless it says otherwise.
    monkeypatch.setattr(description_facts, "invitations", lambda _posting, facts: facts)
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
    # A location the description leaves excluded ends the stage before the detail read.
    assert (result["outcome"], reads["description"]) == (outcome, 2 if offered else 1)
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


@pytest.mark.parametrize(("title", "description_level", "outcome"), [
    ("Junior Data Engineer", None, "excluded"), ("Data Engineer", "entry", "excluded"),
    # The sources disagree, so the opening may be at a wanted level.
    ("Senior Data Engineer", "entry", "strong"), ("Data Engineer", None, "strong"),
])
def test_an_opening_below_the_target_levels_is_hidden_before_the_fit_step(model, reads, title, description_level, outcome):
    if description_level:
        reads["facts"] = PostingFacts.model_validate({"role_level": claim(description_level, DUTY)})
    profile = {**REMOTE, "criteria": {**REMOTE["criteria"], "target_levels": ["senior"]}}
    result = screen(opening({"workplaceType": "remote", "categories": {"location": "Brazil"}}, title=title), profile)["result"]
    assert (result["outcome"], result.get("screening_criterion")) == (
        outcome, "target_levels" if outcome == "excluded" else None)
    assert bool(model.calls) is (outcome != "excluded")

    # A location the job also fails decides first, which skips the paid detail read.
    reads["description"] = 0
    elsewhere = screen(opening({"workplaceType": "onsite", "categories": {"location": "Austin, TX"}}, title=title), profile)
    assert (elsewhere["result"]["screening_criterion"], reads["description"]) == ("work_arrangements", 1)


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


PERK = "Work from anywhere in the world."


@pytest.mark.parametrize(("place", "form", "invited", "asked", "outcome"), [
    # The board hires in Germany alone, so whether the passage invites applicants decides the job.
    ("Germany", None, False, 1, "excluded"), ("Germany", None, True, 1, "strong"),
    # The same when only the form names a country.
    (None, "US", False, 1, "excluded"),
    # The board already admits the candidate, so nothing is asked.
    ("Brazil", None, False, 0, "strong"),
])
def test_a_passage_that_alone_keeps_a_job_must_invite_applicants(monkeypatch, model, reads, place, form,
                                                                 invited, asked, outcome):
    questions = []

    def invitations(_posting, facts):
        questions.append([option.quote for option in facts.work_options.claims])
        return facts if invited else PostingFacts()

    monkeypatch.setattr(description_facts, "invitations", invitations)
    reads["facts"] = PostingFacts.model_validate({"work_options": claim({"mode": "remote", "hiring_area": "anywhere"}, PERK)})
    monkeypatch.setattr(application_facts, "application_facts", lambda _form: PostingFacts.model_validate(
        {"application_requirements": claim({"kind": "work_authorization", "country": form}, "Can you work in the US?",
                                           "application_form")} if form else {}))
    board = {"workplaceType": "remote"} | ({"categories": {"location": place}} if place else {})
    result = screen(opening(board, description=f"{PERK} {DUTY}"))["result"]
    assert result["outcome"] == outcome
    assert questions == [[PERK]] * asked


@pytest.mark.parametrize(("confirmed", "outcome"), [(PostingFacts(), "excluded"), (None, "strong")])
def test_saved_facts_only_applies_a_saved_invitation_check_and_never_buys_one(monkeypatch, model, reads, confirmed,
                                                                              outcome):
    monkeypatch.setattr(description_facts, "invitations", lambda *_: pytest.fail("bought a read"))
    location = PostingFacts.model_validate({"work_options": claim({"mode": "remote", "hiring_area": "anywhere"}, PERK)})
    saved = {digests([step])[step]: facts for step, facts in (
        (description_facts.LOCATION_STEP, location), (description_facts.INVITATION_STEP, confirmed))}
    facts = graph.FactStore(load=lambda digest, _key: saved.get(digest),
                            save=lambda *_: pytest.fail("saved a shared fact"))
    board = {"workplaceType": "remote", "categories": {"location": "Germany"}}
    result = screen(opening(board, description=f"{PERK} {DUTY}"), saved_facts=facts, saved_facts_only=True)["result"]
    assert result["outcome"] == outcome


def test_saved_facts_only_reuses_location_and_skips_a_missing_detail_read(model, reads):
    quote = "Work remotely from Brazil."
    location = PostingFacts.model_validate({"work_options": claim({"mode": "remote", "hiring_area": ["BR"]}, quote)})
    location_digest = digests([description_facts.LOCATION_STEP])[description_facts.LOCATION_STEP]
    facts = graph.FactStore(
        load=lambda digest, _key: location if digest == location_digest else None,
        save=lambda *_: pytest.fail("the saved-facts-only attempt should not write shared facts"),
    )

    result = screen(opening(description=f"{quote} {DUTY}"), saved_facts=facts, saved_facts_only=True)["result"]

    assert reads["description"] == 0
    assert result["work_location"]["places"] == ["Brazil"]
    assert [step for step, _ in model.calls] == ["screening_fit", "preference_rank"]


def test_a_dropped_pay_quote_leaves_the_description_location_in_force(model, reads):
    """Only the fact the description failed to read waits. Its other facts still exclude."""
    reads["facts"] = PostingFacts.model_validate({
        "work_options": claim({"mode": "onsite", "worksites": ["Austin"]}, "On-site in Austin."),
        "pay": {"unread_cause": "read_failed"}})
    result = screen(opening({}), final=True)["result"]
    assert (result["outcome"], result["screening_criterion"]) == ("excluded", "work_arrangements")


@pytest.mark.parametrize("unverified, held", [
    ({"mode": "onsite", "worksite_countries": ["US"]}, False),
    ({"mode": "remote", "hiring_area": ["BR"]}, True),
    (None, True),
])
def test_an_unverified_option_holds_a_board_exclusion_only_when_it_could_fit(model, reads, capsys, unverified, held):
    """What a failed read reported tells which exclusions it could overturn. With nothing reported, it could be any."""
    options = [claim(unverified, "A quote the posting lacks.")["claims"][0]] if unverified else []
    reads["facts"] = PostingFacts.model_validate({"work_options": {"unread_cause": "read_failed", "unverified": options}})
    posting = opening({"workplaceType": "onsite", "categories": {"location": "Austin, TX"}})
    result = screen(posting)["result"]
    assert result["outcome"] == "excluded" and model.calls == []
    assert (result["reason"] == graph.UNPLACED_REASON) is held
    # The alert names the posting once, not the board's readable label.
    alerts = [line for line in capsys.readouterr().out.splitlines() if "location_un" in line]
    assert len(alerts) == held and all("location_unverified" in line and posting["url"] in line for line in alerts)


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
        ("residence", None)}
    assert (result["model_calls"], reads["description"]) == (4, 2)
    step, payload = model.calls[0]
    # The fit step judges the work and the profile. Settings `check` decides never reach it.
    assert step == "screening_fit"
    assert set(payload["search_criteria"]) <= set(graph.stage_brief(payload["search_criteria"] | {}, "fit"))
    assert "residence" not in json.dumps(payload)


@pytest.mark.parametrize("found", [True, False])
def test_research_runs_for_what_it_can_supply_and_its_failure_is_optional(monkeypatch, model, reads, found):
    page = {"url": "https://northstar.example/about", "text": "Northstar AI is headquartered in Lisbon, Portugal."}
    asked = []

    def research(_posting, **needs):
        asked.append(needs)
        if not found:
            raise OSError("search unavailable")
        return (page,), None

    monkeypatch.setattr(employer, "research_facts", lambda _posting, _sources: PostingFacts.model_validate(
        {"employer_hq_country": claim("PT", "headquartered in Lisbon, Portugal", "research")}
        if found is True else {}))
    profile = {**REMOTE, "criteria": {**REMOTE["criteria"], "employer_locations": ["BR"]}}
    output = screen(opening({"workplaceType": "remote", "categories": {"location": "Brazil"}}), profile,
                    research=research)
    result = output["result"]
    assert asked == [{}]
    if found is True:
        assert (result["outcome"], result["screening_criterion"], result["screening_stage"]) == (
            "excluded", "employer_locations", "research_facts")
        assert result["employer_hq_country"] == "PT"
    else:
        assert result["outcome"] == "strong"
        assert output["screening_issues"] == ["research_facts_unavailable"]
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


def test_the_rank_step_scores_only_kept_openings_from_the_brief(model, reads, monkeypatch):
    """Recommended orders by the rank step's score. It reads what the person wants, not where or how they can work,
    and an opening the funnel hides is never scored."""
    profile = {**REMOTE, "criteria": {**REMOTE["criteria"], "target_levels": ["senior"]}}
    posting = opening({"workplaceType": "remote", "categories": {"location": "Brazil"}},
                      description=DUTY + " " * graph.RANK_DESCRIPTION_CHARS + "Benefits.")
    result = screen(posting, profile)["result"]
    step, payload = model.calls[-1]
    assert (step, result["preference_score"]) == ("preference_rank", 70)
    assert payload["preferences"]["target_levels"] == ["senior"] and "work_arrangements" not in payload["preferences"]
    assert payload["description"] == posting["description"][:graph.RANK_DESCRIPTION_CHARS]

    model.calls.clear()
    hidden = screen(opening({"workplaceType": "onsite", "categories": {"location": "Austin, TX"}}), profile)["result"]
    assert hidden["outcome"] == "excluded" and "preference_score" not in hidden
    assert "preference_rank" not in [step for step, _ in model.calls]

    # A failed score never changes how the opening is shown: earlier attempts retry, the last shows it unscored.
    for failure in (OSError("Luna connection lost"), PaidUsageLimit("held", None, reason=MONTHLY_RESERVATION_PENDING)):
        monkeypatch.setattr(graph, "assess_preference", Mock(side_effect=failure))
        with pytest.raises(type(failure)):
            screen(posting, profile, final=False)
        unscored = screen(posting, profile)["result"]
        assert unscored["outcome"] == result["outcome"] and "preference_score" not in unscored


def test_guest_check_waiting_in_the_pool_skips_work_after_its_cutoff(monkeypatch):
    monkeypatch.setattr(guest_preview, "monotonic", lambda: 60)
    result = guest_preview._screen({"posting": {"title": "Engineer"}}, saved_facts_only=False,
                                   start_before=60, response_deadline=95)
    assert result is None


def test_guest_ranking_uses_only_time_left_before_the_response(model, reads, monkeypatch):
    posting = opening({"workplaceType": "remote", "categories": {"location": "Brazil"}})
    monkeypatch.setattr(graph, "monotonic", lambda: 100)
    assess = Mock(return_value=({"preference_score": 70}, 1))
    monkeypatch.setattr(graph, "assess_preview_preference", assess)

    unscored = screen(posting, rank_deadline=101)["result"]
    assert unscored["outcome"] == "strong" and "preference_score" not in unscored
    assess.assert_not_called()

    scored = screen(posting, rank_deadline=106)["result"]
    assert scored["preference_score"] == 70
    assert assess.call_args.kwargs == {"timeout": 5}


@pytest.mark.parametrize("quote", [DUTY, "An invented responsibility."])
def test_guest_preview_only_explains_a_relationship_with_posting_evidence(monkeypatch, quote):
    profile = {"criteria": {"titles": ["AI Engineer"], "skills": ["data engineering"]}}
    reason = "The role builds data pipelines that support ML rather than owning model development."
    invoke = Mock(return_value={"parsed": {"score": 65, "relationship": "adjacent", "fit_reason": reason,
                                           "duty_quote": quote}})
    monkeypatch.setattr(graph, "invoke_screening", invoke)

    ranking, calls = graph.assess_preview_preference({"posting": {"title": "Data Engineer", "description": DUTY},
                                                       "profile": profile}, timeout=12)

    assert (ranking["preference_score"], calls) == (65, 1)
    assert ranking.get("preview_relationship") == ("adjacent" if quote == DUTY else None)
    assert ranking.get("preview_fit_reason") == (reason if quote == DUTY else None)
    assert invoke.call_args.kwargs["context"]["preferences"]["titles"] == ["AI Engineer"]
    assert invoke.call_args.kwargs["context"]["preferences"]["skills"] == ["data engineering"]


def test_saved_facts_let_a_settings_change_skip_every_fact_step(model, reads):
    saved = {}
    store = graph.FactStore(lambda step, key: saved.get((step, key)),
                            lambda step, key, facts, _reading: saved.setdefault((step, key), facts))
    reads["facts"] = PostingFacts.model_validate({"role_level": claim("senior", DUTY)})
    posting = opening({"workplaceType": "remote", "categories": {"location": "Brazil"}})
    first = screen(posting, saved_facts=store)
    changed = {**REMOTE, "criteria": {**REMOTE["criteria"], "target_levels": ["senior"]}}
    second = screen(posting, changed, saved_facts=store)
    assert reads["description"] == 2
    assert (first["result"]["model_calls"], second["result"]["model_calls"]) == (4, 2)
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
    assert [step for step, _ in replies.calls] == ["screening_fit", *(["preference_confirmation"] if proposed else []),
                                                   *(["preference_rank"] if expected != "excluded" else [])]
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


@pytest.mark.parametrize("earlier_step", [False, True], ids=["read-input", "default-effort-fit"])
def test_an_earlier_fit_reply_is_found_and_saved_again_under_its_key(monkeypatch, earlier_step):
    from uuid import uuid4
    from rolewatch.content_hash import digest

    step = digests(["screening_fit"])["screening_fit"]
    saved_step = graph.KEPT_REPLIES["screening_fit"][0] if earlier_step else step
    # Saved when the profile and the posting were one input; the profile now goes first, on its own.
    context, data = {"profile_facts": []}, {"title": "Engineer", "company": "BTG Pactual"}
    key_data = {**context, **data, "company": "btgpactual"}
    saved = {(saved_step, digest({**context, **data})): fit_reply()}
    monkeypatch.setattr(graph, "EARLIER_REPLIES_UNTIL", date.max)
    monkeypatch.setattr(graph, "current_workspace_id", lambda: uuid4())
    monkeypatch.setattr(graph, "saved_reply", lambda *key: saved.get(key))
    monkeypatch.setattr(graph, "save_reply", lambda *key_and_reply: saved.setdefault(key_and_reply[:2], key_and_reply[2]))
    monkeypatch.setattr(graph, "invoke_openai", lambda *_args, **_kwargs: pytest.fail("A saved reply was paid for again."))

    reply = graph.invoke_screening(graph.FitAssessment, "", data, step="screening_fit", model=None, key_data=key_data,
                                   context=context)
    assert reply == {"parsed": fit_reply(), "raw": None, "parsing_error": None, "saved": True}
    assert saved.pop((step, digest(key_data))) == fit_reply()

    monkeypatch.setattr(graph, "EARLIER_REPLIES_UNTIL", date.min)
    monkeypatch.setattr(graph, "claim_screening_reply", lambda *_key: nullcontext())
    monkeypatch.setattr(graph, "structured_model", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(graph, "invoke_openai", lambda *_args, **_kwargs: {"parsed": None, "raw": "asked again"})
    assert graph.invoke_screening(graph.FitAssessment, "", data, step="screening_fit", model=None, key_data=key_data,
                                  context=context)["raw"] == "asked again"
