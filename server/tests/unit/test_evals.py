import base64
import json
from contextlib import nullcontext
from io import StringIO
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import UUID

import pytest
import zstandard
from langchain_core.exceptions import ModelRefusalError
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from rolewatch import config, content_hash, description_facts, graph, paid_usage, store
from rolewatch.boards.facts import board_facts
from rolewatch.evals import __main__ as cli, decision_set, recordings, scorecard
from rolewatch.evals.recordings import BudgetExhausted, CaseCalls, Recorder
from rolewatch.evals.targets import screening, source_discovery
from rolewatch.evals.targets.screening import replay_summary
from rolewatch.posting_facts import ApplicationRequirement, Claim, Fact, PostingFacts, WorkOption
from rolewatch.evals.posting_facts_sample import posting_board_facts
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
    compiled = graph.build_graph()
    return [cli.evaluate_case(screening, {**row, "id": row["version"], "expected": row.get("expected"),
                                         "group": row.get("group"), "split": row.get("split"), "compiled": compiled,
                                         "report_fields": screening.report_fields(row)},
                              row["version"], 1, baseline, recorder) for row in rows]


def on_board(posting, kind="web", payload=None):
    return {**posting, "board_facts": posting_board_facts(kind, payload or {}, posting)}


def read_description(monkeypatch, facts=None):
    """The description step reads the given facts without a model call."""
    monkeypatch.setattr(description_facts, "extract", lambda posting, _step: (facts or PostingFacts(), {}))


def observed_reply(reply):
    """The test's reply for each screening call, and a fixed score for the rank step after it."""
    def invoke(model, prompt, request, *, step, context=None):
        answer = (lambda: {"parsed": {"score": 50}, "raw": None}) if step == "preference_rank" else (
            lambda: reply(model, prompt, request, step=step))
        return paid_usage.observe_provider_call(
            "openai", step, {"model": "fixture", "prompt": prompt, "context": context, "payload": request}, 0.1,
            lambda: {**answer(), "dollars": 0.02, "latency_ms": 25},
        )

    return invoke


def test_replay_summary_compares_same_labeled_items():
    rows = [
        {"label": "consider", "original_queue": "excluded", "current": "strong",
         "version": "one", "application_stage": "Rejected", "group": "Acme", "index_location_excluded": True},
        {"label": "consider", "original_queue": "inbox", "current": "needs_review"},
        {"label": "consider", "original_queue": "excluded", "current": "unavailable",
         "version": "two", "application_stage": "Submitted", "group": "Acme"},
        {"label": "skip", "original_queue": "excluded", "current": "excluded"},
        {"label": "skip", "original_queue": "inbox", "current": "unavailable"},
    ]
    summary = replay_summary(rows)
    assert summary["labeled_consider"] == 3
    assert summary["applied"] == {"total": 2, "employers": 1, "checked": 1,
                                  "before_ranking": 0, "kept": 0}
    assert screening.application_coverage([*rows, dict(rows[0], index_location_excluded=False)]) == summary["applied"]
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
    items = [{"label": "skip", "reason": "local-employer", "current": "excluded"},
             {"label": "flag", "reason": "missing-skills", "current": "plausible", "result": {"requirements_fit": "gaps"}},
             {"label": "flag", "reason": "missing-skills", "current": "strong", "result": {}},
             {"label": "flag", "reason": "country-restriction", "current": "excluded"},
             {"label": "flag", "reason": "missing-skills", "current": "unavailable"}]
    lines = screening.markdown_details({"quality": summary, "items": items}, None, None)
    assert "| local-employer | 1 of 1 |" in lines
    assert "**Flagged correctly 1 of 4** (hidden by a location rule for a location decline 0, by another setting 0) · shown without a flag 1 · hidden 1 · unavailable 1" in lines
    assert any(line.startswith("**Good kept ") for line in lines)


@pytest.mark.parametrize(("reason", "current", "card", "right"), [
    ("missing-skills", "needs_review", {"outcome": "needs_review"}, True),
    ("missing-skills", "plausible", {"unknowns": [{"criterion": "pay"}]}, True),
    ("missing-skills", "plausible", {"requirements_fit": "gaps"}, True),
    ("missing-skills", "plausible", {}, False),
    ("missing-skills", "excluded", {"unknowns": [{"criterion": "pay"}], "screening_criterion": "residence"}, False),
    ("missing-skills", "unavailable", {"requirements_fit": "gaps"}, False),
    ("country-restriction", "excluded", {"screening_criterion": "residence"}, True),
    # A saved setting other than location that hides it is followed, as work the brief avoids is.
    ("country-restriction", "excluded", {"screening_criterion": "skills"}, True),
    ("missing-skills", "excluded", {"screening_criterion": "excluded_posting_languages"}, True),
    ("missing-skills", "excluded", {"screening_criterion": "qualification"}, False)])
def test_a_flag_case_is_handled_right_when_visible_and_asking_or_hidden_by_a_setting_it_meets(reason, current, card, right):
    case = {"label": "flag", "reason": reason, "current": current}
    assert screening.flagged({**case, "result": {"outcome": current, **card}}) is right


def test_ranking_orders_as_the_inbox_does():
    rows = [{"current": "strong", "label": label, "title_closeness": closeness, **({"preference_score": score} if score else {})}
            for label, score, closeness in (("skip", 90, .2), ("consider", 88, 1.0), ("skip", 80, .3), ("consider", None, .9))]
    ranking = screening.ranking_summary(rows)
    assert (ranking["pairwise"], ranking["unscored"]) == (.75, 1)


def test_a_baseline_flag_case_is_scored_by_the_current_rule():
    # A report saved under an earlier rule stored its own verdict; both sides are judged from the saved card.
    row = {"label": "flag", "reason": "country-restriction", "original_queue": "inbox", "current": "excluded",
           "result": {"outcome": "excluded", "screening_criterion": "residence"}}
    stale = {**row, "flagged": False, "input_digest": "a"}
    assert screening.summary([stale]) == screening.summary([row])
    assert screening.summary([row])["primary_errors"] == 0


