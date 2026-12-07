import json
from io import StringIO
from pathlib import Path

import pytest
from langchain_core.exceptions import ModelRefusalError
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from rolewatch import graph, matcher_replay
from rolewatch.matcher_replay import replay_summary
from tests.screening_cases import DEMO_PROFILE, screening_postings


def test_replay_summary_compares_same_labeled_items():
    rows = [
        {"label": "consider", "original_queue": "excluded", "current": "strong"},
        {"label": "consider", "original_queue": "inbox", "current": "needs_review"},
        {"label": "consider", "original_queue": "excluded", "current": "unavailable"},
        {"label": "skip", "original_queue": "excluded", "current": "excluded"},
        {"label": "skip", "original_queue": "inbox", "current": "unavailable"},
    ]
    summary = replay_summary(rows)
    assert summary["labeled_consider"] == 3
    assert summary["comparable_consider"] == 2
    assert summary["original_screened_out"] == 1
    assert summary["current_screened_out"] == 0
    assert summary["unavailable_consider"] == 1
    assert summary["good_roles_recovered"] == 1
    assert summary["good_roles_lost"] == 0
    assert summary["labeled_skip"] == 2
    assert summary["unavailable_skip"] == 1
    assert summary["comparable"] == 3
    assert summary["unavailable"] == 2


def test_comparison_counts_only_pairs_with_two_results():
    row = {"version": "paired", "label": "skip", "original_queue": "inbox", "input_digest": "same"}
    before = {key: {**row, "version": key, "current": "strong"} for key in ("paired", "failed", "baseline-only")}
    after = {"paired": {**row, "current": "excluded"}, "failed": {**before["failed"], "current": "unavailable"},
             "candidate-only": {**row, "version": "candidate-only", "current": "unavailable"}}
    report = matcher_replay.compare_replays(before, after)

    summary = report["summary"]
    assert (summary["case_count"], summary["comparable"], summary["unavailable"]) == (4, 1, 3)
    assert summary["by_status"] == {"candidate_missing": 1, "baseline_missing": 1,
                                    "candidate_unavailable": 1, "comparable": 1}
    assert summary["baseline"]["current_unwanted_in_inbox"] == 1
    assert summary["candidate"]["current_unwanted_in_inbox"] == 0


@pytest.mark.parametrize(("changes", "status"), [
    ({"input_digest": "different"}, "input_changed"),
    ({"input_digest": None}, "input_unverified"),
    ({"label": "skip"}, "label_changed"),
])
def test_comparison_requires_matching_inputs_and_label(changes, status):
    row = {"version": "v1", "label": "consider", "original_queue": "inbox", "current": "strong",
           "input_digest": "same"}
    baseline = matcher_replay.index_cases([{**row, **changes}])
    report = matcher_replay.compare_replays(baseline, matcher_replay.index_cases([row]))
    assert report["items"][0]["status"] == status
    assert report["summary"]["comparable"] == 0
    assert report["summary"]["unavailable"] == 1


@pytest.mark.parametrize("refused", [False, True])
def test_replay_reports_usage_on_failed_assessments(monkeypatch, refused):
    posting = next(posting for posting in screening_postings() if posting["key"] == "agent")
    message = AIMessage(content="", response_metadata={"model_name": "synthetic"},
                        usage_metadata={"input_tokens": 6, "output_tokens": 2, "total_tokens": 8})
    error = ModelRefusalError(raw_message=message) if refused else None
    model = GenericFakeChatModel(messages=iter([message])) | (
        lambda raw: {"raw": raw, "parsed": None, "parsing_error": error})
    monkeypatch.setattr(graph, "structured_model", lambda *_args, **_kwargs: model)
    monkeypatch.setattr(matcher_replay, "model_configured", lambda: True)

    item, = matcher_replay.replay([{"version": "v1", "label": "consider", "stratum": "inbox",
                                  "input": {"posting": posting, "profile": DEMO_PROFILE}}])

    assert item["current"] == "unavailable"
    if refused:
        assert item["status"] == "incomplete"
        assert item["screening_issues"] == ["model_refusal"]
        assert item["result"]["outcome"] == "needs_review"
    else:
        assert (item["status"], item["error"]) == ("error", "validation_error")
    assert item["usage"]["input_tokens"] == 6
    assert item["usage"]["output_tokens"] == 2


