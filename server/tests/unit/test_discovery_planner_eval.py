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


@pytest.mark.parametrize(("unlabeled_capture", "verdict"), [(False, "reject"), (True, "inconclusive")])
def test_planner_gate_requires_evidence_to_promote_an_empty_candidate(unlabeled_capture, verdict):
    recording = PANEL.parent / "recordings/discovery_planner/report.json"
    baseline = json.loads(recording.read_text())
    cases = {case["id"]: case for case in discovery_planner.cases(SimpleNamespace(dataset=PANEL))}
    if unlabeled_capture:
        baseline["panel"] = None
        for row in baseline["items"]:
            row["expected"].pop("verified_leads", None)
            row["inspected_known_verified"] = 0
        baseline["quality"] = discovery_planner.summary(baseline["items"])
    empty_step = discovery.DiscoveryStep(queries=[], inspect=[])
    rows = [row | discovery_planner.score(cases[row["id"]], empty_step) for row in baseline["items"]]
    report = scorecard.build_report(
        dict(baseline["header"]), baseline["panel"], rows, Recorder(), discovery_planner.summary,
        baseline, scorecard.index_cases(baseline["items"]), None,
    )

    assert report["quality"]["primary_errors"] == 0
    assert report["quality"]["inspected_known_verified"] == 0
    assert report["gate"]["verdict"] == verdict
    assert report["quality"]["verified_inspection_labeled_cases"] == (0 if unlabeled_capture else 3)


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
