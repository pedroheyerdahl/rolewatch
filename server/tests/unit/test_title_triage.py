from types import SimpleNamespace
import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from langchain_core.messages import AIMessage
from openai import RateLimitError

from rolewatch import graph, paid_usage, title_triage as title_step
from rolewatch.collector import PartialBoardRead
from rolewatch.content_hash import digest
from rolewatch.evals import scorecard
from rolewatch.evals.recordings import Recorder
from rolewatch.evals.targets import title_triage

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

BRIEF = {"titles": ["Data Engineer"], "skills": [], "avoid": []}


def test_title_triage_keeps_decisions_from_batches_around_a_failure(monkeypatch):
    monkeypatch.setattr(title_step, "TITLE_TRIAGE_BATCH", 2)

    def triage(batch, brief):
        if batch == ("C", "D"):
            raise TimeoutError
        return {batch[0]}, {"model_calls": 1, "input_tokens": 10, "output_tokens": 2}

    monkeypatch.setattr(title_step, "read_batch", triage)
    triage = title_step.select_titles("ABCDEF", BRIEF)
    assert triage.skipped == {"A", "E"}
    assert triage.cache["titles"] == {"A": True, "B": False, "E": True, "F": False}
    assert triage.usage == {
        "model_calls": 3, "input_tokens": 20, "output_tokens": 4, "failed_batches": 1,
    }


def test_invalid_reply_passes_titles_through_and_reports_tokens(monkeypatch):
    usage = {"model_calls": 1, "input_tokens": 20, "output_tokens": 2}
    raw = SimpleNamespace(usage_metadata={"input_tokens": 20, "output_tokens": 2})
    monkeypatch.setattr(graph, "invoke_screening", lambda *_args, **_kw: {"parsed": {"excluded": [7]}, "raw": raw})
    result = title_step.select_titles(["Data Engineer"], BRIEF)
    assert result.skipped == set()
    assert result.cache is None
    assert result.usage == {**usage, "failed_batches": 1}


@pytest.mark.parametrize("failure", ["refusal", "length"])
def test_a_refused_or_cut_reply_passes_titles_through_and_reports_tokens(monkeypatch, failure):
    tokens = {"input_tokens": 20, "output_tokens": 2, "total_tokens": 22}

    def invoke(*_args, **_kwargs):
        if failure == "refusal":
            raise graph.ModelRefusalError(raw_message=AIMessage(content="", usage_metadata=tokens))
        completion = SimpleNamespace(usage=SimpleNamespace(prompt_tokens=20, completion_tokens=2, total_tokens=22,
                                                           prompt_tokens_details=None))
        raise graph.LengthFinishReasonError(completion=completion)

    monkeypatch.setattr(graph, "invoke_screening", invoke)
    assert title_step.read_batch(["Data Engineer"], BRIEF) == (
        None, {"model_calls": 1, "input_tokens": 20, "output_tokens": 2})


def test_title_triage_stops_after_a_provider_billing_refusal(monkeypatch):
    monkeypatch.setattr(title_step, "TITLE_TRIAGE_BATCH", 2)
    calls = []

    def triage(batch, _brief):
        calls.append(batch)
        if batch == ("C", "D"):
            response = httpx.Response(429, request=httpx.Request("POST", "https://example.com"))
            raise RateLimitError("Out of credits", response=response, body={"code": "insufficient_quota"})
        return {batch[0]}, {"model_calls": 1, "input_tokens": 10, "output_tokens": 2}

    monkeypatch.setattr(title_step, "read_batch", triage)
    result = title_step.select_titles("ABCDEF", BRIEF)
    assert result.skipped == {"A"}
    assert calls == [("A", "B"), ("C", "D")]
    assert result.issue == "openai_billing"
    assert result.usage == {
        "model_calls": 2, "input_tokens": 10, "output_tokens": 2, "failed_batches": 1,
    }
    assert result.cache["titles"] == {"A": True, "B": False}


def test_inference_ceiling_defers_only_unread_titles_and_counts_no_call(monkeypatch):
    monkeypatch.setattr(title_step, "TITLE_TRIAGE_BATCH", 1)

    def triage(batch, _brief):
        if batch == ("A",):
            raise TimeoutError
        assert batch == ("B",)
        raise paid_usage.PaidUsageLimit("Daily inference ceiling reached", None, reason=paid_usage.INFERENCE_CEILING)

    monkeypatch.setattr(title_step, "read_batch", triage)
    result = title_step.select_titles("ABC", BRIEF)
    assert result.skipped == {"B", "C"}
    assert result.issue == paid_usage.INFERENCE_CEILING
    assert result.usage["model_calls"] == 1


