import json
from datetime import date
from decimal import Decimal
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from rolewatch import graph, jev, paid_usage, worker


def test_jev_can_restore_a_draft_with_more_preference_findings_than_luna_returns():
    eligibility = graph.Eligibility(employer=graph.EmployerFinding(country=None, quote=None, source=None))
    findings = graph.ScreeningFindings(eligibility=eligibility)
    findings.preference_conflicts = [
        graph.PreferenceConflict(kind="missing_skill", preference=f"Skill {index}", quote=f"Skill {index} is required.")
        for index in range(6)
    ]
    assert graph.ScreeningFindings.model_validate(findings.model_dump()) == findings


@pytest.mark.parametrize(("option_status", "employer_locations", "expected"), [
    ("eligible", [], "needs_review"),
    ("unknown", [], "needs_review"),
    ("unknown", ["BR"], "excluded"),
])
def test_jev_defers_a_remote_country_conflict_but_preserves_hq_filter(monkeypatch, option_status, employer_locations, expected):
    quote = "This opening can be worked remotely from Brazil."
    headquarters = "Our company headquarters are in Canada."
    posting = {"url": "https://jobs.example.com/engineer", "title": "Data Engineer", "company": "Example",
               "location": "Remote US", "description": f"{quote}\n\n{headquarters}"}
    profile = {"criteria": {"residence": "BR", "work_arrangements": ["remote"],
                            "employer_locations": employer_locations}}

    def evaluate(state, questions, _key, *, step):
        assert step == "early_exclusion"
        passage = next(key for key, text in state["passages"].items() if text == quote)
        picks = {"work": "ambiguous", "option_remote": option_status, "option_remote_quote": passage}
        if employer_locations:
            picks.update(employer="CA", employer_quote=next(
                key for key, text in state["passages"].items() if text == headquarters
            ))
        return {name: {"probability": 0} if question["type"] == "boolean" else {
            "choice": (choice := picks.get(name, "no_evidence")),
            "probabilities": {candidate: int(candidate == choice) for candidate in question["criteria"]},
        } for name, question in questions.items()}

    monkeypatch.setattr(jev, "evaluate", evaluate)
    draft = jev.assess_posting(posting, profile, "fixture")
    state = {"input": {"posting": posting, "profile": profile}, "draft": draft}
    decision = graph.confirm(state, jev_key="fixture")["decision"]
    assert (decision["location_scope"], decision["outcome"]) == ("unknown", expected)


def test_shadow_postings_keep_completed_rows_when_budget_runs_out(monkeypatch):
    limit = paid_usage.PaidUsageLimit("Jev allowance used", date(2026, 12, 7), reason="shared_jev")
    assess = Mock(side_effect=[graph.AssessmentDraft({"outcome": "needs_review"}, from_jev=True), limit])
    monkeypatch.setattr(jev, "assess_posting", assess)
    posting = {"title": "Engineer", "url": "https://example.test/job", "description": "Build data services."}
    sample = [{"job_id": name, "input": {"posting": posting, "profile": {}}, "result": {"outcome": "plausible"}}
              for name in ("first", "second", "third")]

    report = jev.compare_postings(sample, "fixture")

    assert [row["job_id"] for row in report["decisions"]] == ["first"]
    assert report["failures"] == [{"job_id": "second", "reason": "shared_jev"}]
    assert assess.call_count == 2


def test_shadow_takes_a_bounded_sample_across_the_entire_batch(monkeypatch):
    monkeypatch.setenv("ROLEWATCH_JEV_SHADOW", "1")
    titles = [f"Title {index:03d}" for index in range(128)]
    excluded = set(titles[::2])
    monkeypatch.setattr(worker, "triage_titles", lambda *_: (excluded, {}))
    source = {"title_triage": None}
    brief = {"titles": ["Data Engineer"], "skills": [], "avoid": []}

    assert worker.board_title_filter(source, brief)(titles) == excluded
    sample = source["title_triage_sample"]
    decisions = sample["decisions"]
    assert sample["total"] == len(titles)
    assert len(decisions) == 32
    assert all(decisions.keys() & set(titles[start:start + 32]) for start in range(0, 128, 32))
    assert decisions == {title: title in excluded for title in decisions}
    assert sample["brief"] == brief