@pytest.mark.parametrize("items", [
    [],
    [{"version": "v1", "label": "skip", "original_queue": "inbox", "current": "strong"}],
    [{"version": "v1", "label": "skip", "original_queue": "inbox", "current": "unavailable", "input_digest": "digest"}],
])
def test_cli_rejects_an_unusable_baseline_before_replay(monkeypatch, capsys, items):
    monkeypatch.setattr("sys.argv", ["matcher_replay", "--baseline", "-"])
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps({"items": items})))
    monkeypatch.setattr(matcher_replay, "db", lambda: pytest.fail("Unusable baseline opened the database"))

    with pytest.raises(SystemExit) as exc:
        matcher_replay.main()

    assert exc.value.code == 2
    assert "No usable baseline cases" in capsys.readouterr().err


@pytest.mark.parametrize("legacy", [False, True], ids=["structured", "legacy"])
def test_replay_pairs_pay_exclusions_without_provider_calls(monkeypatch, legacy):
    posting = next(posting for posting in screening_postings() if posting["key"] == "lowpay")
    profile = DEMO_PROFILE
    if legacy:
        posting["salary_usd_max"] = posting.pop("salary_cap")["annual_maximum"]
        profile = {**DEMO_PROFILE, "criteria": {"salary_minimum": 108_000}}
    row = {"version": "v1", "label": "consider", "stratum": "excluded",
           "input": {"posting": posting, "profile": profile}}
    original_digest = matcher_replay.digest(row["input"])
    baseline = {"v1": {**row, "current": "excluded", "input_digest": original_digest}}
    monkeypatch.setattr(matcher_replay, "model_configured", lambda: True)
    monkeypatch.setattr(graph, "invoke_openai", lambda *_args, step: pytest.fail("Deterministic decision called provider"))

    item, = matcher_replay.replay([row], baseline=baseline)

    assert item["current"] == "excluded"
    assert item["result"]["pay_fit"] == "below_minimum"
    assert item["input_digest"] == matcher_replay.digest(row["input"]) == original_digest
    assert item["usage"] == {"model_calls": 0, "input_tokens": 0, "output_tokens": 0}
    assert item["cost_usd"] == 0


def test_fixture_cli_reports_partial_comparisons_as_inconclusive(monkeypatch, tmp_path, capsys):
    fixture = tmp_path / "panel.json"
    markdown = tmp_path / "summary.md"
    duty = "Own production data pipelines."
    fixture.write_text(json.dumps({"version": "test-v1", "profiles": {"data": DEMO_PROFILE}, "cases": [
        {"id": case, "profile": "data", "posting": {"title": "Data Engineer", "description": duty},
         "expected": {"outcome": "visible"}} for case in ("first", "second")
    ]}))
    reply = {"outcome": "needs_review", "reason": "The role owns production data pipelines.", "primary_work": "target",
             "requirements_fit": "unknown", "central_duty": duty, "evidence": [], "uncertainties": [],
             "eligibility": {"employer": {"country": None, "quote": None, "source": None}}}
    monkeypatch.setattr(matcher_replay, "model_configured", lambda: True)
    monkeypatch.setattr(matcher_replay, "db", lambda: pytest.fail("Fixture replay opened the database"))
    monkeypatch.setattr(graph, "exa_configured", lambda: True)
    monkeypatch.setattr(graph, "research", lambda *args, **kw: pytest.fail("Fixture replay searched the web"))
    monkeypatch.setattr(graph, "structured_model", lambda *args, **kw: object())
    monkeypatch.setattr(graph, "invoke_openai", lambda *args, step: {"parsed": reply, "raw": None})
    args = ["matcher_replay", "--fixtures", str(fixture), "--markdown", str(markdown)]
    monkeypatch.setattr("sys.argv", args)
    assert matcher_replay.main() == 0
    baseline = tmp_path / "baseline.json"
    baseline.write_text(capsys.readouterr().out)
    assert json.loads(baseline.read_text())["evaluation"]["verdict"] == "complete"

    monkeypatch.setattr("sys.argv", [*args, "--baseline", str(baseline), "--max-calls", "1"])
    assert matcher_replay.main() == 2
    candidate = json.loads(capsys.readouterr().out)
    assert candidate["evaluation"]["verdict"] == "inconclusive"
    assert candidate["evaluation"]["model_attempts"] == 1
    assert candidate["items"][1]["error"] == "call_budget_exhausted"
    assert set(candidate["comparison"]["summary"]) == {"case_count", "comparable", "unavailable", "by_status"}
    assert "1/2" in markdown.read_text()

    fixture.write_text(fixture.read_text().replace("test-v1", "test-v2"))
    monkeypatch.setattr(matcher_replay, "replay", lambda *args, **kw: pytest.fail("Changed panel made provider calls"))
    with pytest.raises(SystemExit, match="2"):
        matcher_replay.main()
    assert "Baseline fixture panel differs" in capsys.readouterr().err


