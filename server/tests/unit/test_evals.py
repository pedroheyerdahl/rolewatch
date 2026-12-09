import json
from contextlib import nullcontext
from io import StringIO
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import UUID

import pytest
from langchain_core.exceptions import ModelRefusalError
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from rolewatch import graph, paid_usage, store
from rolewatch.evals import __main__ as cli, decision_set, recordings, scorecard
from rolewatch.evals.recordings import BudgetExhausted, CaseCalls, Recorder
from rolewatch.evals.targets import discovery_run, screening, screening_assessment, screening_confirm
from rolewatch.evals.targets.screening import replay_summary
from tests.screening_cases import DEMO_PROFILE, screening_postings


DUTY = "Own production data pipelines."


def write_panel(path, *cases):
    defaults = {"profile": "data", "posting": {"title": "Data Engineer", "description": DUTY},
                "expected": {"outcome": "visible"}}
    path.write_text(json.dumps({"version": "test-v1", "profiles": {"data": DEMO_PROFILE},
                                "cases": [{**defaults, **case} for case in cases]}))
    return path


def replay(rows, *, baseline=None, max_calls=None):
    recorder = Recorder(max_calls=max_calls)
    compiled = graph.build_graph(allow_research=max_calls is None)
    return [cli.evaluate_case(screening, {**row, "id": row["version"], "expected": row.get("expected"),
                                         "group": row.get("group"), "split": row.get("split"), "compiled": compiled,
                                         "report_fields": screening.report_fields(row)},
                              row["version"], 1, baseline, recorder) for row in rows]


def observed_reply(reply):
    def invoke(model, prompt, request, *, step):
        return paid_usage.observe_provider_call(
            "openai", step, {"model": "fixture", "prompt": prompt, "payload": request}, 0.1,
            lambda: {**reply(model, prompt, request, step=step), "dollars": 0.02, "latency_ms": 25},
        )

    return invoke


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


def test_decision_set_freezes_decisions_and_reports_good_kept_and_bad_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    posting = {"title": "Engineer", "company": "Acme", "description": "Build things."}
    job = {"restored": False, "posting": posting}
    bare = {"title": "Engineer", "company": "Acme"}
    jobs = [{**job, "id": "applied", "status": "Submitted"},
            {**job, "id": "declined", "status": "Decided not to apply"},
            {**job, "id": "imported", "status": "Submitted", "posting": bare},
            {**job, "id": "gone", "status": "Submitted", "posting": bare}]
    answers = {decision_set.JOBS: jobs, decision_set.REASONS: [{"id": "declined", "reason": "local-employer"}],
               decision_set.EMPLOYMENT: [], decision_set.INDEXED: [{"id": "imported", "posting": posting}],
               decision_set.PROFILE: [{"data": DEMO_PROFILE}]}
    monkeypatch.setattr(decision_set, "prod_rows", lambda query, _workspace: answers[query])
    workspace = UUID(int=1)

    # An import with no text is recovered from the job index. One found nowhere is counted.
    assert decision_set.refresh(tmp_path, workspace)["missing_text"] == 1
    # A later refresh keeps frozen cases when production no longer lists them and updates labels.
    answers[decision_set.JOBS] = [{**jobs[1], "status": "Interviewing"}]
    data = decision_set.refresh(tmp_path, workspace)
    labels = {case["id"]: (case["label"], case["reason"]) for case in data["cases"]}
    assert labels == {"applied": ("consider", None), "declined": ("consider", None), "imported": ("consider", None)}

    rows = [{**row, "original_queue": row["stratum"], "current": current} for row, current in zip(decision_set.decision_rows(tmp_path), ("strong", "excluded"))]
    rows[1].update(label="skip", reason="local-employer")
    lines = screening.markdown_details({"quality": replay_summary(rows), "items": rows}, None, None)
    assert "**Good kept 1 of 1 · bad removed 1 of 1**" in " ".join(lines)
    assert "| local-employer | 1 of 1 |" in lines