@pytest.mark.parametrize("failure", [None, "http", "invalid_probability", "allowance"])
def test_jev_compares_the_saved_sample_in_one_request(monkeypatch, failure, record_provider_replies):
    brief = {"titles": ["AI Engineer"], "skills": ["LLM agents"], "avoid": ["Sales"]}
    titles = ["Account Executive", "Applied AI Engineer", "Senior Specialist"]
    sample = {"brief": brief, "decisions": dict(zip(titles, [True, False, False])), "total": 128}
    if failure == "allowance":
        limit = paid_usage.PaidUsageLimit("Jev allowance used", date(2026, 12, 7), reason="shared_jev")
        monkeypatch.setattr(jev, "reserve_call", Mock(side_effect=limit))
        report = jev.compare_title_triage(sample, "fixture")
        assert (report["scored"], report["reason"]) == (0, "shared_jev")
        return
    requests = []

    def respond(request, timeout):
        assert request.full_url == "https://ai-gateway.vercel.sh/v1/evaluate"
        assert request.get_header("Authorization") == "Bearer fixture"
        assert timeout > 0
        payload = json.loads(request.data)
        requests.append(json.loads(payload["state"]))
        assert payload["model"] == "typesafe-ai/jev-1.14.0"
        assert set(payload["questions"]) == {"title_0", "title_1", "title_2"}
        assert payload["questions"]["title_0"]["type"] == "choice"
        if failure == "http":
            raise HTTPError(request.full_url, 429, "rate limited", {}, None)
        return json.dumps({"answers": {
            "title_0": {"choice": "different_work", "probabilities": {
                "target_work": 0.1, "different_work": True if failure else 0.8, "ambiguous": 0.1}},
            "title_1": {"choice": "target_work", "probabilities": {
                "target_work": 0.95, "different_work": 0.03, "ambiguous": 0.02}},
            "title_2": {"choice": "ambiguous", "probabilities": {
                "target_work": 0.05, "different_work": 0.10, "ambiguous": 0.85}},
        }, "usage": {"inputTokens": 17, "outputTokens": 0}, "providerMetadata": {"gateway": {"cost": "0.0001"}}})

    monkeypatch.setattr(jev, "read_response", respond)
    if failure:
        report = jev.compare_title_triage(sample, "fixture")
    else:
        with record_provider_replies() as (records, replay):
            report = jev.compare_title_triage(sample, "fixture")
        with paid_usage.replay_provider_calls(replay, providers={"jev"}):
            replayed = jev.compare_title_triage(sample, "")
        assert {k: v for k, v in replayed.items() if k != "duration_ms"} == {
            k: v for k, v in report.items() if k != "duration_ms"}
        maximum, reply = next(iter(records.values()))
        assert maximum == Decimal("0.004128768")
        assert (reply["input_tokens"], reply["output_tokens"], reply["dollars"]) == (17, 0, 0.0001)
        assert reply["latency_ms"] >= 0

    assert requests == [{"search_brief": brief, "titles": {str(i): title for i, title in enumerate(titles)}}]
    assert (report["titles"], report["sampled"]) == (128, 3)
    if failure:
        assert report["scored"] == 0
        assert report["reason"] == ("rate_limited" if failure == "http" else "validation_error")
    else:
        assert report["scored"] == 3
        assert report["jev_excluded"] == report["current_excluded"] == 1
        assert report["current_only"] == report["jev_only"] == []


