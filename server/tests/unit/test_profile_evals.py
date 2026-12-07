import json
from contextlib import contextmanager

import pytest

from rolewatch.evals import __main__ as cli, scorecard
from rolewatch.evals.recordings import Recorder
from rolewatch.evals.targets import resume_extraction, skill_analysis
from rolewatch.paid_usage import provider_observer


def openai_reply(parsed):
    return {"parsed": parsed, "raw": None, "raw_parsed_model": False,
            "parsing_error": None, "raised": False}


@contextmanager
def observed_output(parsed):
    token = provider_observer.set(lambda *args: openai_reply(parsed))
    try:
        yield
    finally:
        provider_observer.reset(token)


def test_resume_scores_grounding_source_recall_and_displayed_role_attribution():
    first = {"title": "Instrument Repairer", "company": "Foxtail Labs"}
    second = {"title": "Calibration Lead", "company": "Foxtail Labs"}
    repaired, cleaned, verified = "Rebuilt signal meters.", "Cleaned dial contacts.", "Verified pressure gauges."
    case = {"input": {"text": f"Foxtail Labs\nCalibration Lead\n{verified}\n"
                              f"Instrument Repairer\n{repaired}\n{cleaned}"},
            "expected": {"work_history": [
                {**first, "responsibilities": [repaired, cleaned]}, {**second, "responsibilities": [verified]},
            ]}}
    raw = {"work_history": [
        {**first, "location": "Atlantis", "responsibilities": [
            {"source": verified, "rewrite": "Checked pressure gauges."},
            {"source": repaired, "rewrite": "Restored signal meters."},
            {"source": cleaned, "rewrite": verified},
        ]},
        second,
    ]}

    with observed_output(raw):
        score = resume_extraction.score(case, resume_extraction.run(case))

    assert score["recall"]["responsibilities"] == {"found": 2, "expected": 3}
    assert score["misattributed_responsibilities"] == 2
    assert score["missed_fields"] == 1
    assert score["grounding"] == {"rejected": 1, "proposed": 8}
    assert score["failed_checks"] == ["missed_fields", "misattributed_responsibilities"]


@pytest.mark.parametrize("judge", [False, True])
def test_suggestions_cli_scores_and_replays_the_default_panel(tmp_path, monkeypatch, judge):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "fixture-key" if judge else "")
    title = "Gallery Access Attendant"
    generated = {"titles": [title, title.lower()], "work": ["Program lighting cues."]}
    probabilities = {"direction_0": 0.1, "support_0": 0.9, "direction_1": 0.9, "support_1": 0.1}
    dispatch = Recorder.dispatch

    def scripted_reply(self, calls, measurement, maximum, live_call):
        if measurement["step"] == "eval_judge":
            reply = {"parsed": {key: {"probability": value} for key, value in probabilities.items()},
                     "dollars": 0.002, "latency_ms": 800, "parsing_error": None}
        else:
            reply = {**openai_reply(generated), "dollars": 0.001, "latency_ms": 200}
        return dispatch(self, calls, measurement, maximum, lambda: reply)

    monkeypatch.setattr(Recorder, "dispatch", scripted_reply)
    recording = tmp_path / "recording"
    report, replay = recording / "report.json", tmp_path / "replay.json"
    assert cli.main(["search_suggestions", "--record", str(recording), "--out", str(report)]) == 0
    baseline = json.loads(report.read_text())
    dataset = baseline["header"]["dataset"]
    assert dataset == "tests/fixtures/suggestions_eval.json"
    assert baseline["coverage"]["completed"] == 24
    example = next(row for row in baseline["items"] if row["id"] == "museum-access-a")
    assert example["duplicates"] == example["copied_titles"] == 1
    assert example["off_direction"] == example["unsupported"] == (1 if judge else None)
    assert example["failed_checks"] == (["unsupported_suggestion"] if judge else [])
    assert baseline["cost"]["usd_per_item"] == 0.001
    assert baseline["cost"]["estimated_spend_usd"] == (0.072 if judge else 0.024)
    assert baseline["latency"]["item"]["p95_ms"] == 200
    if judge:
        assert baseline["latency"]["by_step"]["eval_judge"]["p95_ms"] == 800
    else:
        quality = baseline["quality"]
        assert quality["judgment_status"] == "unavailable"
        assert scorecard.impact_verdict(quality, quality, {}, case_count=24) == "inconclusive"

    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.delenv("AI_GATEWAY_API_KEY")
    assert cli.main(["search_suggestions", "--dataset", dataset, "--replay", str(recording),
                     "--baseline", str(report), "--out", str(replay)]) == 0
    result = json.loads(replay.read_text())
    assert result["comparison"]["changed_cases"] == []
    assert result["cost"]["live_calls"] == 0


@pytest.mark.parametrize(("quote", "source_name", "fact_id", "found", "priority", "failed"), [
    ("We use RTK GNSS on the coast", "RTK GNSS", "field", 1, 0, []),
    ("Applicants must know RTK GNSS", "RTK GNSS", "other", 1, 1, ["unsupported_claim"]),
    ("QGIS is preferred.", "QGIS", "field", 0, 0, ["unsupported_claim", "invalid_skill_evidence"]),
])
def test_skill_analysis_scores_quote_priority_and_fact_support(quote, source_name, fact_id, found, priority, failed):
    job = {"id": "survey", "title": "Field Survey Technician",
           "description": "We use RTK GNSS on the coast. Applicants must know RTK GNSS. QGIS is preferred."}
    case = {"input": {"postings": [job], "facts": {"field": "Operated an RTK rover.", "other": "Made maps in QGIS."},
                      "missing": []},
            "expected": {"survey": [{"name": "RTK GNSS", "aliases": ["RTK GPS"], "priority": "required",
                                     "evidence": "must know RTK GNSS", "fit": "documented", "fact_ids": ["field"]}]}}
    reply = {"postings": [{"id": "survey", "skills": [
        {"name": "RTK GPS", "source_name": source_name, "quote": quote, "fit": "documented",
         "fact_ids": [fact_id], "suggestion": None},
    ]}]}

    with observed_output(reply):
        score = skill_analysis.score(case, skill_analysis.run(case))

    assert score["skills"]["required"] == {"expected": 1, "found": found, "priority_supported": priority}
    assert score["fit_correct"] == found
    assert score["unsupported_claims"] == ("unsupported_claim" in failed)
    assert score["failed_checks"] == failed


def test_skill_analysis_reports_incomplete_batches_from_the_production_validator():
    case = {"input": {"postings": [{"id": "press", "title": "Print Operator", "description": "Preferred: prepress."}],
                      "facts": {}, "missing": []}, "expected": {"press": []}}

    with observed_output({"postings": []}):
        score = skill_analysis.score(case, skill_analysis.run(case))

    assert score["batch"] == {"expected": 1, "returned": 0, "accepted": 0, "returned_all": False}
    assert score["failed_checks"] == ["incomplete_batch"]