def test_comparison_counts_only_pairs_with_two_results():
    row = {"version": "paired", "label": "skip", "original_queue": "inbox", "input_digest": "same"}
    before = {key: {**row, "version": key, "current": "strong"} for key in ("paired", "failed", "baseline-only")}
    after = {"paired": {**row, "current": "excluded"}, "failed": {**before["failed"], "current": "unavailable"},
             "candidate-only": {**row, "version": "candidate-only", "current": "unavailable"}}
    report = scorecard.compare_replays(before, after, summarize=replay_summary)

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
    ({"quality": True}, "quality_membership_changed"),
])
def test_comparison_requires_matching_inputs_and_label(changes, status):
    row = {"version": "v1", "label": "consider", "original_queue": "inbox", "current": "strong",
           "input_digest": "same"}
    baseline = scorecard.index_cases([{**row, **changes}])
    report = scorecard.compare_replays(baseline, scorecard.index_cases([row]))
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
    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", lambda self, *args, **kwargs: model.invoke(*args, **kwargs))
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")

    item, = replay([{"version": "v1", "label": "consider", "stratum": "inbox",
                                  "input": {"posting": posting, "profile": DEMO_PROFILE}}])

    assert item["current"] == "unavailable"
    if refused:
        assert item["status"] == "error"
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
    monkeypatch.setattr("sys.argv", ["evals", "screening", "--baseline", "-"])
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps({"items": items})))
    monkeypatch.setattr(screening, "db", lambda: pytest.fail("Unusable baseline opened the database"))

    with pytest.raises(SystemExit) as exc:
        cli.main()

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
    original_digest = screening.digest(row["input"])
    baseline = {"v1": {**row, "current": "excluded", "input_digest": original_digest}}
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(graph, "invoke_openai", lambda *_args, step: pytest.fail("Deterministic decision called provider"))

    item, = replay([row], baseline=baseline)

    assert item["current"] == "excluded"
    assert item["result"]["pay_fit"] == "below_minimum"
    assert item["input_digest"] == screening.digest(row["input"]) == original_digest
    assert item["usage"] == {"model_calls": 0, "input_tokens": 0, "output_tokens": 0}
    assert item["cost_usd"] == 0


def test_fixture_cli_reports_partial_comparisons_as_inconclusive(monkeypatch, tmp_path, capsys):
    fixture = tmp_path / "panel.json"
    markdown = tmp_path / "summary.md"
    monkeypatch.setattr(cli, "WORKERS", 1)
    write_panel(fixture, {"id": "first"}, {"id": "second"})
    reply = {"outcome": "needs_review", "reason": "The role owns production data pipelines.", "primary_work": "target",
             "requirements_fit": "unknown", "central_duty": DUTY, "evidence": [], "uncertainties": [],
             "eligibility": {"employer": {"country": None, "quote": None, "source": None}}}
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(screening, "db", lambda: pytest.fail("Fixture replay opened the database"))
    monkeypatch.setenv("EXA_API_KEY", "test-exa")
    monkeypatch.setattr(graph, "research_employer", lambda *args, **kw: pytest.fail("Fixture replay searched the web"))
    monkeypatch.setattr(graph, "structured_model", lambda *args, **kw: object())
    monkeypatch.setattr(graph, "invoke_openai", observed_reply(lambda *args, step: {"parsed": reply, "raw": None}))
    args = ["evals", "screening", "--dataset", str(fixture), "--markdown", str(markdown)]
    monkeypatch.setattr("sys.argv", args)
    assert cli.main() == 0
    baseline = tmp_path / "baseline.json"
    baseline.write_text(capsys.readouterr().out)
    assert json.loads(baseline.read_text())["coverage"]["completed"] == 2

    monkeypatch.setattr("sys.argv", [*args, "--baseline", str(baseline), "--max-calls", "1"])
    assert cli.main() == 2
    candidate = json.loads(capsys.readouterr().out)
    assert candidate["gate"]["verdict"] == "inconclusive"
    assert candidate["cost"]["live_calls"] == 1
    assert candidate["items"][1]["error"] == "call_budget_exhausted"
    assert set(candidate["comparison"]["summary"]) == {"case_count", "comparable", "unavailable", "by_status"}
    assert "completed 1 · comparable 1" in markdown.read_text()

    fixture.write_text(fixture.read_text().replace("test-v1", "test-v2"))
    monkeypatch.setattr(graph, "invoke_openai", lambda *args, **kw: pytest.fail("Changed panel made provider calls"))
    with pytest.raises(SystemExit, match="2"):
        cli.main()
    assert "Baseline fixture panel differs" in capsys.readouterr().err


def test_fixture_comparison_flags_a_new_challenge_false_drop_even_when_a_conflict_is_fixed(tmp_path, monkeypatch):
    panel = tmp_path / "panel.json"
    baseline = tmp_path / "baseline.json"
    candidate = tmp_path / "candidate.json"
    restriction = "You must live in the United States."
    write_panel(panel, {"id": "keep", "split": "challenge"}, {
        "id": "conflict", "posting": {"title": "Data Engineer", "description": restriction},
        "expected": {"outcome": "excluded", "evidence": [[restriction]]},
    })

    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(screening, "run", lambda case: {"result": {"outcome": "strong"}})
    args = ["screening", "--dataset", str(panel)]
    assert cli.main([*args, "--out", str(baseline)]) == 0
    assert json.loads(baseline.read_text())["quality"]["missed_conflicts"] == ["conflict"]

    monkeypatch.setattr(screening, "run", lambda case: {
        "result": {"outcome": "excluded", "evidence": [{"quote": case["input"]["posting"]["description"]}]},
    })
    assert cli.main([*args, "--baseline", str(baseline), "--out", str(candidate)]) == 0
    report = json.loads(candidate.read_text())
    assert report["gate"]["component_verdict"] == "reject"
    assert report["quality"]["false_drops"] == ["keep"]
    assert report["quality"]["missed_conflicts"] == []
    assert {item["version"] for item in report["comparison"]["changed_cases"]} == {"conflict", "keep"}