def test_title_triage_replays_saved_batches_with_a_legacy_override(monkeypatch, tmp_path):
    from rolewatch.evals import __main__ as runner

    assert title_step.TITLE_TRIAGE_BATCH == 0
    calls = []

    def invoke(_model, messages, **_config):
        calls.append(json.loads(messages[-1][1])["titles"])
        return {"raw": AIMessage(content="", usage_metadata={"input_tokens": 2, "output_tokens": 1, "total_tokens": 3}),
                "parsed": title_step.TitleTriage(excluded=[]), "parsing_error": None}

    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", invoke)
    titles = [{"id": index, "title": f"Title {index:03d}"} for index in range(120)]
    case = {"id": "board", "group": "board", "split": "challenge",
            "input": {"brief": BRIEF, "unseen_titles": titles}, "expected": {"labels": {}}}
    dataset = tmp_path / "cases.json"
    dataset.write_text(json.dumps({"cases": [case]}))
    report = tmp_path / "report.json"
    recording = tmp_path / "recording"
    assert runner.main(["title_triage", "--dataset", str(dataset), "--set", "title_triage.TITLE_TRIAGE_BATCH=50",
                        "--record", str(recording), "--out", str(report)]) == 0
    recorded = json.loads(report.read_text())
    score = recorded["items"][0]
    assert [len(call) for call in calls] == [50, 50, 20]
    assert [call["step"] for call in score["calls"]] == ["title_triage"] * 3
    assert score["forwarded"] == 120
    assert score["failed_batches"] == 0
    assert title_step.TITLE_TRIAGE_BATCH == 0

    manifest = recording / "recording.json"
    metadata = json.loads(manifest.read_text())
    metadata["overrides"] = {"worker.TITLE_TRIAGE_BATCH": 50}
    manifest.write_text(json.dumps(metadata))
    monkeypatch.delenv("OPENAI_API_KEY")
    replay = tmp_path / "replay.json"
    assert runner.main(["title_triage", "--dataset", str(dataset), "--replay", str(recording),
                        "--baseline", str(report), "--out", str(replay)]) == 0
    result = json.loads(replay.read_text())
    assert result["coverage"]["completed"] == 1
    assert result["header"]["overrides"] == {"title_triage.TITLE_TRIAGE_BATCH": 50}
    assert result["header"]["step_digests"] == recorded["header"]["step_digests"]
    assert result["comparison"]["items"][0]["changed_fields"] == []
    assert [len(call) for call in calls] == [50, 50, 20]


def test_drop_audit_includes_shared_drops_with_no_saved_job_row(monkeypatch):
    listing = {"opening_id": "unseen-opening", "title": "Data Engineer", "unseen_title_id": 0,
               "detail_locator": {"url": "https://example.com/jobs/unseen"}, "has_job_row": False}
    case = {"id": "board", "input": {"source": {"id": "board", "kind": "ashby"},
                                    "brief": BRIEF, "unseen_titles": [{"id": 0, "title": "Data Engineer"}],
                                    "listings": [listing]},
            "expected": {"labels": {"0": "protected"}}}
    monkeypatch.setattr(title_step, "read_batch", lambda *_: ({"Data Engineer"}, {}))
    drop = {"id": "board", "input_digest": digest(case["input"]), **title_triage.score(case, title_triage.run(case))}
    assert drop["protected_drops"] == [0]

    audit = title_triage.audit_cases([case], {"items": [drop]}, {"items": [drop]}, seed=7, limit=10)
    [opening] = audit
    assert opening["dropped_by"] == ["baseline", "candidate"]
    assert opening["detail_locator"] == listing["detail_locator"]
    assert not opening["has_job_row"]
    assert title_triage.audit_summary([{**opening, "review": "opportunity"}])["opportunities_lost"] == {
        "baseline": 1, "candidate": 1,
    }
    unavailable = title_triage.audit_summary([{**opening, "review": "unavailable"}])
    assert unavailable["unavailable"] == 1
    assert unavailable["opportunities_lost"] == {"baseline": 0, "candidate": 0}


