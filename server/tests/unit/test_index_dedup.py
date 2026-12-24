import contextlib
from collections import Counter
from concurrent.futures import Future

import pytest
from langchain_core.exceptions import ModelRefusalError

from rolewatch import employer_names, index_dedup, index_version, job_store, stops

TEXT = ("Northwind builds scheduling software for clinics. You will design Go services on PostgreSQL, own them "
        "through on-call, and work with product on new features. Five years of backend experience required.")


def posting(title="Senior Backend Engineer", location="Berlin, Germany", description=TEXT, sources=(1,)):
    """A posting as dedup compares it, its place read the way a Greenhouse board's location is."""
    fields = {"title": title, "company": "Northwind", "location": location, "description": description}
    facts = index_version.read_board_facts("greenhouse", {**fields, "raw": {"location": {"name": location}}})
    return index_dedup.comparable(fields, facts, sources)


@pytest.fixture
def model(monkeypatch):
    """Answer the model step with a fixed verdict and record each pair it was asked about."""
    calls = []

    def answer(verdict):
        def reply(first, second):
            calls.append((first["title"], second["title"]))
            if isinstance(verdict, Exception):
                raise verdict
            return verdict
        monkeypatch.setattr(index_dedup, "model_configured", lambda: True)
        monkeypatch.setattr(index_dedup, "model_verdict", reply)
        return calls

    return answer


OTHER_TEAM = "We are hiring for our search relevance team to rank legal documents in Python."


@pytest.mark.parametrize("second, verdict, method", [
    (posting(location="Munich, Germany", sources=(2,)), "different", "candidate"),
    (posting(sources=(1, 2)), "different", "candidate"),
    (posting(title="Account Manager", sources=(2,)), "different", "candidate"),
    (posting(description=OTHER_TEAM, sources=(2,)), "different", "similarity"),
    (posting(location="Berlin, Berlin, Germany", sources=()), "same", "similarity"),
], ids=["other city", "one board lists both", "unrelated title", "little shared text", "same title place and text"])
def test_code_decides_clear_pairs_without_the_model(model, second, verdict, method):
    calls = model("unclear")
    found, evidence = index_dedup.decide(posting(), second)
    assert (found, evidence["method"]) == (verdict, method)
    assert calls == []


@pytest.mark.parametrize("first, second", [
    (posting(location="Berlin, Germany"), posting(location="Germany", sources=(2,))),
    (posting(description=TEXT.replace("Five", "Eight")), posting(sources=(2,))),
    # Near-identical text can share every shingle and still name another shift.
    (posting(description="Working hours: Morning shift"), posting(description="Training hours: Evening shift",
                                                                   sources=(2,))),
], ids=["place less precise", "one word differs", "other shift"])
def test_only_identical_role_place_and_text_merge_without_the_model(model, first, second):
    calls = model("different")
    assert index_dedup.decide(first, second)[1]["method"] == "model"
    assert len(calls) == 1


@pytest.mark.parametrize("answer", ["same", "different", "unclear"])
def test_the_model_decides_close_pairs(model, answer):
    calls = model(answer)
    # A feed snippet is contained in the full posting but overlaps it too little to merge on its own.
    snippet = posting(title="Sr. Backend Engineer", description=TEXT[:90], sources=(2,))
    verdict, evidence = index_dedup.decide(snippet, posting())
    assert (verdict, evidence["method"]) == (answer, "model")
    assert calls == [("Sr. Backend Engineer", "Senior Backend Engineer")]


def test_a_posting_without_a_description_goes_to_the_model(model):
    calls = model("unclear")
    verdict, evidence = index_dedup.decide(posting(description="", sources=(2,)), posting())
    assert (verdict, evidence["method"], evidence["containment"]) == ("unclear", "model", None)
    assert len(calls) == 1


def test_close_pairs_stay_separate_without_a_model_key(monkeypatch):
    monkeypatch.setattr(index_dedup, "model_configured", lambda: False)
    verdict, evidence = index_dedup.decide(posting(description=TEXT[:90], sources=(2,)), posting())
    assert (verdict, evidence["method"]) == ("unclear", "model_unavailable")