def test_fixture_comparison_flags_a_new_false_drop_even_when_a_conflict_is_fixed():
    row = {"original_queue": None, "input_digest": "same", "model_attempts": 1, "elapsed_ms": 1}
    before = [
        {**row, "version": "keep", "label": "consider", "current": "strong", "expected": {"outcome": "visible"}},
        {**row, "version": "conflict", "label": "skip", "current": "strong", "expected": {"outcome": "excluded"}},
    ]
    after = [{**item, "current": "excluded"} for item in before]
    baseline = matcher_replay.index_cases(before)
    comparison = matcher_replay.compare_replays(baseline, matcher_replay.index_cases(after))
    score = matcher_replay.fixture_evaluation(after, baseline, comparison)
    assert score["verdict"] == "regressed"
    assert score["new_false_drops"] == ["keep"]
    assert score["fixed_checks"] == [("conflict", "outcome")]


@pytest.mark.parametrize("supported", [False, True], ids=["unrelated-duty", "hiring-restriction"])
def test_fixture_exclusions_require_the_right_evidence(monkeypatch, supported):
    _, panel = matcher_replay.fixture_panel(Path(__file__).parents[1] / "fixtures/screening_eval.json")
    row = next(case for case in panel if case["version"] == "remote-us-only")
    duty = row["input"]["posting"]["description"].split(". ", 1)[0] + "."
    restriction = "Remote applicants must live in the United States."
    options = []

    def reply(*_, step):
        return {"raw": None, "parsed": {"outcome": "needs_review", "reason": "The role matches the search brief.",
                "primary_work": "target", "requirements_fit": "unknown", "central_duty": duty,
                "uncertainties": [], "evidence": [], "eligibility": {"work_options": options,
                "employer": {"country": None, "quote": None, "source": None}}}}

    monkeypatch.setattr(matcher_replay, "model_configured", lambda: True)
    monkeypatch.setattr(graph, "structured_model", lambda *_args, **_kw: object())
    monkeypatch.setattr(graph, "invoke_openai", reply)
    before, = matcher_replay.replay([row], max_calls=1)
    options.append({"arrangement": "remote", "status": "excluded", "quote": restriction if supported else duty, "source": 0})
    after, = matcher_replay.replay([row], max_calls=1)
    assert after["current"] == "excluded"
    baseline = matcher_replay.index_cases([before])
    comparison = matcher_replay.compare_replays(baseline, matcher_replay.index_cases([after]))
    score = matcher_replay.fixture_evaluation([after], baseline, comparison)
    if supported:
        assert score["verdict"] == "improved" and not score["failures"]
    else:
        assert score["verdict"] != "improved" and "evidence" in score["failures"][row["version"]]


def test_fixture_cli_reuses_the_gateway_key_until_the_call_cap(monkeypatch, capsys):
    from rolewatch import jev

    panel = Path(__file__).parents[1] / "fixtures/screening_eval.json"
    monkeypatch.setattr("sys.argv", ["matcher_replay", "--fixtures", str(panel), "--engine", "jev", "--max-calls", "2"])
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "fixture-key")
    monkeypatch.setattr(matcher_replay, "db", lambda: pytest.fail("Fixture replay opened the database"))

    def respond(request, _timeout):
        assert request.get_header("Authorization") == "Bearer fixture-key"
        questions = json.loads(request.data)["questions"]
        return json.dumps({"answers": {
            name: {"probability": 0.0} if question["type"] == "boolean" else {
                "choice": choice, "probabilities": {candidate: float(candidate == choice) for candidate in question["criteria"]}}
            for name, question in questions.items()
            for choice in ["no_evidence" if "no_evidence" in question.get("criteria", {}) else "ambiguous"]
        }})

    monkeypatch.setattr(jev, "read_response", respond)
    assert matcher_replay.main() == 2
    report = json.loads(capsys.readouterr().out)
    assert [item["status"] for item in report["items"][:2]] == ["ok", "ok"]
    assert report["items"][2]["error"] == "call_budget_exhausted"
    assert report["evaluation"]["model_attempts"] == 2