def test_challenge_gate_rejects_an_additional_failure_of_an_existing_kind():
    baseline = {"challenge": {"split": "challenge", "failed_checks": {"incorrect_fit": 1}}}
    candidate = {"challenge": {"split": "challenge", "failed_checks": {"incorrect_fit": 2}}}
    header = {"target": "skill_analysis", "thresholds": scorecard.SCREENING_THRESHOLDS}
    before = {"header": header, "cost": {"usd_per_item": 1}, "latency": {"item": {"p95_ms": 100}}}

    def summarize(rows):
        return {"primary_errors": 0, "secondary_errors": sum(row["failed_checks"]["incorrect_fit"] for row in rows)}

    after = {**before, "cost": {"usd_per_item": 0.65}, "quality": summarize(candidate.values()),
             "comparison": {"summary": {"comparable": 1, "unavailable": 0}, "changed_cases": ["challenge"]}}
    assert scorecard.impact_gate(before, after, baseline, candidate, None, summarize)["verdict"] == "reject"


@pytest.mark.parametrize("supported", [False, True], ids=["unrelated-duty", "hiring-restriction"])
def test_fixture_exclusions_require_the_right_evidence(monkeypatch, tmp_path, supported):
    panel = json.loads((Path(__file__).parents[1] / "fixtures/screening_eval.json").read_text())
    case, = [case for case in panel["cases"] if case["id"] == "remote-us-only"]
    panel["cases"] = [case]
    dataset = tmp_path / "panel.json"
    dataset.write_text(json.dumps(panel))
    baseline = tmp_path / "baseline.json"
    candidate = tmp_path / "candidate.json"
    duty = case["posting"]["description"].split(". ", 1)[0] + "."
    restriction = "Remote applicants must live in the United States."
    options = []

    def reply(*_, step):
        return {"raw": None, "parsed": {"outcome": "needs_review", "reason": "The role matches the search brief.",
                "primary_work": "target", "requirements_fit": "unknown", "central_duty": duty,
                "uncertainties": [], "evidence": [], "eligibility": {"work_options": options,
                "employer": {"country": None, "quote": None, "source": None}}}}

    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(graph, "structured_model", lambda *_args, **_kw: object())
    monkeypatch.setattr(graph, "invoke_openai", observed_reply(reply))
    args = ["screening", "--dataset", str(dataset), "--max-calls", "1"]
    assert cli.main([*args, "--out", str(baseline)]) == 0
    assert json.loads(baseline.read_text())["quality"]["missed_conflicts"] == [case["id"]]
    options.append({"arrangement": "remote", "status": "excluded", "quote": restriction if supported else duty, "source": 0})
    assert cli.main([*args, "--baseline", str(baseline), "--out", str(candidate)]) == 0
    report = json.loads(candidate.read_text())
    item, = report["comparison"]["changed_cases"]
    assert item["version"] == case["id"]
    assert item["candidate_outcome"] == "excluded"
    assert report["quality"]["cases_missing_expected_evidence"] == (0 if supported else 1)
    if supported:
        assert report["quality"]["failures"] == {}
    else:
        assert "evidence" in report["quality"]["failures"][case["id"]]


def test_jev_fixture_records_both_providers_with_a_call_cap_and_replays_without_keys(tmp_path, monkeypatch, capsys):
    from rolewatch import jev

    panel = write_panel(tmp_path / "panel.json", {"id": "first"}, {"id": "second"})
    monkeypatch.setattr(cli, "WORKERS", 1)
    monkeypatch.setenv("ROLEWATCH_SCREENING_ENGINE", "jev")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "fixture-key")
    monkeypatch.setattr(screening, "db", lambda: pytest.fail("Fixture replay opened the database"))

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
    monkeypatch.setattr(graph, "invoke_openai", observed_reply(lambda *_, **__: {
        "raw": None, "parsing_error": None,
        "parsed": {"outcome": "plausible", "reason": "The role owns data pipelines.",
                   "evidence": [{"quote": DUTY, "fact_ids": []}], "uncertainties": [],
                   "primary_work": "target", "requirements_fit": "gaps", "central_duty": DUTY,
                   "eligibility": {"employer": {"country": None, "quote": None, "source": None}, "work_options": []}},
    }))
    directory = tmp_path / "recording"
    args = ["screening", "--dataset", str(panel), "--max-calls", "2"]
    assert cli.main([*args, "--record", str(directory)]) == 2
    report = json.loads(capsys.readouterr().out)
    first, second = report["items"]
    assert first["status"] == "ok" and [call["provider"] for call in first["calls"]] == ["jev", "openai"]
    assert second["error"] == "call_budget_exhausted"
    assert report["header"]["route"] == "jev"
    assert report["cost"]["live_calls"] == 2
    manifest = directory / recordings.RECORDING_METADATA
    settings = json.loads(manifest.read_text())
    assert settings["route"] == "jev"
    for key in ("ROLEWATCH_SCREENING_ENGINE", "OPENAI_API_KEY", "AI_GATEWAY_API_KEY"):
        monkeypatch.delenv(key)
    for route in ("jev", None):  # Earlier recordings only stored the providers.
        manifest.write_text(json.dumps({**settings, "route": route}))
        assert cli.main([*args, "--replay", str(directory)]) == 2
        replayed = json.loads(capsys.readouterr().out)
        assert replayed["header"]["route"] == "jev"
        assert replayed["coverage"]["by_status"] == {"ok": 1, "needs_recording": 1}
        assert replayed["items"][0]["calls"] == first["calls"]
        assert replayed["cost"]["live_calls"] == 0


