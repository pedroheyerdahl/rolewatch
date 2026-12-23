import json

import pytest

from rolewatch import application_facts as facts
from rolewatch.boards.application import Form
from rolewatch.countries import COUNTRIES


def form(*questions):
    return Form(state="read", url="https://jobs.example.test/apply", questions=[
        {"id": f"q{index}", "label": label, "required": required, "options": options}
        for index, (label, required, options) in enumerate(questions)])


def requirement(kind, *countries, elsewhere=False, visas=(), alternatives=(), stated=True, cadence=None):
    cadence = cadence or ("regular" if kind == "onsite_attendance" else None)
    return {"kind": kind, "countries": list(countries), "elsewhere": elsewhere, "visas": list(visas),
            "alternatives": list(alternatives), "stated": stated, "cadence": cadence}


@pytest.fixture
def reply(monkeypatch):
    """Answer the classification call with a fixed reply and keep each payload sent."""
    sent = []
    answers = {}

    def invoke(_model, prompt, payload, *, step):
        sent.append({"prompt": prompt, "payload": payload, "step": step})
        return facts.FormRequirements.model_validate({"questions": [
            {"id": question["id"], "requirements": answers.get(question["id"], [])}
            for question in payload["questions"]]})

    monkeypatch.setattr(facts, "structured_model", lambda *args, **kwargs: None)
    monkeypatch.setattr(facts, "invoke_openai", invoke)
    return answers, sent


def test_the_step_sees_only_the_questions_and_claims_cite_the_question(reply):
    answers, sent = reply
    answers["q1"] = [requirement("work_authorization", "US"), requirement("onsite_attendance")]
    fact = facts.application_facts(form(
        ("Why us?", True, []),
        ("Are you authorized to work in the US and able to work from our office?", False, ["Yes", "No"]),
    )).application_requirements
    assert sent == [{"prompt": facts.PROMPT, "step": "application_requirements", "payload": {"questions": [
        {"id": "q0", "label": "Why us?", "options": []},
        {"id": "q1", "label": "Are you authorized to work in the US and able to work from our office?",
         "options": ["Yes", "No"]},
    ]}}]
    assert fact.state == "stated"
    assert [claim.model_dump() for claim in fact.claims] == [
        {"value": {"kind": kind, "country": country}, "source": "application_form", "ref": "q1",
         "quote": "Are you authorized to work in the US and able to work from our office?", "required": False}
        for kind, country in (("work_authorization", "US"), ("onsite_attendance", None))]


@pytest.mark.parametrize(("options", "found", "kept"), [
    # An authorization question shows where the role hires, whatever its options say.
    (["United States", "Brazil"], requirement("work_authorization", "US", alternatives=["Brazil"]), True),
    (["Yes", "No"], requirement("residency", "DE"), True),
    (["Berlin office", "Remote"], requirement("onsite_attendance", alternatives=["Remote"]), False),
    (["Berlin", "London"], requirement("onsite_attendance", stated=False), False),
    # Only attendance on a regular schedule is a requirement of the role.
    (["Yes", "No"], requirement("onsite_attendance", cadence="occasional"), False),
    ([], requirement("relocation", stated=True), True),
    ([], requirement("residency", stated=False), False),
])
def test_code_keeps_a_requirement_only_when_no_answer_avoids_it(reply, options, found, kept):
    answers, _ = reply
    answers["q0"] = [found]
    fact = facts.application_facts(form(("Question", True, options))).application_requirements
    assert bool(fact.claims) is kept
    assert fact.state == ("stated" if kept else "unstated")


@pytest.mark.parametrize(("named", "elsewhere", "visas", "countries"), [
    ([], False, ["H-1B"], ["US"]), ([], False, ["Tier 2"], ["GB"]), ([], False, ["other"], [None]),
    ([], False, ["H-1B", "OPT"], ["US"]),
    # Visa types of different countries, or one the table lacks, name no single country.
    ([], False, ["H-1B", "Tier 2"], [None]), ([], False, ["H-1B", "other"], [None]),
    # A country the question names wins over the visa table.
    (["UK"], False, ["H-1B"], ["GB"]),
    # The right to work in any of several named countries is enough. A place beyond them narrows to none.
    (["US", "CA"], False, ["H-1B"], ["CA", "US"]), (["US", "US"], False, [], ["US"]), (["US"], True, [], [None]),
    ([], True, ["H-1B"], [None]),
])
def test_named_countries_and_visa_types_give_the_requirements_countries(reply, named, elsewhere, visas, countries):
    answers, _ = reply
    answers["q0"] = [requirement("work_authorization", *named, elsewhere=elsewhere, visas=visas)]
    fact = facts.application_facts(form(("Will you require sponsorship for a visa?", True, []))).application_requirements
    assert [claim.value.country for claim in fact.claims] == countries