def test_hiding_an_opening_the_rules_keep_visible_is_a_false_drop():
    rows = [{"label": label, "original_queue": "inbox", "current": current} for label, current in (
        ("consider", "strong"), ("flag", "needs_review"), ("flag", "excluded"))]
    quality = screening.summary(rows)
    assert (quality["primary_errors"], quality["primary_denominator"]) == (1, 3)


DECISION_POSTING = {"key": "web:1", "url": "https://example.test/jobs/1", "title": "Engineer", "company": "Acme",
                    "description": "Build things.", "raw": {}}


def packed(text):
    return base64.b64encode(zstandard.ZstdCompressor().compress(text.encode())).decode()


def decision_answers(monkeypatch, tmp_path):
    """Production rows for a private decision set under tmp_path, and the form reads it makes."""
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    posting = DECISION_POSTING
    bare = {**posting, "description": ""}
    jobs = [{"id": "applied", "status": "Submitted", "posting": posting, "indexed": None},
            {"id": "declined", "status": "Decided not to apply", "posting": posting, "indexed": None},
            {"id": "gone", "status": "Submitted", "posting": bare, "indexed": None},
            {"id": "imported", "status": "Submitted", "posting": bare, "indexed": None},
            {"id": "undone", "status": "Decided not to apply", "posting": posting, "indexed": None},
            {"id": "unclear", "status": "Decided not to apply", "posting": posting, "indexed": None},
            {"id": "clear", "status": "Decided not to apply", "posting": posting, "indexed": None},
            {"id": "skills", "status": "Decided not to apply", "posting": posting, "indexed": None}]
    answers = {decision_set.JOBS: jobs, decision_set.SCOPES: [{"id": "unclear", "scope": "unknown"}, {"id": "clear", "scope": "eligible"}],
               decision_set.REASONS: [{"id": "declined", "decision": 1, "reason": "local-employer"},
                                      {"id": "unclear", "decision": 2, "reason": "country-restriction"},
                                      {"id": "clear", "decision": 3, "reason": "country-restriction"},
                                      {"id": "skills", "decision": 4, "reason": "missing-skills"}],
               decision_set.DICTIONARIES: [],
               decision_set.INDEXED: [{"id": "imported", "description": packed(posting["description"]), "indexed": packed(
                   json.dumps({k: v for k, v in posting.items() if k != "description"}))}],
               decision_set.PROFILE: [{"data": DEMO_PROFILE}]}
    monkeypatch.setattr(decision_set, "prod_rows", lambda query, _workspace: answers[query])
    monkeypatch.setattr(decision_set, "decided_jobs", lambda _workspace: answers[decision_set.JOBS])
    forms = iter([{"state": "unread", "cause": "read_failed", "url": posting["url"]}] + [
        {"state": "read", "url": posting["url"], "questions": []}] * 20)
    reads = []
    monkeypatch.setattr(decision_set, "read_form", lambda url: reads.append(url) or next(forms))
    return answers, jobs, reads


def test_decision_set_follows_decisions(tmp_path, monkeypatch):
    answers, jobs, reads = decision_answers(monkeypatch, tmp_path)
    posting, bare = DECISION_POSTING, {**DECISION_POSTING, "description": ""}
    workspace = UUID(int=1)

    # An import with no text is recovered from the job index. One found nowhere is counted.
    first = decision_set.refresh(tmp_path, workspace)
    assert first["missing_text"] == first["missing_applied"] == 1
    # A declined job stays visible with a flag when the rules only flag its reason or its location was unclear.
    assert {case["id"]: case["label"] for case in first["cases"] if case["id"] in ("unclear", "clear", "skills")} == {
        "unclear": "flag", "clear": "skip", "skills": "flag"}
    # A rebuild keeps the forms that loaded and the label of a decision that stands, though the scope behind it moved.
    answers[decision_set.SCOPES] = [{"id": "unclear", "scope": "eligible"}]
    saved = json.loads((tmp_path / "decisions.json").read_text())
    for case in saved["cases"]:
        del case["status"], case["decision"]  # as a set saved before decisions were kept
    (tmp_path / "decisions.json").write_text(json.dumps(saved))
    again = decision_set.refresh(tmp_path, workspace)
    assert len(reads) == len(first["cases"]) + 1
    assert [case["label"] for case in again["cases"]] == [case["label"] for case in first["cases"]]
    assert all(case["application"]["state"] == "read" for case in again["cases"])
    # A new skip with the same reason is labeled afresh.
    answers[decision_set.REASONS][1] = {"id": "unclear", "decision": 5, "reason": "country-restriction"}
    assert {case["id"]: case["label"] for case in decision_set.refresh(tmp_path, workspace)["cases"]}["unclear"] == "skip"
    # A skip because the job closed says nothing about fit, so the job leaves the set.
    answers[decision_set.REASONS][1] = {"id": "unclear", "decision": 5, "reason": "job-closed"}
    assert "unclear" not in {case["id"] for case in decision_set.refresh(tmp_path, workspace)["cases"]}
    # An applied job the owner drops for breaking their own settings stays out of later refreshes.
    assert "imported" not in {case["id"] for case in decision_set.refresh(tmp_path, workspace, ["imported"])["cases"]}
    assert "imported" not in {case["id"] for case in decision_set.refresh(tmp_path, workspace)["cases"]}
    # A later refresh drops a withdrawn decision, follows a changed one, and keeps the frozen text.
    answers[decision_set.JOBS] = [{**job, "posting": bare} for job in jobs[:2]]
    answers[decision_set.JOBS][0]["status"] = "Decided not to apply"
    data = decision_set.refresh(tmp_path, workspace)
    assert [(case["id"], case["label"], case["posting"]) for case in data["cases"]] == [
        ("applied", "skip", posting), ("declined", "skip", posting)]

    data["cases"][0]["posting"]["index_board_version"] = "frozen-index-version"
    (tmp_path / "decisions.json").write_text(json.dumps(data))
    posting = decision_set.decision_rows(tmp_path)[0]["input"]["posting"]
    assert "index_board_version" not in posting
    assert "board_facts" in posting and "raw" not in posting and posting["application"]["state"] == "read"