def test_drop_audit_keeps_successful_descriptions_from_partial_board_read(monkeypatch):
    calls = []
    source = {"name": "Fixture", "kind": "workday", "url": "https://fixture.wd1.myworkdayjobs.com/wday/cxs/fixture/Jobs/jobs"}
    posting_url = "https://fixture.wd1.myworkdayjobs.com/Jobs/job/Remote/Engineer_R123"

    def partially_collect(board):
        calls.append(board)
        raise PartialBoardRead([{"url": posting_url, "description": "Own data pipelines."}], TimeoutError())

    monkeypatch.setattr(title_triage, "collect", partially_collect)
    sample = [{"audit_id": audit_id, "title": audit_id, "brief": BRIEF, "source": source, "detail_locator": {"url": url}}
              for audit_id, url in [("missing", posting_url + "4"), ("read", posting_url)]]
    rows = list(title_triage.fetch_descriptions(sample))

    assert calls == [source]
    assert [(row["description"], row["review"]) for row in rows] == [
        (None, "unavailable"), ("Own data pipelines.", None),
    ]


def test_drop_audit_does_not_send_native_targets_to_adapters_without_native_listings(monkeypatch):
    adapter = title_triage.ADAPTERS["teamtailor"]
    monkeypatch.setitem(title_triage.ADAPTERS, "teamtailor", replace(
        adapter, fetch_detail=lambda *_: pytest.fail("Unsupported native locator dispatched")))
    row = {"audit_id": "unsupported", "title": "Data Engineer", "brief": BRIEF,
           "source": {"kind": "teamtailor", "url": "https://fixture.teamtailor.com/jobs"},
           "detail_locator": {"adapter_target": "/jobs/engineer"}}

    [result] = title_triage.fetch_descriptions([row])
    assert result["review"] == "unavailable"


def test_scorecard_counts_new_protected_drops_only_on_comparable_boards():
    saved = title_triage.read(FIXTURES / "recordings/title_triage/report.json")
    changed, comparable = saved["items"][:2]
    before = [{**row, "protected_drops": []} for row in (changed, comparable)]
    after = [{**changed, "expected": {"labels": {"0": "protected"}}, "protected_drops": [0]},
             {**comparable, "protected_drops": [0]}]
    report = scorecard.build_report(saved["header"], saved["panel"], after, Recorder(), title_triage,
                                    saved, scorecard.index_cases(before), None)

    assert report["comparison"]["summary"]["by_status"] == {"comparable": 1, "expectation_changed": 1}
    assert report["comparison"]["new_protected_drops"] == {comparable["id"]: [0]}


def test_scorecard_formats_whole_and_unknown_usage_counts():
    saved = title_triage.read(FIXTURES / "recordings/title_triage/report.json")
    saved["items"][0]["usage"]["input_tokens"] = None
    output_tokens = sum(row["usage"]["output_tokens"] for row in saved["items"])

    assert f"Calls {len(saved['items'])} · input tokens — · output tokens {output_tokens:,}" in scorecard.markdown(saved, title_triage)


@pytest.mark.parametrize("value", [-1, None])
def test_title_triage_rejects_invalid_batch_cap(monkeypatch, value):
    monkeypatch.setattr(title_step, "TITLE_TRIAGE_BATCH", value)
    with pytest.raises(ValueError, match="TITLE_TRIAGE_BATCH"):
        title_step.select_titles([], BRIEF)


def test_a_private_title_triage_panel_keeps_its_report_under_data_evals(monkeypatch, tmp_path, capsys):
    from rolewatch.evals import __main__ as runner, recordings

    panel = tmp_path / "cases.json"
    saved = title_triage.read(FIXTURES / "title_triage_eval.json")
    panel.write_text(json.dumps({"cases": [{**case, "split": "private"} for case in saved["cases"]]}))
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path / "data" / "evals")
    with pytest.raises(SystemExit, match="2"):
        runner.main(["title_triage", "--dataset", str(panel), "--replay", str(FIXTURES / "recordings/title_triage"),
                     "--out", str(tmp_path / "report.json")])
    assert "under the repository's data/evals/" in capsys.readouterr().err


def test_title_triage_panel_scores_the_default_panel(monkeypatch, tmp_path):
    from rolewatch.evals import __main__ as runner

    def invoke(_model, _messages, **_config):
        return {"raw": AIMessage(content=""), "parsed": title_step.TitleTriage(excluded=[]), "parsing_error": None}

    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", invoke)
    report = tmp_path / "report.json"
    assert runner.main(["title_triage", "--record", str(tmp_path / "recording"), "--out", str(report)]) == 0
    saved = json.loads(report.read_text())
    assert saved["header"]["dataset"] == "tests/fixtures/title_triage_eval.json"
    cases = title_triage.read(FIXTURES / "title_triage_eval.json")["cases"]
    titles = sum(len(case["input"]["unseen_titles"]) for case in cases)
    assert saved["quality"]["case_count"] == titles
    assert saved["coverage"]["completed"] == len(cases)
    assert saved["downstream"]["forwarded"] == titles