def test_budget_counts_spent_and_concurrent_holds():
    from concurrent.futures import ThreadPoolExecutor
    from decimal import Decimal
    from threading import Barrier, Event

    recorder = Recorder(max_usd=Decimal("1"))
    entered = Barrier(3)
    release = Event()

    def live():
        entered.wait(timeout=5)
        assert release.wait(timeout=5)
        return {"dollars": 0.3, "latency_ms": 50}

    def call(case_id, invoke):
        return recorder.observe(CaseCalls(str(case_id)), "openai", "step", {"case": case_id}, Decimal("0.45"), invoke)

    with ThreadPoolExecutor(max_workers=3) as pool:
        calls = [pool.submit(call, case_id, live) for case_id in range(2)]
        try:
            entered.wait(timeout=5)
            assert recorder.spent + recorder.held == Decimal("0.9")
            with pytest.raises(BudgetExhausted):
                pool.submit(call, 2, lambda: pytest.fail("Dispatched above the cap")).result(timeout=5)
        finally:
            release.set()
        for future in calls:
            future.result(timeout=5)

    assert recorder.spent == Decimal("0.6")
    assert recorder.held == 0
    with pytest.raises(BudgetExhausted):
        call(3, lambda: pytest.fail("Ignored already-spent budget"))


@pytest.mark.parametrize(("cost", "p95", "retained_p95", "loss", "drops", "expected"), [
    (1.09, 111, 100, False, 0, "reject"),
    (0.89, 105, 111, False, 0, "reject"),
    (0.80, 95, 100, True, 0, "reject"),
    (0.89, 105, 107, False, 0, "pass"),
    (0.89, None, 107, False, 0, "inconclusive"),
    (0.80, 95, 100, False, 2, "reject"),
])
def test_promotion_combines_traffic_evidence_with_fixture_quality(cost, p95, retained_p95, loss, drops, expected):
    cases = {key: {"current": "strong"} for key in ("a", "b")}
    candidate = {key: {"current": "excluded"} for key in cases} if drops else cases
    header = {"target": "screening", "route": "screening", "thresholds": scorecard.SCREENING_THRESHOLDS}
    baseline = {"header": header}

    def summarize(rows):
        return {"primary_errors": sum(row["current"] == "excluded" for row in rows), "secondary_errors": 0}

    report = {**baseline, "quality": summarize(candidate.values()),
              "comparison": {"summary": {"comparable": 2, "unavailable": 0}, "changed_cases": list(cases) if drops else []}}
    evidence = {"adjudicated_quality": {"case_count": 100, "primary_before": 0, "primary_after": 0,
                                       "secondary_before": 0, "secondary_after": 0},
                "feature_review_complete": True, "challenge_complete": True,
                "lost_warranted_questions": ["traffic-opening"] if loss else [], "lost_supported_recommendations": [],
                "traffic_cost_before": 1, "traffic_cost_after": cost,
                "live_p95_before": 100, "live_p95_after": p95,
                "live_retained_p95_before": 100, "live_retained_p95_after": retained_p95}
    assert scorecard.impact_gate(baseline, report, cases, candidate, evidence, summarize, target=screening) == {
        "verdict": expected, "component_verdict": "reject" if drops else "neutral",
    }


def test_shared_cache_reuses_a_live_reply_without_dispatching_again(tmp_path):
    request = {"model": "fixture"}
    reply = {"dollars": 0.1, "latency_ms": 20}
    live = Recorder("cache", tmp_path)
    assert live.observe(CaseCalls("first"), "openai", "step", request, 0.2, lambda: reply) == reply
    cached = Recorder("cache", tmp_path, max_usd=0)
    assert cached.observe(CaseCalls("second"), "openai", "step", request, None,
                          lambda: pytest.fail("Cache hit called the provider")) == reply
    assert live.attempts == 1 and cached.attempts == cached.spent == 0