def test_a_decision_set_run_stays_private_and_pairs_only_its_own_sample_and_copy(tmp_path, monkeypatch, capsys):
    answers, _, _ = decision_answers(monkeypatch, tmp_path)
    workspace = UUID(int=1)
    decision_set.refresh(tmp_path, workspace)
    with pytest.raises(SystemExit):
        cli.main(["screening", "--dataset", str(tmp_path)])
    assert "Pass --max-usd for paid runs on a private set." in capsys.readouterr().err

    # A sample keeps each label's share, and pairs only with a baseline of the same sample on the same copy.
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(screening, "run", lambda case: {"result": {"outcome": "strong"}, "index_facts": PostingFacts()})
    run = ["screening", "--dataset", str(tmp_path), "--max-usd", "0", "--sample", "1"]
    assert cli.main([*run, "--out", str(tmp_path / "reports" / "full.json")]) == 0
    # The earlier evaluator saved the same inputs but did not report the application stage.
    baseline = tmp_path / "reports" / "full.json"
    earlier = json.loads(baseline.read_text())
    for item in earlier["items"]:
        item.pop("application_stage", None)
    baseline.write_text(json.dumps(earlier))
    assert cli.main([*run, "--baseline", str(tmp_path / "reports" / "full.json"),
                     "--out", str(tmp_path / "reports" / "part.json")]) == 0
    sample = json.loads((tmp_path / "reports" / "part.json").read_text())
    # One case of each label: consider, skip and flag.
    assert (sample["coverage"]["total"], sample["comparison"]["summary"]["comparable"]) == (3, 3)
    with pytest.raises(SystemExit):
        cli.main([*run[:-2], "--baseline", str(tmp_path / "reports" / "full.json"),
                  "--out", str(tmp_path / "reports" / "other.json")])
    assert "another sample" in capsys.readouterr().err
    # Older reports have final decisions but no pre-ranking measurements. Reject them before any live calls.
    assert sample["quality"]["index_good_checked"] == 1
    assert sample["quality"]["applied"] == {"total": 1, "employers": 1, "checked": 1,
                                            "before_ranking": 1, "kept": 1}
    assert sample["comparison"]["summary"]["baseline"]["applied"] == sample["quality"]["applied"]
    assert not sample["comparison"]["changed_cases"]
    legacy = tmp_path / "reports" / "legacy.json"
    next(row for row in sample["items"] if row["label"] == "consider").pop("index_location_excluded")
    legacy.write_text(json.dumps(sample))
    monkeypatch.setattr(screening, "run", lambda _: pytest.fail("Unmeasured baseline dispatched a screening"))
    with pytest.raises(SystemExit):
        cli.main([*run, "--baseline", str(legacy), "--out", str(tmp_path / "reports" / "other.json")])
    assert "pre-ranking" in capsys.readouterr().err
    # A baseline from another copy of the set, even one with only a new profile, is refused instead of pairing only
    # the cases that happen to agree.
    answers[decision_set.PROFILE] = [{"data": {**DEMO_PROFILE, "headline": "Changed"}}]
    decision_set.refresh(tmp_path, workspace)
    with pytest.raises(SystemExit):
        cli.main([*run, "--baseline", str(tmp_path / "reports" / "full.json"), "--out", str(tmp_path / "reports" / "other.json")])
    assert "another copy of this dataset" in capsys.readouterr().err


def test_equal_totals_cannot_mask_a_lost_opening_or_a_new_false_positive():
    def arm(hidden, index=False):
        return {key: {"label": label, "current": "excluded" if key in hidden else "strong",
                      "index_location_excluded": key == "index" and index, "input_digest": key}
                for key, label in (("kept", "consider"), ("lost", "consider"), ("index", "consider"),
                                   ("admitted", "skip"), ("removed", "skip"))}

    before, after = arm({"kept", "admitted"}), arm({"lost", "removed"}, index=True)
    comparison = scorecard.compare_replays(before, after)
    screening.compare(comparison, before, after)
    assert comparison["regressions"] == {"lost": "good job lost", "admitted": "declined job admitted",
                                         "index": "good job lost before ranking"}
    verdict = screening.gate_verdict("pass", saved={}, report={"comparison": comparison}, baseline=before,
                                     evidence=None, before={}, after={}, case_count=5, challenge_failure=False,
                                     review_workspace=None)
    assert verdict["verdict"] == "reject"


def test_repeated_flag_cases_must_agree_on_whether_to_flag():
    rows = [{"id": f"opening#{i}", "repeat": i, "label": "flag", "current": "plausible",
             "result": {"outcome": "plausible", "requirements_fit": fit}}
            for i, fit in enumerate(("met", "gaps", "met"), 1)]
    assert screening.summary(rows)["unstable_decisions"] == ["opening"]


@pytest.mark.parametrize("area, excluded", [(None, True), (["BR"], False)])
def test_pre_ranking_uses_details_only_for_unplaced_remote_work(area, excluded):
    text = "Applicants must reside in the United States."
    board = board_facts("greenhouse", {"location": {"name": "Remote"}}, {})
    read = board.model_copy(deep=True)
    read.work_options.claims[0].value.hiring_area = area
    read.application_requirements = Fact(claims=[Claim(value=ApplicationRequirement(kind="residency", country="US"),
                                                     source="description", ref="description", quote=text)])
    stages = {"board_facts": board, "description_facts": read}
    case = {"decisions": True, "input": {"posting": {"description": text}, "profile": DEMO_PROFILE},
            "compiled": SimpleNamespace(invoke=lambda *_args, **_kw: {"result": {"outcome": "plausible"}, "stages": stages})}
    assert screening.score(case, screening.run(case))["index_location_excluded"] is excluded


