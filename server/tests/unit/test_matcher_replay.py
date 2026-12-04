import json
from io import StringIO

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


@pytest.mark.parametrize("legacy_currency", [
    pytest.param(None, id="structured"),
    pytest.param({"pay_currency": "USD"}, id="legacy-cap"),
    pytest.param({}, id="legacy-cap-and-currency"),
])
def test_replay_pairs_pay_exclusions_without_provider_calls(monkeypatch, legacy_currency):
    posting = next(posting for posting in screening_postings() if posting["key"] == "lowpay")
    profile = DEMO_PROFILE
    if legacy_currency is not None:
        posting["salary_usd_max"] = posting.pop("salary_cap")["annual_maximum"]
        profile = {**DEMO_PROFILE, "criteria": {"salary_minimum": 108_000, **legacy_currency}}
    row = {"version": "v1", "label": "consider", "stratum": "excluded",
           "input": {"posting": posting, "profile": profile}}
    original_digest = matcher_replay.digest(row["input"])
    baseline = {"v1": {**row, "current": "excluded", "input_digest": original_digest}}
    monkeypatch.setattr(matcher_replay, "model_configured", lambda: True)
    monkeypatch.setattr(graph, "invoke_openai", lambda *_args: pytest.fail("Deterministic decision called provider"))

    item, = matcher_replay.replay([row], baseline=baseline)

    assert item["current"] == "excluded"
    assert item["result"]["pay_fit"] == "below_minimum"
    assert item["input_digest"] == matcher_replay.digest(row["input"]) == original_digest
    assert item["usage"] == {"model_calls": 0, "input_tokens": 0, "output_tokens": 0}
    assert item["cost_usd"] == 0