@pytest.mark.parametrize("mode", ["cache", "record"])
def test_private_recording_rejects_a_symlinked_step_directory(tmp_path, monkeypatch, mode):
    private = tmp_path / "data" / "evals"
    directory = private / "replies"
    directory.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (directory / "step").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", private)

    recorder = Recorder(mode, directory, private=True)
    with pytest.raises(ValueError, match="under the repository's data/evals/"):
        recorder.observe(CaseCalls("case"), "openai", "step", {"model": "fixture"}, 0.1,
                         lambda: pytest.fail("Dispatched with an unsafe destination"))
    assert not list(outside.iterdir())


@pytest.mark.parametrize(("target", "dataset", "override", "allowed", "excluded"), [
    ("screening", "screening_eval.json", "config.UNKNOWN", "graph.ASSESSMENT_MODEL", "jev.MODEL"),
    ("skill_analysis", "skill_analysis_eval.json", "application_stats.BATCH_SIZE",
     "application_stats.OPENAI_MODEL", "jev.MODEL"),
])
def test_unknown_override_lists_allowed_parameters_without_keys(monkeypatch, capsys, target, dataset,
                                                              override, allowed, excluded):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    panel = Path(__file__).parents[1] / "fixtures" / dataset
    with pytest.raises(SystemExit, match="2"):
        cli.main([target, "--dataset", str(panel), "--set", f"{override}=2"])
    error, parameters = capsys.readouterr().err.split("Valid constants: ", 1)
    assert f"Unknown override {override!r}" in error
    assert allowed in parameters
    assert override not in parameters and excluded not in parameters


@pytest.mark.parametrize("capture_mode", ["record", "cache"])
def test_cli_replays_the_production_graph_with_saved_overrides_and_no_key(monkeypatch, tmp_path, capture_mode):
    dataset = tmp_path / "panel.json"
    directory = tmp_path / "recording"
    baseline = directory / "report.json"
    candidate = tmp_path / "candidate.json"
    choices = {
        "outcome": "needs_review", "reason": "The role owns production data pipelines.", "primary_work": "target",
        "requirements_fit": "unknown", "central_duty": DUTY, "evidence": [], "uncertainties": [],
        "eligibility": {"employer": {"country": None, "quote": None, "source": None}},
    }
    write_panel(dataset, {"id": "opening"})

    live = []

    def invoke(model, messages, *, config):
        live.append(model.name)
        usage = {"input_tokens": 600, "output_tokens": 200, "total_tokens": 800}
        config["callbacks"][0].usage_metadata[model.name.partition(":")[2]] = usage
        return {"raw": AIMessage(content="", usage_metadata=usage),
                "parsed": model.schema.model_validate(choices), "parsing_error": None}

    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", invoke)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    model = "openai:gpt-6.1-terra"
    base = ["screening", "--dataset", str(dataset)]
    assert cli.main([*base, f"--{capture_mode}", str(directory), "--max-usd", "1",
                     "--set", f"graph.ASSESSMENT_MODEL={model}", "--out", str(baseline)]) == 0
    recorded = json.loads(baseline.read_text())
    assert live == [model]
    assert recorded["cost"]["estimated_spend_usd"] > 0

    monkeypatch.delenv("OPENAI_API_KEY")
    assert cli.main([*base, "--replay", str(directory), "--out", str(candidate)]) == 0
    assert json.loads(candidate.read_text())["header"]["overrides"] == {"graph.ASSESSMENT_MODEL": model}
    baseline.write_bytes(candidate.read_bytes())
    assert cli.main([*base, "--replay", str(directory), "--out", str(candidate)]) == 0
    replay_args = [*base, "--replay", str(directory), "--baseline", str(baseline), "--out", str(candidate)]
    assert cli.main(replay_args) == 0
    replayed = json.loads(candidate.read_text())
    assert replayed["comparison"]["changed_cases"] == []
    assert replayed["gate"]["verdict"] == "neutral"
    assert replayed["header"]["overrides"] == {"graph.ASSESSMENT_MODEL": model}
    assert recorded["cost"]["usd"] == replayed["cost"]["usd"]
    assert recorded["latency"]["item"] == replayed["latency"]["item"]
    assert replayed["cost"]["estimated_spend_usd"] == 0
    assert live == [model]

    changed = json.loads(baseline.read_text())
    changed["items"][0]["result"]["reason"] = "Different supported reason."
    baseline.write_text(json.dumps(changed))
    assert cli.main(replay_args) == 2
    assert json.loads(candidate.read_text())["comparison"]["changed_cases"][0]["changed_fields"] == ["result"]