def test_repeated_screening_rejects_a_single_divergent_decision(tmp_path, monkeypatch):
    panel = write_panel(tmp_path / "fixture.json", {"id": "opening"})
    report = tmp_path / "report.json"
    outcomes = iter(["strong", "excluded", "strong"])
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(screening, "run", lambda _: {"result": {"outcome": next(outcomes)}})
    assert cli.main(["screening", "--dataset", str(panel), "--repeat", "3", "--workers", "1",
                     "--out", str(report)]) == 2
    saved = json.loads(report.read_text())
    assert saved["quality"]["unstable_decisions"] == ["opening"]
    assert saved["gate"]["verdict"] == "reject"

    saved["quality"] = {}
    report.write_text(json.dumps(saved))
    outcomes = iter(["strong", "excluded", "strong"])
    assert cli.main(["screening", "--replay", str(tmp_path), "--workers", "1", "--rewrite-report"]) == 2
    assert json.loads(report.read_text())["quality"]["unstable_decisions"] == ["opening"]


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
    posting = on_board(next(posting for posting in screening_postings() if posting["key"] == "agent"))
    message = AIMessage(content="", response_metadata={"model_name": "synthetic"},
                        usage_metadata={"input_tokens": 6, "output_tokens": 2, "total_tokens": 8})
    error = ModelRefusalError(raw_message=message) if refused else None
    model = GenericFakeChatModel(messages=iter([message])) | (
        lambda raw: {"raw": raw, "parsed": None, "parsing_error": error})
    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", lambda self, *args, **kwargs: model.invoke(*args, **kwargs))
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    read_description(monkeypatch)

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


@pytest.mark.parametrize("decisions", [False, True])
def test_replay_pairs_board_exclusions_without_provider_calls(monkeypatch, decisions):
    posting = next(posting for posting in screening_postings() if posting["key"] == "lowpay")
    posting = on_board({**posting, "description": DUTY}, "greenhouse", {"location": {"name": "Remote - US"}})
    row = {"version": "v1", "label": "consider", "stratum": "excluded", "decisions": decisions,
           "input": {"posting": posting, "profile": {**DEMO_PROFILE, "blocked_employers": [posting["company"]]}}}
    original_digest = content_hash.digest(row["input"])
    baseline = {"v1": {**row, "current": "excluded", "input_digest": original_digest}}
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(paid_usage, "invoke_openai", lambda *_args, step: pytest.fail("A board fact called a provider"))
    monkeypatch.setattr(graph, "invoke_openai", lambda *_args, step: pytest.fail("A board fact called a provider"))
    monkeypatch.setattr(description_facts, "invoke_openai", lambda *_args, step: pytest.fail("A board fact called a provider"))

    item, = replay([row], baseline=baseline)

    assert item["current"] == "excluded"
    assert (item["result"]["screening_criterion"], item["result"]["screening_stage"]) == (
        "blocked_employers", "board_facts")
    assert item.get("index_location_excluded") is (True if decisions else None)
    assert item["input_digest"] == content_hash.digest(row["input"]) == original_digest
    assert item["usage"] == {"model_calls": 0, "input_tokens": 0, "output_tokens": 0}
    assert item["cost_usd"] == 0


def test_fixture_cli_reports_partial_comparisons_as_inconclusive(monkeypatch, tmp_path, capsys):
    fixture = tmp_path / "panel.json"
    markdown = tmp_path / "summary.md"
    monkeypatch.setattr(cli, "WORKERS", 1)
    write_panel(fixture, {"id": "first"}, {"id": "second"})
    reply = {"outcome": "needs_review", "reason": "The role owns production data pipelines.", "primary_work": "target",
             "requirements_fit": "unknown", "central_duty": DUTY, "evidence": [], "uncertainties": []}
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(screening, "db", lambda: pytest.fail("Fixture replay opened the database"))
    monkeypatch.setenv("EXA_API_KEY", "test-exa")
    monkeypatch.setattr(graph.employer, "research", lambda *args, **kw: pytest.fail("Fixture replay searched the web"))
    read_description(monkeypatch)
    monkeypatch.setattr(graph, "structured_model", lambda *args, **kw: object())
    monkeypatch.setattr(graph, "invoke_openai", observed_reply(lambda *args, step: {"parsed": reply, "raw": None}))
    args = ["evals", "screening", "--dataset", str(fixture), "--markdown", str(markdown)]
    monkeypatch.setattr("sys.argv", args)
    assert cli.main() == 0
    baseline = tmp_path / "baseline.json"
    baseline.write_text(capsys.readouterr().out)
    assert json.loads(baseline.read_text())["coverage"]["completed"] == 2

    # Each case makes a fit call and a rank call.
    monkeypatch.setattr("sys.argv", [*args, "--baseline", str(baseline), "--max-calls", "2"])
    assert cli.main() == 2
    candidate = json.loads(capsys.readouterr().out)
    assert candidate["gate"]["verdict"] == "inconclusive"
    assert candidate["cost"]["live_calls"] == 2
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
    header = {"target": "skill_analysis", "thresholds": scorecard.IMPACT_THRESHOLDS}
    before = {"header": header, "cost": {"usd_per_item": 1}, "latency": {"item": {"p95_ms": 100}}}

    def summarize(rows):
        return {"primary_errors": 0, "secondary_errors": sum(row["failed_checks"]["incorrect_fit"] for row in rows)}

    after = {**before, "cost": {"usd_per_item": 0.65}, "quality": summarize(candidate.values()),
             "comparison": {"summary": {"comparable": 1, "unavailable": 0}, "changed_cases": ["challenge"]}}
    assert scorecard.impact_gate(before, after, baseline, candidate, None, summarize)["verdict"] == "reject"


ARM = {"primary_errors": 10, "secondary_errors": 10, "cost": 1.0, "p95": 100}