def test_a_refused_model_answer_is_unclear(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise ModelRefusalError("refused")

    monkeypatch.setattr(index_dedup, "structured_model", lambda *_args: None)
    monkeypatch.setattr(index_dedup, "invoke_openai", refuse)
    assert index_dedup.model_verdict(posting(), posting(title="Sr. Backend Engineer")) == "unclear"


def test_the_model_sees_the_named_number_of_description_characters(monkeypatch):
    payloads = []

    def invoke(_model, _prompt, payload, *, step):
        payloads.append((step, payload))
        return index_dedup.DedupVerdict(verdict="different")

    monkeypatch.setattr(index_dedup, "structured_model", lambda *_args: None)
    monkeypatch.setattr(index_dedup, "invoke_openai", invoke)
    monkeypatch.setattr(index_dedup, "DEDUP_DESCRIPTION_CHARS", 40)
    index_dedup.model_verdict(posting(), posting(location="", title="Sr. Backend Engineer"))
    (step, payload), = payloads
    assert step == "index_dedup"
    assert payload["first"] == {"title": "Senior Backend Engineer", "employer": "Northwind",
                                "location": "Berlin, Germany", "description": TEXT[:40]}
    assert payload["second"]["location"] == ""

@pytest.mark.parametrize("first, second, can_repeat", [
    ("Remote, Austria", "Berlin, Germany", False),
    ("Remote, Austria", "Remote, Switzerland", False),
    ("Berlin, Germany", "Germany", True),
    ("Berlin, Germany", "Not disclosed", True),
    ("London, UK | Manchester, UK", "Manchester, United Kingdom", True),
    ("Portland, OR, USA", "Portland, ME", False),
    ("Portland, OR, USA", "Portland, Oregon, United States", True),
    ("Portland, OR", "Portland, United States", True),
    ("London, United Kingdom", "London, ON, Canada", False),
    ("London", "London, United Kingdom", True),
], ids=["remote and onsite", "other country", "city within country", "one place undisclosed", "one of several cities",
        "same city name in two states", "one state spelled two ways", "state within its country",
        "same city name in two countries", "bare city"])
def test_only_modes_and_places_both_boards_state_can_conflict(first, second, can_repeat):
    assert index_dedup.candidate(posting(location=first), posting(location=second, sources=(2,))) is can_repeat


def test_work_modes_two_titles_state_can_conflict():
    assert not index_dedup.candidate(posting(title="Engineer - Remote"), posting(title="Engineer - Onsite", sources=(2,)))
    assert index_dedup.candidate(posting(title="Engineer - Remote"), posting(title="Engineer", sources=(2,)))
    assert not index_dedup.candidate(posting(title="Engineer - Portland, OR", location=""),
                                     posting(title="Engineer - Portland, ME", location="", sources=(2,)))
    assert not index_dedup.candidate(posting(title="Engineer - London, United Kingdom", location=""),
                                     posting(title="Engineer - London, Canada", location="", sources=(2,)))
    assert index_dedup.candidate(posting(title="Engineer - Canada and United States", location=""),
                                 posting(title="Engineer - Canada", location="", sources=(2,)))


@pytest.mark.parametrize("title, role, cities, countries", [
    ("Senior Backend Engineer (m/w/d)", "senior backend engineer", set(), set()),
    ("Sr. Backend Engineer - Remote", "senior backend engineer", set(), set()),
    ("Backend Engineer R01571847", "backend engineer", set(), set()),
    ("Software Engineering Intern 2027", "software engineering intern 2027", set(), set()),
    ("Data Engineer | Hybrid, Lisbon", "data engineer", {"lisbon"}, set()),
    ("Platform Engineer - DK", "platform engineer", set(), {"DK"}),
    ("Registered Nurse - ICU", "registered nurse icu", set(), set()),
    ("C# Developer", "c# developer", set(), set()),
    ("Software Engineer (AI/ML)", "software engineer ai ml", set(), set()),
    ("Software Engineer (m/w/div)", "software engineer", set(), set()),
    ("ISO 27001 Auditor", "iso 27001 auditor", set(), set()),
    ("Engineer (Req ID: 4412)", "engineer", set(), set()),
    ("Contrôleur retour clients H/F", "controleur retour clients", set(), set()),
    ("Pracownik Działu Dostaw (K/M)", "pracownik działu dostaw", set(), set()),
    ("Medewerker Klantenservice (m/v)", "medewerker klantenservice", set(), set()),
    ("Senior LLM Engineer állás", "senior llm engineer", set(), set()),
], ids=["gender tag", "abbreviation and mode", "requisition", "cohort year", "city part", "country part", "unit",
        "language sign", "specialty", "div gender tag", "standard number", "labelled reference", "accents",
        "polish gender tag", "dutch gender tag", "ad word"])
def test_a_title_role_drops_what_names_no_role(title, role, cities, countries):
    assert index_dedup.title_role(title) == (role, cities, countries)


@pytest.mark.parametrize("name, key", [
    ("Vattenfall AB", "vattenfall"), ("Mars, Inc.", "mars"), ("CVS Health", "cvshealth"), ("cvshealth", "cvshealth"),
    ("AB", "ab"), ("  ", ""),
], ids=["legal suffix", "comma suffix", "spaces", "slug", "only a legal form", "blank"])
def test_every_spelling_of_an_employer_shares_one_key(name, key):
    assert employer_names.employer_key(name) == key


def test_descriptions_that_differ_only_by_a_language_sign_are_different_text():
    assert not index_dedup.similarity(posting(description="Build services in C++."),
                                      posting(description="Build services in C#."))["same_text"]


def test_a_registry_name_for_the_same_employer_is_no_new_screening_content():
    saved = job_store.screening_content({"company": "artefactlinkedin"})
    assert saved == job_store.screening_content({"company": "LinkedIn Job Wrapping"}, "artefactlinkedin")
    assert saved != job_store.screening_content({"company": "LinkedIn"}, "linkedin")


@pytest.mark.parametrize("fields, board, claim", [
    ({"company": "artefactlinkedin", "raw": {"company_name": "LinkedIn Job Wrapping"}}, "artefactlinkedin",
     ("artefactlinkedin", "LinkedIn Job Wrapping", 2)),
    ({"company": "Not disclosed", "raw": {"company": {"name": "Rime GmbH"}}}, "feed", ("rime", "Rime GmbH", 2)),
    ({"company": "cvshealth", "description": "Join CVS  Health today. cvshealth.com"}, "cvshealth",
     ("cvshealth", "CVS  Health", 1)),
    ({"company": "cvshealth", "description": "Apply at cvshealth.com"}, "cvshealth", ("cvshealth", "cvshealth", 0)),
    ({"company": "cvshealth", "description": "Join CVS/Health"}, "cvshealth", ("cvshealth", "cvshealth", 0)),
    ({"company": "Acme Corp"}, "acme-careers", ("acme", "Acme Corp", 2)),
    ({"company": "Not disclosed"}, "feed", None),
], ids=["a board's own label keeps the slug's key", "stated object without company",
        "spelled in description", "slug", "split by a slash", "company differs from account", "undisclosed"])
def test_a_posting_claims_the_best_name_it_gives_its_employer(fields, board, claim):
    assert employer_names.name_claim(fields, board) == claim


def test_a_pass_stops_asking_the_model_once_its_calls_are_spent(model, monkeypatch):
    calls = model("different")
    monkeypatch.setattr(index_dedup, "DEDUP_MODEL_CALLS_PER_PASS", 1)
    totals = {"dedup_model_calls": 0}
    pair = posting(description=TEXT[:90]), posting(sources=(2,))
    assert index_dedup.decide(*pair, totals=totals)[1]["method"] == "model"
    with pytest.raises(index_dedup.ModelWaits):
        index_dedup.decide(*pair, totals=totals)
    assert (len(calls), totals["dedup_model_calls"]) == (1, 1)


def test_an_opening_found_to_repeat_one_that_merged_meanwhile_waits_for_a_later_pass(monkeypatch):
    # Saving it would mark it checked although the merge into a merged opening does nothing.
    monkeypatch.setattr(index_dedup, "db", lambda **_: pytest.fail("saved a comparison with a changed opening"))
    comparison = Future()
    comparison.set_result((2, [(2, "same", {"method": "text"})]))
    assert index_dedup._settle(3, comparison, {2}, Counter()) is None


def test_the_closest_candidates_come_first_and_only_the_limit_is_compared(monkeypatch):
    monkeypatch.setattr(index_dedup, "DEDUP_CANDIDATE_LIMIT", 2)
    older = [posting(title="Senior Backend Engineer", description="Bakery shift lead, weekends.", sources=(2,)),
             posting(title="Senior Backend Engineer", description=OTHER_TEAM, sources=(3,)),
             posting(sources=(4,))]
    ranked = index_dedup.ranked_candidates(posting(), older)
    assert [candidate["sources"] for _, candidate in ranked] == [[4], [3]]


def test_dedup_alerts_only_when_passes_keep_failing(monkeypatch, capsys):
    """One failed call waits for the next pass. Failures pass after pass, whatever part fails, send the urgent alert."""
    def run(result, behind=0, alert="index_dedup_stalled"):
        def passed(_check):
            if isinstance(result, Exception):
                raise result
            return {"dedup_signed": 0, "dedup_checked": 1, "dedup_failed": result, "dedup_behind": behind}
        monkeypatch.setattr(index_dedup, "dedup_new_openings", passed)
        with contextlib.suppress(OSError):
            index_dedup.dedup_tick()
        return alert in capsys.readouterr().out

    monkeypatch.setattr(index_dedup, "_failing_passes", 0)
    assert [run(result) for result in (1, 1, 0, 1, OSError("connection lost"), 1, 1, 0)] == [
        False, False, False, False, False, True, True, False]
    # So does falling behind pass after pass. Every alert has the same reason, since each new one sends another email.
    monkeypatch.setattr(index_dedup, "DEDUP_BEHIND_PASSES", 2)
    assert [run(0, behind, "2 passes in a row ran out of time") for behind in (1, 0, 1, 1, 1)] == [
        False, False, False, True, True]
    assert "index_dedup_stalled" in stops.URGENT and "index_dedup_failed" not in stops.URGENT