def test_recording_keeps_each_reply_when_cases_share_a_request(tmp_path, monkeypatch):
    panel = tmp_path / "panel.json"
    directory = tmp_path / "replies"
    baseline, candidate = (tmp_path / name for name in ("baseline.json", "candidate.json"))
    write_panel(panel, {"id": "first"}, {"id": "second"})

    def run(case):
        def reply():
            return {"dollars": {"first": 0.01, "second": 0.02}[case["id"]], "latency_ms": 20}

        paid_usage.observe_provider_call("openai", "screening_assessment",
                                         {"model": "fixture", "prompt": "private request marker"}, 0.1, reply)
        return {"result": {"outcome": "strong"}}

    monkeypatch.setattr(screening, "run", run)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    args = ["screening", "--dataset", str(panel), "--repeat", "2"]
    assert cli.main([*args, "--record", str(directory), "--out", str(baseline)]) == 0
    monkeypatch.delenv("OPENAI_API_KEY")
    replay = [*args, "--replay", str(directory), "--baseline", str(baseline), "--out", str(candidate)]
    assert cli.main(replay) == 0
    assert [row["cost_usd"] for row in json.loads(candidate.read_text())["items"]] == [0.01, 0.02] * 2

    tapes = list((directory / "screening_assessment").rglob("*.json"))
    assert len(tapes) == 4
    assert all("private request marker" not in reply.read_text() for reply in tapes)
    tapes[0].unlink()
    assert cli.main(replay) == 2
    assert json.loads(candidate.read_text())["coverage"]["by_status"] == {"ok": 3, "needs_recording": 1}

    assert cli.main([*args, "--cache", str(directory), "--max-usd", "0", "--out", str(baseline)]) == 0
    cached = json.loads(baseline.read_text())
    assert cached["cost"]["live_calls"] == cached["cost"]["estimated_spend_usd"] == 0
    assert cli.main(replay) == 0
    assert json.loads(candidate.read_text())["cost"]["usd"] == cached["cost"]["usd"]


@pytest.mark.parametrize("has_manifest", [True, False], ids=["manifest", "legacy-cache"])
def test_cli_cannot_overwrite_a_shared_cache_as_a_recording(tmp_path, monkeypatch, capsys, has_manifest):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    panel = write_panel(tmp_path / "panel.json", {"id": "opening"})
    directory = tmp_path / "cache"
    manifest = directory / "recording.json"
    reply = directory / "screening_assessment" / ("a" * 64 + ".json")
    Recorder.save(reply, {"latency_ms": 1})
    if has_manifest:
        Recorder.save(manifest, {"providers": ["exa", "openai"], "shared_replies": True})
    original = manifest.read_bytes() if has_manifest else None

    with pytest.raises(SystemExit, match="2"):
        cli.main(["screening", "--dataset", str(panel), "--record", str(directory), "--max-usd", "0"])

    assert "shared reply cache" in capsys.readouterr().err
    assert (manifest.read_bytes() if manifest.exists() else None) == original


@pytest.mark.parametrize("capture_mode", ["record", "cache"])
def test_history_replay_keeps_recorded_provider_gates_when_exa_reply_is_missing(tmp_path, monkeypatch, capture_mode):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from uuid import uuid4

    from rolewatch import config

    workspace = uuid4()
    row = {"version": "history-item", "label": "consider", "stratum": "inbox",
           "input": {"posting": {"description": "Own production data pipelines."}, "profile": DEMO_PROFILE}}
    conn = SimpleNamespace(execute=lambda query: SimpleNamespace(fetchall=lambda: [row]))
    monkeypatch.setattr(screening, "replay_workspace_id", lambda value: workspace)
    monkeypatch.setattr(screening, "db", lambda: nullcontext(conn))
    monkeypatch.setattr(graph, "assess", lambda state: {"draft": graph.AssessmentDraft(graph.result("strong", "Relevant work."))})
    monkeypatch.setattr(graph, "needs_research", lambda state: config.exa_configured())

    dispatched = []

    def check_eligibility(state):
        def invoke():
            dispatched.append(True)
            return {"dollars": 0.01, "latency_ms": 20}

        paid_usage.observe_provider_call("exa", "eligibility_research", {"query": "company address"}, 0.1, invoke)
        return {}

    monkeypatch.setattr(graph, "research", check_eligibility)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("EXA_API_KEY", "fixture-key")
    directory = tmp_path / "tape"
    report = directory / "report.json"
    args = ["screening", "--workspace", str(workspace), "--out", str(report)]
    assert cli.main([*args, f"--{capture_mode}", str(directory)]) == 0

    step = directory / "eligibility_research"
    (reply,) = step.rglob("*.json")
    reply.unlink()
    if reply.parent != step:
        reply.parent.rmdir()
    step.rmdir()
    monkeypatch.delenv("EXA_API_KEY")
    if capture_mode == "cache":
        assert cli.main([*args, "--cache", str(directory)]) == 0
    monkeypatch.delenv("OPENAI_API_KEY")
    assert cli.main([*args, "--replay", str(directory)]) == (0 if capture_mode == "cache" else 2)
    expected = {"ok": 1} if capture_mode == "cache" else {"needs_recording": 1}
    assert json.loads(report.read_text())["coverage"]["by_status"] == expected
    assert dispatched == [True]