@pytest.mark.parametrize("found", [
    # Several citizenships are no list of alternatives, and an option such as "Other" goes beyond the countries.
    requirement("citizenship", "US", "CA"),
    requirement("work_authorization", "US", "CA", alternatives=["Other"]),
    requirement("residency", "US", "CA", elsewhere=True),
])
def test_several_countries_narrow_to_none_unless_any_of_them_is_enough(reply, found):
    answers, _ = reply
    answers["q0"] = [found]
    fact = facts.application_facts(form(("Question", True, ["Other"]))).application_requirements
    assert not [claim for claim in fact.claims if claim.value.country]


@pytest.mark.parametrize(("options", "countries"), [
    (["Argentina", "Uruguay"], ["AR", "UY"]),
    # An answer that is no country leaves the list open, and a list of every country restricts nothing.
    (["Argentina", "Uruguay", "Other"], []), (sorted(COUNTRIES["names"].values()), []), ([], []),
    # A list of US states by code names no country, though `CO` is also Colombia's.
    (["CA", "CO"], []),
])
def test_a_closed_country_list_is_where_the_applicant_must_live(reply, options, countries):
    answers, _ = reply
    answers["q0"] = [requirement("residency", stated=False)]
    fact = facts.application_facts(form(("Which country will you work from?", True, options))).application_requirements
    assert [claim.value.country for claim in fact.claims] == countries


@pytest.mark.parametrize(("workplace", "kinds"), [("on_site", ["onsite_attendance"]), ("remote", []), (None, [])])
def test_a_page_that_marks_the_job_on_site_requires_attendance(workplace, kinds):
    fact = facts.workplace_facts(Form(state="read", workplace=workplace)).application_requirements
    assert [claim.value.kind for claim in fact.claims] == kinds


@pytest.mark.parametrize(("read", "state", "cause"), [
    (Form(state="no_reader"), "unread", "no_reader"), (Form(state="read_failed"), "unread", "read_failed"),
    (form(), "unstated", None),
])
def test_a_form_without_questions_makes_no_call(reply, read, state, cause):
    fact = facts.application_facts(read).application_requirements
    assert (fact.state, fact.unread_cause, reply[1]) == (state, cause, [])


@pytest.mark.parametrize("bad_reply", [
    {"questions": []},
    {"questions": [{"id": "q0", "requirements": []}, {"id": "q0", "requirements": []}]},
    {"questions": [{"id": "q0", "requirements": [requirement("onsite_attendance", alternatives=["Hybrid"])]}]},
    {"questions": [{"id": "q0", "requirements": [requirement("residency", "Atlantis")]}]},
])
def test_an_invalid_reply_raises_so_the_caller_retries(monkeypatch, bad_reply):
    monkeypatch.setattr(facts, "structured_model", lambda *args, **kwargs: None)
    monkeypatch.setattr(facts, "invoke_openai",
                        lambda *_args, **_kwargs: facts.FormRequirements.model_validate(bad_reply))
    with pytest.raises(ValueError):
        facts.application_facts(form(("Can you work from the Berlin office?", True, ["Yes", "Remote"])))


def test_the_target_scores_requirements_against_the_incident_forms_and_flags_unstable_cases(monkeypatch, tmp_path):
    from rolewatch.evals import __main__ as runner

    calls = iter(range(10_000))

    def engine(questions):
        # Every authorization question gets the US, so the twin with a role-located country is a wrong country,
        # and one form answers differently on each run.
        flip = any("Germany" in question.label for question in questions) and next(calls) % 2
        return facts.FormRequirements.model_validate({"questions": [
            {"id": question.id, "requirements": [requirement("work_authorization", "US")]
             if "authorized" in question.label or (flip and "Germany" in question.label) else []}
            for question in questions]})

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(facts, "_classify", engine)
    out = tmp_path / "report.json"
    assert runner.main(["application_facts", "--repeat", "3", "--out", str(out)]) == 0
    quality = json.loads(out.read_text())["quality"]
    assert quality["unstable_cases"] == ["rule-residency-question-requires-country"]
    assert "missed_requirement" in quality["failures"]["kept-ashby-remote-country-brazil#1"]
    assert quality["forms_by_board_kind"]["smartrecruiters"] == {"read": 0, "no_reader": 6, "read_failed": 0}
    assert "rule-blocked-employer#1" not in quality["failures"]


