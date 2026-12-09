import json
from contextlib import contextmanager

import pytest

from rolewatch.evals import __main__ as cli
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


def test_resume_reserves_exact_role_matches_before_fallback_matching():
    role = {"title": "Instrument Repairer", "company": "Foxtail Labs"}
    repaired, verified = "Rebuilt signal meters.", "Verified pressure gauges."
    dated = {**role, "period": "2024"}
    case = {"input": {"text": f"Foxtail Labs\nInstrument Repairer\n{repaired}\n2024\n{verified}"},
            "expected": {"work_history": [
                {**role, "responsibilities": [repaired]}, {**dated, "responsibilities": [verified]},
            ]}}
    raw = {"work_history": [
        {**dated, "responsibilities": [{"source": verified}]},
        {**role, "responsibilities": [{"source": repaired}]},
    ]}

    with observed_output(raw):
        score = resume_extraction.score(case, resume_extraction.run(case))

    assert score["failed_checks"] == []


def test_suggestions_cli_requires_the_judge_without_replay(monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    monkeypatch.setattr(Recorder, "dispatch", lambda *_: pytest.fail("The runner attempted a paid call"))
    with pytest.raises(SystemExit, match="2"):
        cli.main(["search_suggestions"])
    assert "AI_GATEWAY_API_KEY" in capsys.readouterr().err


@pytest.mark.parametrize("mode", ["record", "cache"])
def test_suggestions_cli_scores_and_replays_the_default_panel(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "fixture-key")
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
    assert cli.main(["search_suggestions", f"--{mode}", str(recording), "--out", str(report)]) == 0
    baseline = json.loads(report.read_text())
    dataset = baseline["header"]["dataset"]
    assert dataset == "tests/fixtures/suggestions_eval.json"
    assert baseline["coverage"]["completed"] == 24
    example = next(row for row in baseline["items"] if row["id"] == "museum-access-a")
    assert example["duplicates"] == example["copied_titles"] == 1
    assert example["off_direction"] == example["unsupported"] == 1
    assert example["failed_checks"] == {"unsupported_suggestion": 1, "off_direction": 1}
    blank_direction = next(row for row in baseline["items"] if row["id"] == "museum-access-open")
    assert blank_direction["off_direction"] == 0
    assert blank_direction["unsupported"] == 1
    quality = baseline["quality"]
    assert quality["secondary_errors"] == quality["duplicates"] + quality["copied_titles"] + (quality["off_direction"] or 0)
    assert baseline["cost"]["usd_per_item"] == 0.001
    assert baseline["cost"]["estimated_spend_usd"] == 0.072
    assert baseline["latency"]["item"]["p95_ms"] == 200
    assert baseline["latency"]["by_step"]["eval_judge"]["p95_ms"] == 800

    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.delenv("AI_GATEWAY_API_KEY")
    assert cli.main(["search_suggestions", "--dataset", dataset, "--replay", str(recording),
                     "--baseline", str(report), "--out", str(replay)]) == 0
    result = json.loads(replay.read_text())
    assert result["comparison"]["changed_cases"] == []
    assert result["cost"]["live_calls"] == 0
    if mode == "cache":
        assert cli.main(["search_suggestions", "--replay", str(recording), "--baseline", str(replay),
                         "--out", str(tmp_path / "second-replay.json")]) == 0


@pytest.mark.parametrize(("quote", "source_name", "fact_id", "found", "priority", "failed"), [
    ("We use RTK GNSS on the coast", "RTK GNSS", "field", 1, 0, {"missing_priority_evidence": 1}),
    ("Applicants must know RTK GNSS", "RTK GNSS", "other", 1, 1, {"unsupported_claim": 1}),
    ("QGIS is preferred.", "QGIS", "field", 0, 0,
     {"unsupported_claim": 1, "invalid_skill_evidence": 1, "missing_skill": 1}),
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


def test_skill_analysis_scores_missed_and_incorrect_fits_and_unexpected_skills():
    expected = {
        "name": "RTK GNSS", "priority": "required", "evidence": "Applicants must know RTK GNSS",
        "fit": "documented", "fact_ids": ["field"],
    }
    case = {"expected": {"survey": [expected, {**expected, "name": "QGIS"}]}}
    findings = {"survey": [
        {"name": "RTK GNSS", "quote": expected["evidence"], "fit": "missing", "fact_ids": []},
        {"name": "Communication", "quote": "communicate schedule changes", "fit": "missing", "fact_ids": []},
    ]}
    score = skill_analysis.score(case, (findings, [{"id": "survey"}]))
    summary = skill_analysis.summary([{**case, **score}])

    assert score["failed_checks"] == {"missing_skill": 1, "incorrect_fit": 1, "unexpected_skill": 1}
    assert summary["primary_errors"] == 0
    assert summary["secondary_errors"] == 3


def test_skill_analysis_reports_incomplete_batches_from_the_production_validator():
    case = {"input": {"postings": [{"id": "press", "title": "Print Operator", "description": "Preferred: prepress."}],
                      "facts": {}, "missing": []}, "expected": {"press": []}}

    with observed_output({"postings": []}):
        score = skill_analysis.score(case, skill_analysis.run(case))

    assert score["batch"] == {"expected": 1, "returned": 0, "accepted": 0, "returned_all": False}
    assert score["failed_checks"] == {"incomplete_batch": 1}