@pytest.mark.parametrize(("status", "unavailable", "mode", "private_sample", "insufficient"), [
    ("baseline_unavailable", 1, "cache", True, False),
    ("candidate_unavailable", 2, "cache", True, True),
    ("input_changed", 1, "cache", True, True),
    ("baseline_unavailable", 1, "replay", True, True),
    ("baseline_unavailable", 1, "cache", False, True),
])
def test_only_private_traffic_runs_allow_execution_failures_up_to_ten_percent(
        status, unavailable, mode, private_sample, insufficient):
    header = {"split": ["traffic"], "mode": mode}
    if private_sample:
        header["review_digest"] = "frozen sample"
    report = {"header": header,
              "coverage": {"total": 10, "completed": 10},
              "comparison": {"summary": {
                  "case_count": 10, "unavailable": unavailable, "by_status": {status: unavailable},
              }}}
    assert scorecard.insufficient_coverage(report) is insufficient


@pytest.mark.parametrize(("failure", "verdict"), [
    (None, "pass"),
    ("timeout", "inconclusive"),
    ("budget_exhausted", "inconclusive"),
])
def test_frozen_sample_runs_both_arms_but_provider_failures_block_promotion(tmp_path, monkeypatch, failure, verdict):
    private = tmp_path / "data/evals"
    sample = private / "sample"
    sample.mkdir(parents=True)
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", private)
    envelope = {"posting": {"description": DUTY}, "profile": DEMO_PROFILE, "review_fingerprint": "saved"}
    cases = [{"id": str(n), "employer": "example", "result": None, "input": envelope,
              "traffic": True, "quality": n == 1, "replayable": True, "user_decision": {"action": "skip"}}
             for n in range(20)]
    cases[0].update(traffic=False, label="skip", stratum="inbox")
    cases[-1].update(input=None, replayable=False)
    workspace = "00000000-0000-0000-0000-000000000001"
    (sample / "sample.json").write_text(json.dumps({
        "version": "screening-sample-v1", "workspace": workspace, "cases": cases,
    }))
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    question = {"experience": "Operating Flink", "quote": DUTY, "fact_id": "flink"}
    baseline, candidate, markdown, evidence = (private / name for name in (
        "baseline.json", "candidate.json", "candidate.md", "evidence.json",
    ))
    evidence_fields = {
        "adjudicated_quality": dict(case_count=1, primary_before=0, primary_after=0, secondary_before=0, secondary_after=0),
        "feature_review_complete": True, "challenge_complete": True,
        "lost_warranted_questions": [], "lost_supported_recommendations": [],
        "traffic_cost_before": 1, "traffic_cost_after": 0.8, "live_p95_before": 100, "live_p95_after": 95,
        "live_retained_p95_before": 100, "live_retained_p95_after": 95,
    }
    candidate_note = "Test verdict."

    def run(case):
        assert case["input"] == envelope
        assert paid_usage.current_workspace_id() is None
        result = graph.result("needs_review", candidate_note)
        if not baseline.exists():
            if case["id"] == "0" and failure == "timeout":
                raise TimeoutError("Synthetic outage.")
            if case["id"] == "0" and failure == "budget_exhausted":
                return observed_reply(lambda *a, **kw: pytest.fail("Dispatched above the budget"))(
                    None, "", {}, step="screening_assessment")
            if case["quality"]:
                result["profile_question"] = question
        return {"result": result}

    monkeypatch.setattr(screening, "run", run)
    args = ["screening", "--dataset", str(sample), "--max-usd", "0"]
    if failure is None:
        for invalid in ([], ["--workspace", "00000000-0000-0000-0000-000000000002"]):
            with pytest.raises(SystemExit, match="2"):
                cli.main([*args, *invalid, "--out", str(baseline)])
            assert not baseline.exists()
    args += ["--workspace", workspace]
    if failure is None:
        shared = tmp_path / "shared"
        dataset_file = sample / "sample.json"
        frozen_sample = dataset_file.read_bytes()
        for unsafe in ([], ["--out", str(shared / "report.json")],
                       ["--out", str(dataset_file)],
                       ["--out", str(candidate), "--markdown", str(shared / "report.md")],
                       ["--out", str(candidate), "--cache", str(shared / "cache")]):
            with pytest.raises(SystemExit, match="2"):
                cli.main([*args, *unsafe])
            assert not candidate.exists() and not shared.exists()
        assert dataset_file.read_bytes() == frozen_sample
        with pytest.raises(SystemExit, match="2"):
            cli.main(["screening", "--dataset", str(sample), "--workspace", workspace, "--out", str(baseline)])
        assert not baseline.exists()
    with store.bind_workspace(UUID(workspace)):
        assert cli.main([*args, "--out", str(baseline)]) == 0
    if failure is None:
        original_report = baseline.read_bytes()
        with pytest.raises(SystemExit, match="2"):
            cli.main([*args, "--baseline", str(baseline), "--out", str(baseline)])
        assert baseline.read_bytes() == original_report
    compare = [*args, "--baseline", str(baseline), "--out", str(candidate), "--markdown", str(markdown)]
    assert cli.main(compare) == 0
    before = json.loads(baseline.read_text())
    reviewed = json.loads(candidate.read_text())
    evidence_fields.update(baseline_review_digest=before["header"].get("review_digest"),
                           candidate_review_digest=reviewed["header"].get("review_digest"))
    evidence.write_text(json.dumps(evidence_fields))
    with_evidence = [*compare, "--promotion-evidence", str(evidence)]
    assert cli.main(with_evidence) == 0
    after = json.loads(candidate.read_text())
    if failure is None:
        before["items"][1]["screening_features"]["recommended"] = True
        baseline.write_text(json.dumps(before))
        assert cli.main(with_evidence) == 0
        assert json.loads(candidate.read_text())["gate"]["reason"] == "promotion_evidence_mismatch"
        baseline.write_bytes(original_report)
        candidate_note = "Changed after review."
        assert cli.main(with_evidence) == 0
        changed_report = json.loads(candidate.read_text())
        assert changed_report["gate"]["verdict"] == "inconclusive"
        assert changed_report["gate"]["reason"] == "promotion_evidence_mismatch"
    assert after["header"]["budget"]["max_calls"] is None
    assert after["coverage"]["completed"] == 19
    assert after["comparison"]["summary"]["comparable"] == (19 if failure is None else 18)
    assert after["items"][-1]["status"] == "input_unavailable"
    assert after["gate"]["verdict"] == verdict
    if failure is not None:
        assert before["items"][0]["status"] == ("error" if failure == "timeout" else failure)
    assert before["items"][1]["result"]["profile_question"] == question
    changed = [row for row in after["comparison"]["changed_cases"] if row["changed_fields"]]
    assert [(row["version"], row["changed_fields"]) for row in changed] == [("1", ["result", "screening_features"])]
    assert after["items"][1]["quality"]
    assert all(row["traffic"] and row["expected"] is None and "label" not in row for row in after["items"])
    assert "Quality subset 1/1 completed" in markdown.read_text()
    assert all(path.stat().st_mode & 0o777 == 0o600 for path in (baseline, candidate, markdown))


