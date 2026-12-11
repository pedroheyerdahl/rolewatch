import pytest
from langchain_core.exceptions import ModelRefusalError

from rolewatch import index_dedup

TEXT = ("Northwind builds scheduling software for clinics. You will design Go services on PostgreSQL, own them "
        "through on-call, and work with product on new features. Five years of backend experience required.")


def posting(title="Senior Backend Engineer", location="Berlin, Germany", description=TEXT, sources=(1,)):
    return {"title": title, "company": "Northwind", "location": location, "description": description,
            "sources": list(sources)}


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
    (posting(title="Sr. Backend Engineer"), posting(sources=(2,))),
    (posting(location="Remote, Austria"), posting(location="Remote, Switzerland", sources=(2,))),
    (posting(description=TEXT.replace("Five", "Eight")), posting(sources=(2,))),
    # Near-identical text can share every shingle and still name another shift.
    (posting(description="Working hours: Morning shift"), posting(description="Training hours: Evening shift",
                                                                   sources=(2,))),
], ids=["title differs", "country differs", "one word differs", "other shift"])
def test_only_identical_title_place_and_text_merge_without_the_model(model, first, second):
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
    verdict, evidence = index_dedup.decide(posting(title="Sr. Backend Engineer", sources=(2,)), posting())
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
    ({"workplace": "remote"}, {"workplace": "onsite"}, False),
    ({"workplace": "hybrid"}, {"workplace": "remote"}, False),
    ({"workplace": None}, {"workplace": "onsite"}, True),
    ({"workplace": "unknown"}, {"workplace": "remote"}, True),
    ({"location": "Not disclosed"}, {}, True),
], ids=["remote and onsite", "hybrid and remote", "one mode unstated", "unknown mode", "one place undisclosed"])
def test_only_work_modes_and_places_both_boards_state_can_conflict(first, second, can_repeat):
    assert index_dedup.candidate({**posting(), **first}, {**posting(sources=(2,)), **second}) is can_repeat


def test_a_pass_stops_asking_the_model_once_its_calls_are_spent(model, monkeypatch):
    calls = model("different")
    monkeypatch.setattr(index_dedup, "DEDUP_MODEL_CALLS_PER_PASS", 1)
    totals = {"dedup_model_calls": 0}
    pair = posting(title="Sr. Backend Engineer"), posting(sources=(2,))
    assert index_dedup.decide(*pair, totals=totals)[1]["method"] == "model"
    with pytest.raises(index_dedup.PassSpent):
        index_dedup.decide(*pair, totals=totals)
    assert (len(calls), totals["dedup_model_calls"]) == (1, 1)


def test_the_closest_candidates_come_first_and_only_the_limit_is_compared(monkeypatch):
    monkeypatch.setattr(index_dedup, "DEDUP_CANDIDATE_LIMIT", 2)
    older = [posting(title="Senior Backend Engineer II", description=OTHER_TEAM, sources=(2,)),
             posting(title="Senior Backend Engineer", description=OTHER_TEAM, sources=(3,)),
             posting(sources=(4,))]
    ranked = index_dedup.ranked_candidates(posting(), older)
    assert [candidate["sources"] for _, candidate in ranked] == [[4], [3]]


def test_a_new_opening_meets_only_older_openings_on_other_boards_at_its_places_or_none():
    def opening(opening_id, sources, location):
        return {"id": opening_id, "sources": sources, "location": location}
    older = [opening(1, [1], "Berlin, Germany"), opening(2, [2], "Berlin, Germany"), opening(3, [2], "Paris, France"),
             opening(4, [3], ""), opening(5, [], "Paris, France|Berlin, Germany"), opening(9, [2], "Berlin")]
    new = opening(6, [1], "Berlin")
    groups = index_dedup._comparison_groups([*older, new])
    assert [row["id"] for row in index_dedup._comparable(new, groups)] == [2, 4, 5]
    assert [row["id"] for row in index_dedup._comparable(opening(7, [1], ""), groups)] == [2, 3, 4, 5]