@pytest.mark.parametrize(("after", "options", "verdict"), [
    ({}, {"case_count": 0}, "inconclusive"),
    ({"primary_errors": None}, {}, "inconclusive"),
    ({}, {"new_challenge_failure": True}, "reject"),
    ({"primary_errors": 12}, {}, "reject"),
    ({"cost": float("nan")}, {}, "inconclusive"),
    ({"p95": -1}, {}, "inconclusive"),
    ({"retained_p95": 50}, {}, "inconclusive"),
    ({"p95": 111}, {}, "reject"),
    ({"primary_errors": 11, "cost": 0.8}, {}, "reject"),
    ({"primary_errors": 11, "cost": 0.6}, {}, "pass"),
    ({"primary_errors": 8, "cost": 1.2}, {}, "needs_owner"),
    ({"cost": 1.2}, {}, "reject"),
    ({"primary_errors": 9}, {}, "pass"),
    ({"cost": 0.9}, {}, "pass"),
    ({"p95": 90}, {}, "pass"),
    ({}, {}, "reject"),
], ids=["no-cases", "incomplete", "new-challenge-failure", "quality-allowance", "non-finite-cost", "negative-p95",
        "one-sided-retained-p95", "p95-ceiling", "worse-quality-small-saving", "worse-quality-large-saving",
        "costlier-gain", "costlier-no-gain", "quality-gain", "cost-gain", "p95-gain", "no-gain"])
def test_impact_verdict(after, options, verdict):
    assert scorecard.impact_verdict(ARM, {**ARM, **after}, scorecard.IMPACT_THRESHOLDS,
                                    **{"case_count": 100, **options}) == verdict


@pytest.mark.parametrize("thresholds", [[], {"unknown": 1}, {"cost_gain_fraction": 0},
                                        {"cost_gain_fraction": float("inf")}, {"cost_gain_fraction": True}])
def test_promotion_thresholds_refuse_unsupported_values(thresholds):
    with pytest.raises(ValueError, match="positive numbers"):
        scorecard.promotion_thresholds({"thresholds": thresholds})


@pytest.mark.parametrize("flag", [["--workspace", "00000000-0000-0000-0000-000000000001"], ["--current-brief"]])
def test_a_frozen_target_refuses_a_live_workspace(capsys, flag):
    with pytest.raises(SystemExit, match="2"):
        cli.main(["title_triage", "--replay", str(Path(__file__).parents[1] / "fixtures/recordings/title_triage"), *flag])
    assert "runs on frozen inputs" in capsys.readouterr().err


def test_the_fit_panel_leaves_only_exclusions_to_check():
    from rolewatch.evals.targets import screening_fit

    _, rows = screening.fixture_panel(Path(__file__).parents[1] / "fixtures/screening_eval.json")
    fit = [row for row in rows if screening_fit.fit_case(row["expected"])]
    assert fit and all(row["expected"]["outcome"] == "excluded" for row in rows if row not in fit)


def test_a_recording_directory_has_one_writer(tmp_path):
    with recordings.locked_directory(tmp_path / "tape"), pytest.raises(ValueError, match="already being written"):
        with recordings.locked_directory(tmp_path / "tape"):
            pass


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
    read = PostingFacts()
    monkeypatch.setattr(description_facts, "extract", lambda posting, _step: (read, {}))
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(graph, "structured_model", lambda *_args, **_kw: object())
    monkeypatch.setattr(graph, "invoke_openai", observed_reply(lambda *_, step: {"raw": None, "parsed": {
        "outcome": "needs_review", "reason": "The role matches the search brief.", "primary_work": "target",
        "requirements_fit": "unknown", "central_duty": duty, "uncertainties": [], "evidence": []}}))
    args = ["screening", "--dataset", str(dataset), "--max-calls", "2"]
    assert cli.main([*args, "--out", str(baseline)]) == 0
    assert json.loads(baseline.read_text())["quality"]["missed_conflicts"] == [case["id"]]
    read.work_options = Fact(claims=[Claim(value=WorkOption(mode="remote", hiring_area=["US"]), source="description",
                                           ref="description", quote=restriction if supported else duty)])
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