def test_the_target_scores_the_sample_forms_against_rows_the_owner_confirmed(monkeypatch, tmp_path):
    from rolewatch.evals import posting_facts_sample as sample, recordings
    from rolewatch.evals.targets import application_facts as target

    read = form(("Are you authorized to work in the US?", True, ["Yes", "No"]), ("Pronouns", False, []))
    monkeypatch.setattr(sample, "read_application_form", lambda url: read if "lever" in url else Form(state="no_reader"))
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    (tmp_path / "sample.json").write_text(json.dumps({"version": sample.SAMPLE_VERSION, "reader": sample.FORM_READER, "cases": [
        {"id": case_id, "employer": "Example", "workspace": "w1", "board_kind": kind, "form": sample.read_form(url)}
        for case_id, kind, url in (("c1", "lever", "https://jobs.lever.co/example/1"),
                                   ("c2", "workday", "https://example.wd5.myworkdayjobs.com/x"))]}))
    (tmp_path / "review.csv").write_text("case_id,authorization_country,confirmed\nc1,us,yes\nc2,,\n")
    cases = list(target.sample_cases(tmp_path))
    # The sample keeps every question, cited by its position.
    assert [Form.model_validate(case["input"]["form"]) for case in cases] == [
        Form(state="read", questions=[question.model_copy(update={"id": f"questions[{index}]"})
                                      for index, question in enumerate(read.questions)]),
        Form(state="no_reader")]
    output = {"state": "stated", "cause": None, "form_state": "read",
              "requirements": [("q0", "work_authorization", "US"), ("q1", "sponsorship_declined", "MX"),
                               ("q2", "onsite_attendance", "MX")]}
    rows = [{"id": case["id"], "repeat": 1, "board_kind": "lever", "expected": case["expected"],
             **target.score(case, output)}
            for case in cases]
    # Only the confirmed row is scored: its MX sponsorship question is invented, and attendance is not checked.
    assert [row["failed_checks"] for row in rows] == [{"invented_requirement": 1}, {}]
    quality = target.summary(rows)
    assert (quality["primary_errors"], quality["primary_denominator"], quality["secondary_denominator"]) == (1, 1, 1)


def test_the_target_fails_an_extra_country_claimed_on_a_question_that_expects_another():
    from rolewatch.evals.targets import application_facts as target

    case = {"expected": {"state": "stated", "cause": None, "requirements": [["q0", "work_authorization", "US"]]}}
    output = {"state": "stated", "cause": None, "form_state": "read"}
    both = target.score(case, {**output, "requirements": [("q0", "work_authorization", "BR"),
                                                         ("q0", "work_authorization", "US")]})
    assert both["failed_checks"] == {"wrong_country": 1}
    assert target.score(case, {**output, "requirements": [("q0", "work_authorization", "US")]})["failed_checks"] == {}


def test_the_target_refuses_a_sample_that_another_reader_produced(monkeypatch, tmp_path):
    from rolewatch.evals import posting_facts_sample as sample, recordings
    from rolewatch.evals.targets import application_facts as target

    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    (tmp_path / "sample.json").write_text(json.dumps({"version": sample.SAMPLE_VERSION, "cases": []}))
    with pytest.raises(ValueError, match="read by None"):
        list(target.sample_cases(tmp_path))


def test_forms_with_the_same_questions_share_one_read_wherever_they_are_posted():
    """The saved read is keyed by the questions alone, so every workspace and posting reuses it."""
    question = ("Are you authorized to work in the US?", True, ["Yes", "No"])
    first = form(question)
    elsewhere = first.model_copy(update={"url": "https://other.example.test/apply"})
    assert facts.read_key(elsewhere) == facts.read_key(first)
    assert facts.read_key(form(("Are you authorized to work in Canada?", True, ["Yes", "No"]))) != facts.read_key(first)