def test_discovery_eval_refuses_a_nonlocal_postgresql_server(monkeypatch):
    monkeypatch.setenv("ROLEWATCH_EVAL_DB_URL", "postgresql://remote.example/eval")
    admin = SimpleNamespace(info=SimpleNamespace(hostaddr="192.0.2.42"))
    monkeypatch.setattr(discovery_run.psycopg, "connect", lambda *args, **kwargs: nullcontext(admin))

    with pytest.raises(ValueError, match="dedicated local PostgreSQL"):
        with discovery_run.disposable_database():
            pytest.fail("The evaluator reached database creation")


def test_discovery_eval_signals_screening_to_stop_when_the_provider_budget_ends():
    stopped = Event()

    def exhaust(*args):
        raise BudgetExhausted("call_budget_exhausted")

    token = paid_usage.provider_observer.set(exhaust)
    try:
        with discovery_run.capture_planner({}, stopped), pytest.raises(BudgetExhausted):
            paid_usage.provider_observer.get()("openai", "screening_assessment", {}, 0, None)
    finally:
        paid_usage.provider_observer.reset(token)
    assert stopped.is_set()


def test_confirmation_score_does_not_credit_rejecting_an_invalid_profile_citation(monkeypatch):
    quote = "Current CPA licensure is mandatory."
    posting = {**screening_postings()[0], "description": f"{DUTY} {quote}"}
    envelope = {"posting": posting, "profile": DEMO_PROFILE}
    eligibility = graph.Eligibility(employer=graph.EmployerFinding(country=None, source=None, quote=None))
    draft = graph.AssessmentDraft(
        {**graph.result("needs_review", "CPA status is unknown."), "primary_work": "target"},
        graph.ScreeningFindings(eligibility=eligibility, qualification_conflict=graph.Evidence(
            quote=quote, fact_ids=["unknown-profile-id"],
        )),
        facts=graph.profile_facts(DEMO_PROFILE),
    )
    monkeypatch.setattr(graph, "invoke_screening", lambda *a, **kw: pytest.fail("Invalid citations need no call"))
    output = graph.confirm({"input": envelope, "draft": draft})
    score = screening_confirm.score({"input": envelope, "expected": {"outcome": "visible"}}, (draft, output))
    assert not score["proposed_exclusion"]
    assert not score["unsupported_exclusion_stopped"]


@pytest.mark.parametrize("feature", ["recommended", "profile_question_warranted"])
def test_screening_assessment_rejects_newly_lost_features(feature):
    case = {"id": "opening", "current": "needs_review", "expected": {feature: True}}
    baseline = {"opening": {**case, "failed_checks": {}}}
    assert screening_assessment.gate_verdict("pass", report={"items": [case | {"failed_checks": {}}]},
                                             baseline=baseline)["verdict"] == "pass"
    changed = {**case, "failed_checks": {feature: False}}
    assert screening_assessment.gate_verdict("pass", report={"items": [changed]},
                                             baseline=baseline)["verdict"] == "reject"