def test_budget_counts_spent_and_concurrent_holds():
    from concurrent.futures import ThreadPoolExecutor
    from decimal import Decimal
    from threading import Barrier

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
    (0.89, 105, 111, False, 0, "reject"),
    (0.80, 95, 100, True, 0, "reject"),
    (0.89, 105, 107, False, 0, "pass"),
    (0.89, None, 107, False, 0, "inconclusive"),
    (0.80, 95, 100, False, 2, "reject"),
])
def test_promotion_combines_traffic_evidence_with_fixture_quality(cost, p95, retained_p95, loss, drops, expected):
    cases = {key: {"current": "strong"} for key in ("a", "b")}
    candidate = {key: {"current": "excluded"} for key in cases} if drops else cases
    header = {"target": "screening", "route": "screening", "thresholds": scorecard.IMPACT_THRESHOLDS}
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
    ("screening", "screening_eval.json", "config.UNKNOWN", "graph.FIT_MODEL", "evals.jev.MODEL"),
    ("skill_analysis", "skill_analysis_eval.json", "application_stats.BATCH_SIZE",
     "application_stats.OPENAI_MODEL", "evals.jev.MODEL"),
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
    }
    write_panel(dataset, {"id": "opening"})
    read_description(monkeypatch)

    live = []

    def invoke(model, messages, *, config):
        live.append(model.name)
        usage = {"input_tokens": 600, "output_tokens": 200, "total_tokens": 800}
        config["callbacks"][0].usage_metadata[model.name.partition(":")[2]] = usage
        parsed = {"score": 50} if model.schema is graph.PreferenceRank else choices
        return {"raw": AIMessage(content="", usage_metadata=usage),
                "parsed": model.schema.model_validate(parsed), "parsing_error": None}

    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", invoke)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    model = "openai:gpt-6-luna"
    monkeypatch.setattr(graph, "FIT_MODEL", "openai:unpriced")  # so the override has to be applied
    base = ["screening", "--dataset", str(dataset)]
    assert cli.main([*base, f"--{capture_mode}", str(directory), "--max-usd", "1",
                     "--set", f"graph.FIT_MODEL={model}", "--out", str(baseline)]) == 0
    recorded = json.loads(baseline.read_text())
    # The fit step and the rank step after it.
    assert live == [model, graph.RANK_MODEL]
    assert recorded["cost"]["estimated_spend_usd"] > 0

    monkeypatch.delenv("OPENAI_API_KEY")
    assert cli.main([*base, "--replay", str(directory), "--out", str(candidate)]) == 0
    assert json.loads(candidate.read_text())["header"]["overrides"] == {"graph.FIT_MODEL": model}
    baseline.write_bytes(candidate.read_bytes())
    replay_args = [*base, "--replay", str(directory), "--baseline", str(baseline), "--out", str(candidate)]
    assert cli.main(replay_args) == 0
    replayed = json.loads(candidate.read_text())
    assert replayed["comparison"]["changed_cases"] == []
    assert replayed["gate"]["verdict"] == "neutral"
    assert replayed["header"]["overrides"] == {"graph.FIT_MODEL": model}
    assert recorded["cost"]["usd"] == replayed["cost"]["usd"]
    assert recorded["latency"]["item"] == replayed["latency"]["item"]
    assert replayed["cost"]["estimated_spend_usd"] == 0
    assert live == [model, graph.RANK_MODEL]

    # The panel's one case passes, so only an empty list of accepted misses matches the replay.
    misses = tmp_path / "known_misses.json"
    for accepted, code in (({}, 0), ({"recording": {"opening": "Accepted until the pay reader lands."}}, 2)):
        misses.write_text(json.dumps(accepted))
        assert cli.main([*replay_args, "--known-misses", str(misses)]) == code

    changed = json.loads(baseline.read_text())
    changed["items"][0]["result"]["reason"] = "Different supported reason."
    baseline.write_text(json.dumps(changed))
    assert cli.main(replay_args) == 2
    assert json.loads(candidate.read_text())["comparison"]["changed_cases"][0]["changed_fields"] == ["result"]

    changed["items"][0]["elapsed_ms"] = 1234
    changed["quality"] = {}
    changed["header"]["step_digests"] = {}
    baseline.write_text(json.dumps(changed))
    assert cli.main(["screening", "--replay", str(directory), "--rewrite-report"]) == 0
    rewritten = json.loads(baseline.read_text())
    assert rewritten["items"][0]["result"] == replayed["items"][0]["result"]
    assert rewritten["items"][0]["elapsed_ms"] == 1234
    assert rewritten["latency"]["wall_clock"] == changed["latency"]["wall_clock"]
    assert rewritten["quality"] == replayed["quality"]
    assert rewritten["header"] == changed["header"] | {"step_digests": replayed["header"]["step_digests"]}

    # A runner failure must restore the model and replay mode.
    def fail_run(*_args):
        assert model == graph.FIT_MODEL
        raise RuntimeError("Synthetic runner failure")

    original_providers = config.replay_providers.get()
    with monkeypatch.context() as patch:
        patch.setattr(cli, "run_cases", fail_run)
        with pytest.raises(RuntimeError, match="Synthetic runner failure"):
            cli.main(replay_args)
    assert graph.FIT_MODEL == "openai:unpriced"
    assert config.replay_providers.get() is original_providers

    next((directory / "screening_fit").rglob("*.json")).unlink()
    before = baseline.read_bytes()
    assert cli.main(["screening", "--replay", str(directory), "--rewrite-report"]) == 2
    assert baseline.read_bytes() == before


def test_rewrite_rejects_markdown_link_to_recorded_report(tmp_path, capsys):
    report = tmp_path / "report.json"
    original = b'{"header":{"target":"screening"},"items":[]}'
    report.write_bytes(original)
    markdown = tmp_path / "summary.md"
    markdown.symlink_to(report)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["screening", "--replay", str(tmp_path), "--rewrite-report", "--markdown", str(markdown)])

    assert "--rewrite-report needs a different --markdown destination." in capsys.readouterr().err
    assert report.read_bytes() == original
    assert markdown.is_symlink()


