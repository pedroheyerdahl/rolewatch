import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from rolewatch import criteria, discovery, paid_usage
from rolewatch.evals import scorecard
from rolewatch.evals.__main__ import main
from rolewatch.evals.recordings import Recorder
from rolewatch.evals.targets import discovery_planner


PANEL = Path(__file__).parents[1] / "fixtures/discovery_planner_eval.json"


def test_planner_scores_invalid_actions_against_frozen_payload():
    cases = {case["id"]: case for case in discovery_planner.cases(SimpleNamespace(dataset=PANEL))}
    feedback = cases["feedback-private-terms"]
    invalid = discovery.DiscoveryStep.model_validate({
        "queries": [{"query": "Senior data engineer remote Brazil ETL dbt", "scope": "boards",
                     "feedback_ids": ["application:203"]},
                    {"query": "Data engineer Hazel-Moonbridge", "scope": "web", "feedback_ids": ["made-up"]}],
        "inspect": [99], "resolve_jobgether": [99],
    })
    score = discovery_planner.score(feedback, invalid)
    assert score["current"] == "invalid"
    assert set(score["failed_checks"]) == {"action_budget", "inspection_id", "offer_id",
                                            "invalid_or_repeated_search", "private_query_detail"}

    reusable = cases["known-careers-index"]
    valid = discovery.DiscoveryStep.model_validate({
        "queries": [{"query": "data platform jobs", "scope": "site", "site_lead": 2}], "inspect": [2],
    })
    score = discovery_planner.score(reusable, valid)
    assert score["current"] == "valid"
    assert score["inspected_known_verified"] == 1


@pytest.mark.parametrize(("dataset", "verdict"), [
    ("panel", "reject"), ("unlabeled captures", "inconclusive"), ("mixed", "inconclusive"),
])
def test_planner_gate_requires_evidence_to_promote_a_candidate(dataset, verdict):
    recording = PANEL.parent / "recordings/discovery_planner/report.json"
    baseline = json.loads(recording.read_text())
    cases = {case["id"]: case for case in discovery_planner.cases(SimpleNamespace(dataset=PANEL))}
    if dataset == "unlabeled captures":
        baseline["panel"] = None
        for row in baseline["items"]:
            row["expected"].pop("verified_leads", None)
            row["expected"]["verification_unavailable"] = True
            row["inspected_known_verified"] = 0
        baseline["quality"] = discovery_planner.summary(baseline["items"])
    elif dataset == "mixed":
        capture = next(row for row in baseline["items"] if "verified_leads" not in row["expected"])
        capture["expected"]["verification_unavailable"] = True

    empty_step = discovery.DiscoveryStep(queries=[], inspect=[])
    rows = [
        row if dataset == "mixed" and "verified_leads" in row["expected"]
        else row | discovery_planner.score(cases[row["id"]], empty_step)
        for row in baseline["items"]
    ]
    report = scorecard.build_report(
        dict(baseline["header"]), baseline["panel"], rows, Recorder(), discovery_planner.summary,
        baseline, scorecard.index_cases(baseline["items"]), None,
    )

    assert report["gate"]["verdict"] == verdict
    assert report["quality"]["verified_inspection_labeled_cases"] == (0 if dataset == "unlabeled captures" else 3)


def test_only_completed_runs_supply_verification_labels_for_captured_cases(tmp_path):
    panel = json.loads(PANEL.read_text())
    (tmp_path / "a-panel.json").write_text(json.dumps(panel))
    capture = {**panel["cases"][0], "id": "saved-capture", "expected": {"verified_leads": [1]}}
    capture_path = tmp_path / "b-capture.json"
    capture_path.write_text(json.dumps(capture))

    cases = {case["id"]: case for case in discovery_planner.cases(SimpleNamespace(dataset=tmp_path))}
    assert cases["saved-capture"]["expected"]["verification_unavailable"] is True
    assert "verified_leads" not in cases["saved-capture"]["expected"]

    capture_path.write_text(json.dumps({**capture, "run_complete": True}))
    cases = {case["id"]: case for case in discovery_planner.cases(SimpleNamespace(dataset=tmp_path))}
    assert cases["saved-capture"]["expected"]["verified_leads"] == [1]
    assert "verification_unavailable" not in cases["saved-capture"]["expected"]


@pytest.mark.parametrize("capture_metadata", [
    {"id": "partial-capture", "run_complete": False},
    {"id": "123456789abcdef0123456789abcdef0-00"},
])
def test_versioned_panel_does_not_make_an_incomplete_capture_verified(tmp_path, capture_metadata):
    data = json.loads(PANEL.read_text())
    capture = {**data["cases"][0], **capture_metadata, "expected": {"verified_leads": [1]}}
    data["cases"].append(capture)
    panel = tmp_path / "mixed.json"
    panel.write_text(json.dumps(data))

    cases = {case["id"]: case for case in discovery_planner.cases(SimpleNamespace(dataset=panel))}

    expected = cases[capture["id"]]["expected"]
    assert expected["verification_unavailable"] is True
    assert "verified_leads" not in expected


def test_planner_projection_cache_misses_and_keyless_replay(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    calls = []

    def answer(_model, messages, **_kwargs):
        calls.append(json.loads(messages[-1][1]))
        return discovery.DiscoveryStep(queries=[], inspect=[])

    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", answer)
    cache = tmp_path / "cache"
    report, paired, replay = [tmp_path / name for name in ("baseline.json", "candidate.json", "replayed.json")]
    args = ["discovery_planner", "--dataset", str(PANEL), "--max-usd", "1"]
    assert main([*args, "--cache", str(cache), "--out", str(report)]) == 0
    baseline_calls = len(calls)
    assert baseline_calls == 12
    assert all("exclude_local_payroll" in call["brief"] for call in calls)

    fields = criteria.STAGE_FIELDS["discovery_planner"]
    monkeypatch.setitem(criteria.STAGE_FIELDS, "discovery_planner",
                        tuple(field for field in fields if field != "exclude_local_payroll"))
    assert main([*args, "--cache", str(cache), "--baseline", str(report), "--out", str(paired)]) == 0
    assert len(calls) == 2 * baseline_calls
    assert all("exclude_local_payroll" not in call["brief"] for call in calls[baseline_calls:])
    assert json.loads(paired.read_text())["coverage"]["comparable"] == 12

    monkeypatch.delenv("OPENAI_API_KEY")
    assert main(["discovery_planner", "--dataset", str(PANEL), "--replay", str(cache),
                 "--baseline", str(paired), "--out", str(replay)]) == 0
    assert len(calls) == 2 * baseline_calls
