from argparse import Namespace
from contextlib import contextmanager

import pytest

from rolewatch.evals.targets import resume_extraction, search_suggestions, skill_analysis
from rolewatch.paid_usage import provider_observer


@contextmanager
def observed_outputs(**outputs):
    """Feed parsed replies through the production provider boundary."""
    def observe(provider, step, request, maximum, live_call):
        if provider == "jev":
            assert step == "eval_judge"
            assert len(request["questions"]) == 4
            return {"parsed": {key: {"probability": value} for key, value in outputs[step].items()},
                    "parsing_error": None}
        return {"parsed": outputs[step], "raw": None, "raw_parsed_model": False,
                "parsing_error": None, "raised": False}

    token = provider_observer.set(observe)
    try:
        yield
    finally:
        provider_observer.reset(token)


def test_resume_scores_literal_responsibilities_under_their_original_roles():
    first = {"title": "Instrument Repairer", "company": "Foxtail Labs"}
    second = {"title": "Calibration Lead", "company": "Foxtail Labs"}
    case = {"input": {"text": "Foxtail Labs\nCalibration Lead\nVerified pressure gauges.\n"
                              "Instrument Repairer\nRebuilt signal meters.\n"},
            "expected": {"work_history": [
                {**first, "responsibilities": ["Rebuilt signal meters."]},
                {**second, "responsibilities": ["Verified pressure gauges."]},
            ]}}
    raw = {"work_history": [
        {**first, "location": "Atlantis", "responsibilities": [
            {"source": "Verified pressure gauges.", "rewrite": "Checked pressure gauges."},
            {"source": "Rebuilt signal meters.", "rewrite": "Restored signal meters."},
        ]},
        second,
    ]}

    with observed_outputs(resume_extraction=raw):
        score = resume_extraction.score(case, resume_extraction.run(case))

    assert score["recall"]["responsibilities"] == {"found": 1, "expected": 2}
    assert score["misattributed_responsibilities"] == 1
    assert score["missed_fields"] == 1
    assert score["grounding"] == {"rejected": 1, "proposed": 7}
    assert score["failed_checks"] == ["missed_fields", "misattributed_responsibilities"]


@pytest.mark.parametrize("judge", [False, True])
def test_suggestions_separate_generated_duplicates_and_two_judgments(judge):
    case = {"input": {"profile": {"work_history": [{"title": "Lighting Technician", "responsibilities": []}]},
                      "direction": "Move toward museum exhibit lighting."},
            "judge": judge}
    replies = {"search_suggestions": {"titles": ["Lighting Technician", "lighting technician"],
                                      "work": ["Program lighting cues for museum exhibits."]},
               "eval_judge": {"direction_0": 0.1, "support_0": 0.9, "direction_1": 0.9, "support_1": 0.1}}

    with observed_outputs(**replies):
        score = search_suggestions.score(case, search_suggestions.run(case))

    assert score["duplicates"] == 1
    assert score["copied_titles"] == 1
    assert score["off_direction"] == (1 if judge else None)
    assert score["unsupported"] == (1 if judge else None)
    assert score["failed_checks"] == (["unsupported_suggestion"] if judge else [])


@pytest.mark.parametrize(("quote", "priority_supported"), [
    ("We use RTK GNSS on the coast", 0),
    ("Applicants must know RTK GNSS", 1),
])
def test_skill_analysis_scores_priority_and_rejects_real_but_irrelevant_fact_ids(quote, priority_supported):
    job = {"id": "survey", "title": "Field Survey Technician",
           "description": "We use RTK GNSS on the coast. Applicants must know RTK GNSS."}
    case = {"input": {"postings": [job], "facts": {"field": "Operated an RTK rover.", "other": "Made maps in QGIS."},
                      "missing": []},
            "expected": {"survey": [{"name": "RTK GNSS", "priority": "required",
                                     "evidence": "must know RTK GNSS",
                                     "fit": "documented", "fact_ids": ["field"]}]}}
    reply = {"postings": [{"id": "survey", "skills": [
        {"name": "RTK GNSS", "source_name": "RTK GNSS", "quote": quote, "fit": "documented",
         "fact_ids": ["other"], "suggestion": None},
    ]}]}

    with observed_outputs(skill_analysis=reply):
        score = skill_analysis.score(case, skill_analysis.run(case))

    assert score["skills"]["required"] == {"expected": 1, "found": 1, "priority_supported": priority_supported}
    assert score["fit_correct"] == 1
    assert score["unsupported_claims"] == 1
    assert score["failed_checks"] == ["unsupported_claim"]
    assert score["batch"]["returned_all"]


def test_skill_analysis_reports_incomplete_batches_from_the_production_validator():
    case = {"input": {"postings": [{"id": "press", "title": "Print Operator", "description": "Preferred: prepress."}],
                      "facts": {}, "missing": []}, "expected": {"press": []}}

    with observed_outputs(skill_analysis={"postings": []}):
        score = skill_analysis.score(case, skill_analysis.run(case))

    assert score["batch"] == {"expected": 1, "returned": 0, "accepted": 0, "returned_all": False}
    assert score["failed_checks"] == ["incomplete_batch"]


def test_suggestions_judge_is_available_during_keyless_replay(monkeypatch):
    from rolewatch.config import replay_providers

    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    args = Namespace(dataset="tests/fixtures/suggestions_eval.json", workspace=None, current_brief=False)
    token = replay_providers.set(frozenset({"openai", "jev"}))
    try:
        assert all(case["judge"] for case in search_suggestions.cases(args))
    finally:
        replay_providers.reset(token)
    assert not any(case["judge"] for case in search_suggestions.cases(args))


def test_comparison_with_unavailable_suggestion_judgments_is_inconclusive():
    from rolewatch.evals.scorecard import impact_verdict

    quality = search_suggestions.summary([])
    assert quality["primary_errors"] is None
    assert impact_verdict(quality, quality, {}, case_count=1) == "inconclusive"