@pytest.mark.parametrize(("argv", "error"), [
    (["--affected", "--replay", "tape"], "not allowed with argument"),
    (["screening", "--rewrite-report"], "--rewrite-report requires --replay."),
    (["screening", "--known-misses", "misses.json"], "--known-misses checks a --replay."),
])
def test_conflicting_eval_modes_fail_before_loading_inputs(argv, error, monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        pytest.fail("Conflicting modes must be rejected before loading a target or reading inputs")

    monkeypatch.setattr(cli, "import_module", unexpected)
    monkeypatch.setattr(cli, "read_json", unexpected)
    with pytest.raises(SystemExit, match="2"):
        cli.main(argv)
    assert error in capsys.readouterr().err


def test_affected_lists_only_recordings_with_changed_steps(tmp_path, monkeypatch, capsys):
    fixtures = tmp_path / "fixtures"
    digest_file = fixtures / "ai_step_digests.json"
    recordings = (
        ("screening", "old", {}),
        ("screening_challenge", "current", {}),
        ("screening_custom", "old", {"graph.FIT_MODEL": "openai:gpt-6-luna"}),
    )
    for name, digest, overrides in recordings:
        directory = fixtures / "recordings" / name
        directory.mkdir(parents=True)
        (directory / "report.json").write_text(json.dumps({"header": {
            "target": "screening", "dataset": f"tests/fixtures/{name}.json", "repeat": 3,
            "step_digests": {"screening_fit": digest}, "overrides": overrides,
        }}))
    digest_file.write_text(json.dumps({"screening_fit": "current", "unrelated": "new"}))
    monkeypatch.setattr(cli.ai_steps, "DIGEST_FILE", digest_file)
    assert cli.main(["--affected"]) == 0
    out = capsys.readouterr().out
    assert "screening: screening_fit" in out
    assert "screening_challenge" not in out
    assert "screening_custom: saved overrides require a manual check." in out
    assert out.count("gh workflow run") == 1
    assert "gh workflow run model-regression.yml --ref main -f check=record -f target=screening" in out
    assert "-f dataset=tests/fixtures/screening.json -f repeat=3" in out


def test_recording_keeps_each_reply_when_cases_share_a_request(tmp_path, monkeypatch):
    panel = tmp_path / "panel.json"
    directory = tmp_path / "replies"
    baseline, candidate = directory / "report.json", tmp_path / "candidate.json"
    write_panel(panel, {"id": "first"}, {"id": "second"})
    skip_second = False

    def run(case):
        def reply():
            return {"dollars": {"first": 0.01, "second": 0.02}[case["id"]], "latency_ms": 20}

        if not (skip_second and case["id"] == "second"):
            paid_usage.observe_provider_call("openai", "screening_fit",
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

    skip_second = True
    before = baseline.read_bytes()
    assert cli.main([*replay, "--rewrite-report"]) == 2
    assert baseline.read_bytes() == before
    assert json.loads(candidate.read_text())["coverage"]["completed"] == 4
    skip_second = False

    tapes = list((directory / "screening_fit").rglob("*.json"))
    assert len(tapes) == 4
    assert all("private request marker" not in reply.read_text() for reply in tapes)
    tapes[0].unlink()
    assert cli.main(replay) == 2
    assert json.loads(candidate.read_text())["coverage"]["by_status"] == {"ok": 3, "needs_recording": 1}

    # A reply cache holds one reply per request, so it cannot serve repeated runs.
    with pytest.raises(SystemExit, match="2"):
        cli.main([*args, "--cache", str(directory), "--max-usd", "0", "--out", str(baseline)])


def test_a_recording_run_searches_a_repeated_headquarters_request_once(tmp_path, monkeypatch):
    panel = tmp_path / "panel.json"
    write_panel(panel, {"id": "first"}, {"id": "second"})
    searches = []

    def run(_case):
        def search():
            searches.append(True)
            return {"dollars": 0.01, "latency_ms": 20}

        paid_usage.observe_provider_call("exa", "eligibility_research", {"query": "company address"}, 0.1, search)
        paid_usage.observe_provider_call("exa", "source_discovery_search", {"query": "boards"}, 0.1, search)
        return {"result": {"outcome": "strong"}}

    monkeypatch.setattr(screening, "run", run)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("EXA_API_KEY", "eval-key")
    report = tmp_path / "report.json"
    assert cli.main(["screening", "--dataset", str(panel), "--record", str(tmp_path / "tape"), "--out", str(report)]) == 0
    # The headquarters search runs once for both cases. Source discovery pays for every search.
    assert searches == [True] * 3
    assert sorted(row["cost_usd"] for row in json.loads(report.read_text())["items"]) == [0.01, 0.02]
    assert len(list((tmp_path / "tape" / "eligibility_research").rglob("*.json"))) == 2


@pytest.mark.parametrize("has_manifest", [True, False], ids=["manifest", "legacy-cache"])
def test_cli_cannot_overwrite_a_shared_cache_as_a_recording(tmp_path, monkeypatch, capsys, has_manifest):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    panel = write_panel(tmp_path / "panel.json", {"id": "opening"})
    directory = tmp_path / "cache"
    manifest = directory / "recording.json"
    reply = directory / "screening_fit" / ("a" * 64 + ".json")
    recordings.write_json(reply, {"latency_ms": 1})
    if has_manifest:
        recordings.write_json(manifest, {"providers": ["exa", "openai"], "shared_replies": True})
    original = manifest.read_bytes() if has_manifest else None

    with pytest.raises(SystemExit, match="2"):
        cli.main(["screening", "--dataset", str(panel), "--record", str(directory), "--max-usd", "0"])

    assert "shared reply cache" in capsys.readouterr().err
    assert (manifest.read_bytes() if manifest.exists() else None) == original


@pytest.mark.parametrize("capture_mode", ["record", "cache"])
def test_history_replay_keeps_recorded_provider_gates_when_exa_reply_is_missing(tmp_path, monkeypatch, capture_mode):
    from uuid import uuid4

    workspace = uuid4()
    posting = on_board({"title": "Data Engineer", "company": "Example", "url": "https://example.test/jobs/1",
                        "description": DUTY})
    profile = {**DEMO_PROFILE, "criteria": {**DEMO_PROFILE["criteria"], "employer_locations": ["BR"]}}
    row = {"version": "history-item", "label": "consider", "stratum": "inbox", "description_body": None,
           "input": {"posting": posting, "profile": profile}}
    conn = SimpleNamespace(execute=lambda query: SimpleNamespace(fetchall=lambda: [{**row}]))
    monkeypatch.setattr(screening, "replay_workspace_id", lambda value: workspace)
    monkeypatch.setattr(screening, "db", lambda: nullcontext(conn))
    read_description(monkeypatch)
    monkeypatch.setattr(graph, "assess_fit", lambda *_: (graph.result("strong", "Relevant work."), None, 0))
    monkeypatch.setattr(graph, "assess_preference", lambda _envelope: (50, 0))

    dispatched = []

    def research(_posting, **_needs):
        if not config.exa_configured():
            return None, None

        def invoke():
            dispatched.append(True)
            return {"dollars": 0.01, "latency_ms": 20}

        paid_usage.observe_provider_call("exa", "eligibility_research", {"query": "company address"}, 0.1, invoke)
        return (), None

    class Attempt(graph.ScreeningAttempt):
        def __init__(self, **context):
            super().__init__(research=research, **context)

    monkeypatch.setattr(graph, "ScreeningAttempt", Attempt)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("EXA_API_KEY", "fixture-key")
    # History cases are workspace data, so they stay under data/evals/.
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    directory = tmp_path / "tape"
    report = directory / "report.json"
    args = ["screening", "--workspace", str(workspace), "--out", str(report), "--max-usd", "1"]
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
    report = {"header": {"traffic": private_sample, "mode": mode},
              "coverage": {"total": 10, "completed": 10},
              "comparison": {"summary": {
                  "case_count": 10, "unavailable": unavailable, "by_status": {status: unavailable},
              }}}
    assert scorecard.insufficient_coverage(report) is insufficient


TRAFFIC_WORKSPACE = "00000000-0000-0000-0000-000000000001"
TRAFFIC_ENVELOPE = {"posting": {"description": DUTY, "board_facts": {}}, "profile": DEMO_PROFILE,
                    "review_fingerprint": "saved"}


def traffic_sample(tmp_path, monkeypatch):
    """A frozen traffic sample of 20 cases under a private data/evals/ in tmp_path."""
    private = tmp_path / "data/evals"
    sample = private / "sample"
    sample.mkdir(parents=True)
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", private)
    cases = [{"id": str(n), "employer": "example", "result": None, "input": TRAFFIC_ENVELOPE,
              "traffic": True, "quality": n == 1, "replayable": True, "user_decision": {"action": "skip"}}
             for n in range(20)]
    cases[0].update(traffic=False, label="skip", stratum="inbox")
    cases[-1].update(input=None, replayable=False)
    (sample / "sample.json").write_text(json.dumps({
        "version": "screening-sample-v1", "workspace": TRAFFIC_WORKSPACE, "cases": cases,
    }))
    return private, sample


@pytest.mark.parametrize("unsafe", [
    ["--workspace", TRAFFIC_WORKSPACE, "--out", "{shared}/report.json"],
    ["--workspace", TRAFFIC_WORKSPACE],
    ["--workspace", TRAFFIC_WORKSPACE, "--out", "{dataset}"],
    ["--workspace", TRAFFIC_WORKSPACE, "--out", "{private}/candidate.json",
     "--markdown", "{private}/sample/../candidate.json"],
    ["--workspace", TRAFFIC_WORKSPACE, "--out", "{private}/candidate.json", "--markdown", "{shared}/report.md"],
    ["--workspace", TRAFFIC_WORKSPACE, "--out", "{private}/candidate.json", "--cache", "{shared}/cache"],
    ["--out", "{private}/candidate.json"],
    ["--workspace", "00000000-0000-0000-0000-000000000002", "--out", "{private}/candidate.json"],
], ids=["report-outside", "no-report", "report-over-dataset", "same-outputs", "markdown-outside", "cache-outside", "no-workspace",
        "other-workspace"])
def test_a_frozen_sample_run_refuses_unsafe_outputs_and_other_workspaces(tmp_path, monkeypatch, unsafe):
    private, sample = traffic_sample(tmp_path, monkeypatch)
    dataset, frozen = sample / "sample.json", (sample / "sample.json").read_bytes()
    shared = tmp_path / "shared"
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    paths = {"shared": shared, "dataset": dataset, "private": private}
    with pytest.raises(SystemExit, match="2"):
        cli.main(["screening", "--dataset", str(sample), "--max-usd", "0", *(arg.format(**paths) for arg in unsafe)])
    assert not (private / "candidate.json").exists() and not shared.exists() and dataset.read_bytes() == frozen


def test_a_frozen_sample_run_needs_a_spending_cap(tmp_path, monkeypatch):
    private, sample = traffic_sample(tmp_path, monkeypatch)
    with pytest.raises(SystemExit, match="2"):
        cli.main(["screening", "--dataset", str(sample), "--workspace", TRAFFIC_WORKSPACE,
                  "--out", str(private / "baseline.json")])
    assert not (private / "baseline.json").exists()


@pytest.mark.parametrize(("failure", "verdict"), [
    (None, "pass"),
    ("timeout", "inconclusive"),
    ("budget_exhausted", "inconclusive"),
])
def test_frozen_sample_runs_both_arms_but_provider_failures_block_promotion(tmp_path, monkeypatch, failure, verdict):
    private, sample = traffic_sample(tmp_path, monkeypatch)
    envelope, workspace = TRAFFIC_ENVELOPE, TRAFFIC_WORKSPACE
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
                    None, "", {}, step="screening_fit")
            if case["quality"]:
                result["profile_question"] = question
        return {"result": result}

    monkeypatch.setattr(screening, "run", run)
    args = ["screening", "--dataset", str(sample), "--max-usd", "0", "--workspace", workspace]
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


def test_source_discovery_eval_refuses_a_nonlocal_postgresql_server(monkeypatch):
    monkeypatch.setenv("ROLEWATCH_EVAL_DB_URL", "postgresql://remote.example/eval")
    admin = SimpleNamespace(info=SimpleNamespace(hostaddr="192.0.2.42"))
    monkeypatch.setattr(source_discovery.psycopg, "connect", lambda *args, **kwargs: nullcontext(admin))

    with pytest.raises(ValueError, match="dedicated local PostgreSQL"):
        with source_discovery.disposable_database():
            pytest.fail("The evaluator reached database creation")


def test_reports_are_compact_json_with_one_case_per_line(tmp_path):
    data = {"header": {"target": "t", "note": "é"}, "items": [{"id": "a", "n": [1, 2]}, {"id": "b"}], "empty": []}
    report, reply = tmp_path / "report.json", tmp_path / "reply.json"
    recordings.write_json(report, data, rows=True)
    recordings.write_json(reply, data)
    assert json.loads(report.read_text(encoding="utf-8")) == json.loads(reply.read_text(encoding="utf-8")) == data
    assert len(report.read_text(encoding="utf-8").splitlines()) == 8
    assert "\n" not in reply.read_text(encoding="utf-8") and ", " not in reply.read_text(encoding="utf-8")
