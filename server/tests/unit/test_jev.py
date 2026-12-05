import json
from datetime import date
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from rolewatch import jev, paid_usage, worker


@pytest.mark.parametrize("hit_limit", [False, True])
def test_jev_mode_uses_jev_for_watched_titles(monkeypatch, hit_limit):
    monkeypatch.setenv("ROLEWATCH_AI_ENGINE", "jev")
    monkeypatch.setenv("ROLEWATCH_JEV_SHADOW", "1")
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "benchmark-key")
    monkeypatch.setattr(worker, "triage_titles", lambda *_: pytest.fail("Direct OpenAI title triage"))

    titles = ["Account Executive", *(f"Data Engineer {i:02}" for i in range(32))] if hit_limit else [
        "Account Executive", "Data Engineer"
    ]
    batches = []

    def choose(batch, brief, key):
        batches.append(list(batch))
        assert key == "benchmark-key"
        if len(batches) == 2:
            raise paid_usage.PaidUsageLimit("Daily limit", date(2026, 12, 5), reason="shared_jev")
        return {"Account Executive": ("different_work", {"different_work": 1})}

    monkeypatch.setattr(jev, "title_choices", choose)
    source = {"title_triage": None}
    filter_titles = worker.board_title_filter(source, {"titles": ["Data Engineer"]})
    expected_skips = {titles[0], titles[-1]} if hit_limit else {titles[0]}
    assert filter_titles(titles) == expected_skips
    assert source["title_triage"]["titles"] == {title: title == titles[0] for title in titles[:32]}
    assert batches == ([titles[:32], titles[32:]] if hit_limit else [titles])
    assert "title_triage_sample" not in source


@pytest.mark.parametrize("usage", [{}, {"inputTokens": 100}])
def test_jev_settles_the_lifetime_budget_reservation(monkeypatch, usage):
    reserve = Mock(return_value="reservation")
    record = Mock()
    monkeypatch.setattr(jev, "reserve_call", reserve)
    monkeypatch.setattr(jev, "read_response", lambda *_: json.dumps({"answers": {"match": {}}, "usage": usage}))
    monkeypatch.setattr(jev, "record_usage", record)
    jev.evaluate({}, {"match": {}}, "fixture")
    reserve.assert_called_once_with("jev", jev.MAX_REQUEST_COST)
    expected = {"input_tokens": 100, "estimated_dollars": 100 * jev.INPUT_TOKEN_COST} if usage else {}
    record.assert_called_once_with("reservation", **expected)


@pytest.mark.parametrize(("quote", "status", "confirmed", "issue"), [
    ("Everyone must travel to the team meeting once a quarter.", "excluded", False, None),
    ("Everyone must work from the office three days a week.", "unavailable", True, None),
    ("Remote applicants must reside in the United States.", "excluded", False, "account_lifetime"),
    ("Remote applicants must reside in the United States.", "excluded", False, "jev_billing"),
    ("Remote applicants must reside in the United States.", "excluded", False, "timeout"),
    ("Remote applicants must reside in the United States.", "excluded", False, "validation_error"),
])
def test_jev_checks_the_evidence_before_excluding_for_location(monkeypatch, quote, status, confirmed, issue):
    posting = {"title": "Data Engineer", "company": "Fixture", "url": "https://example.test/job",
               "description": quote}
    profile = {"criteria": {"residence": "BR", "work_arrangements": ["remote"]}}
    reviewed = []

    def evaluate(state, questions, key):
        if "restrictions" in state:
            reviewed.append(state["restrictions"])
            if issue == "jev_billing":
                raise HTTPError("https://ai-gateway.vercel.sh/v1/evaluate", 402, "quota_for_entity_exceeded", {}, None)
            if issue == "timeout":
                raise TimeoutError("Location confirmation timed out")
            if issue == "validation_error":
                return {name: {"probability": None} for name in questions}
            if issue:
                raise paid_usage.PaidUsageLimit("Workspace lifetime provider budget reached", None, reason=issue)
            return {name: {"probability": float(not confirmed)} for name in questions}
        passage = next(name for name, value in state["passages"].items() if value == quote)
        answers = {}
        for name, question in questions.items():
            choices = question["criteria"]
            selection = {"option_remote": status, "option_remote_quote": passage}.get(name)
            selection = selection or ("no_evidence" if "no_evidence" in choices else "ambiguous")
            answers[name] = {"choice": selection, "probabilities": {choice: float(choice == selection) for choice in choices}}
        return answers

    monkeypatch.setattr(jev, "evaluate", evaluate)
    output = jev.assess_posting(posting, profile, "fixture")
    decision = output["result"]

    assert reviewed == [{"option_0": {"arrangement": "remote", "quote": quote}}]
    assert decision["outcome"] == ("excluded" if confirmed else "needs_review")
    assert decision["location_scope"] == ("excluded" if confirmed else "unknown")
    assert output["screening_issues"] == ([issue] if issue else [])


def test_shadow_takes_a_bounded_sample_across_the_entire_batch(monkeypatch):
    monkeypatch.setenv("ROLEWATCH_JEV_SHADOW", "1")
    titles = [f"Title {index:03d}" for index in range(128)]
    excluded = set(titles[::2])
    monkeypatch.setattr(worker, "triage_titles", lambda *_: excluded)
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

@pytest.mark.parametrize("failure", [None, "http", "invalid_probability"])
def test_jev_compares_the_saved_sample_in_one_request(monkeypatch, failure):
    brief = {"titles": ["AI Engineer"], "skills": ["LLM agents"], "avoid": ["Sales"]}
    titles = ["Account Executive", "Applied AI Engineer", "Senior Specialist"]
    sample = {"brief": brief, "decisions": dict(zip(titles, [True, False, False])), "total": 128}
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
        }})

    monkeypatch.setattr(jev, "read_response", respond)
    report = jev.compare_title_triage(sample, "fixture")

    assert requests == [{"search_brief": brief, "titles": {str(i): title for i, title in enumerate(titles)}}]
    assert (report["titles"], report["sampled"]) == (128, 3)
    if failure:
        assert report["scored"] == 0
        assert report["reason"] == ("rate_limited" if failure == "http" else "validation_error")
    else:
        assert report["scored"] == 3
        assert report["jev_excluded"] == report["current_excluded"] == 1
        assert report["current_only"] == report["jev_only"] == []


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

    def evaluate(state, questions, key):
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