@pytest.mark.parametrize(("input_tokens", "expected_tokens", "dollars"), [
    (17, 17, 0.000000714),
    (0, 0, 0.0),
    (-1, None, None),
    (True, None, None),
    (17.0, None, None),
    ("17", None, None),
])
def test_jev_estimates_missing_cost_from_valid_input_tokens(
    monkeypatch, record_provider_replies, input_tokens, expected_tokens, dollars,
):
    response = {"answers": {"match": {"probability": 0.8}}, "usage": {"inputTokens": input_tokens}}
    monkeypatch.setattr(jev, "read_response", lambda *_: json.dumps(response))
    with record_provider_replies() as (records, _):
        jev.evaluate({}, {"match": {"type": "boolean"}}, "fixture", step="jev_title_choice")
    _, reply = next(iter(records.values()))
    assert (reply["input_tokens"], reply["dollars"]) == (expected_tokens, dollars)


def test_observed_jev_blocks_unpriced_models(monkeypatch, record_provider_replies):
    monkeypatch.setattr(jev, "MODEL", "typesafe-ai/unpriced")
    monkeypatch.setattr(jev, "read_response", lambda *_: pytest.fail("Dispatched an unpriced request"))
    with record_provider_replies(), pytest.raises(ValueError, match="reservation pricing"):
        jev.evaluate({}, {"match": {"type": "boolean"}}, "fixture", step="jev_title_choice")


def test_description_replay_reviews_disagreements_and_uncertain_keeps(monkeypatch):
    board = {"name": "Fixture", "kind": "workday"}
    title = "Senior Specialist"
    description = "Own account renewals and forecast sales."
    missing = "Unresolved Engineer"
    ambiguous_keep = "Platform Specialist"
    target_keep = "AI Solutions Specialist"
    saved_postings = [{"title": ambiguous_keep, "description": "Maintain internal CRM user accounts."},
                      {"title": target_keep, "description": "Own the production agent evaluation pipeline."}]
    sample = {"brief": {"titles": ["Data Engineer"]},
              "decisions": dict.fromkeys(("Data Engineer", missing, ambiguous_keep, target_keep), False) | {title: True},
              "total": 5}

    def collect(saved_board, *, skip_titles):
        assert saved_board is board
        assert skip_titles(sample["decisions"]) == {"Data Engineer", ambiguous_keep, target_keep}
        return [{"title": title, "description": description}, {"title": ambiguous_keep, "description": "A newer description."}]

    def evaluate(state, questions, key, *, step):
        assert state["search_brief"] == sample["brief"]
        conflict = {"choice": "different_work", "probabilities": {"target_work": 0, "different_work": 1, "ambiguous": 0}}
        ambiguous = {"choice": "ambiguous", "probabilities": {"target_work": 0, "different_work": 0, "ambiguous": 1}}
        target = {"choice": "target_work", "probabilities": {"target_work": 1, "different_work": 0, "ambiguous": 0}}
        if "titles" in state:
            by_title = {missing: conflict, "Data Engineer": target}
            return {f"title_{index}": by_title.get(name, ambiguous) for index, name in state["titles"].items()}
        if "target_0" not in questions:
            assert state["postings"] == {0: {"title": title, "description": description}}
            return {"title_0": conflict}
        assert state["postings"] == {0: saved_postings[1], 1: saved_postings[0]}
        return (dict.fromkeys(("title_0", "title_1"), conflict)
                | {"target_0": {"probability": 0.90}, "target_1": {"probability": 0.05}})

    monkeypatch.setattr(jev, "collect", collect)
    monkeypatch.setattr(jev, "evaluate", evaluate)
    report = jev.compare_title_triage(sample, "fixture", board=board, saved_postings=saved_postings)
    assert report["description_candidates"] == 4
    assert report["descriptions_reviewed"] == 3
    assert report["saved_descriptions_reviewed"] == 2
    assert report["jev_excluded"] == 1
    assert [entry["title"] for entry in report["description_review_flags"]] == [ambiguous_keep]
    assert report["jev_only"] == report["current_only"] == []
