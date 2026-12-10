from types import SimpleNamespace
import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from langchain_core.messages import AIMessage
from openai import RateLimitError

from rolewatch import graph, paid_usage, worker
from rolewatch.collector import PartialBoardRead
from rolewatch.evals import scorecard
from rolewatch.evals.recordings import Recorder
from rolewatch.evals.targets import title_triage
from rolewatch.store import digest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

BRIEF = {"titles": ["Data Engineer"], "skills": [], "avoid": []}


def test_title_triage_keeps_decisions_from_batches_around_a_failure(monkeypatch):
    monkeypatch.setattr(worker, "TITLE_TRIAGE_BATCH", 2)
    source = {"title_triage": None}

    def triage(batch, brief):
        if batch == ("C", "D"):
            assert source["title_triage"]["titles"] == {"A": True, "B": False}
            raise TimeoutError
        return {batch[0]}, {"model_calls": 1, "input_tokens": 10, "output_tokens": 2}

    monkeypatch.setattr(worker, "triage_titles", triage)
    select = worker.board_title_filter(source, BRIEF)
    assert select("ABCDEF") == {"A", "E"}
    assert source["title_triage"]["titles"] == {"A": True, "B": False, "E": True, "F": False}
    assert source["title_triage_usage"] == {
        "model_calls": 3, "input_tokens": 20, "output_tokens": 4, "failed_batches": 1,
    }
    assert select("ABCDEF") == {"A", "E"}


def test_invalid_reply_passes_titles_through_and_reports_tokens(monkeypatch):
    usage = {"model_calls": 1, "input_tokens": 20, "output_tokens": 2}
    raw = SimpleNamespace(usage_metadata={"input_tokens": 20, "output_tokens": 2})
    monkeypatch.setattr(graph, "invoke_screening", lambda *_args, **_kw: {"parsed": {"excluded": [7]}, "raw": raw})
    source = {"title_triage": None}
    assert worker.board_title_filter(source, BRIEF)(["Data Engineer"]) == set()
    assert source["title_triage"] is None
    assert source["title_triage_usage"] == {**usage, "failed_batches": 1}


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
    assert graph.triage_titles(["Data Engineer"], BRIEF) == (
        None, {"model_calls": 1, "input_tokens": 20, "output_tokens": 2})


def test_a_refusal_the_model_returns_raises_like_any_failed_call(monkeypatch):
    refusal = graph.ModelRefusalError(raw_message=AIMessage(content=""))
    monkeypatch.setattr(graph, "structured_model", lambda *args, **kwargs: None)
    monkeypatch.setattr(graph, "invoke_openai", lambda *args, **kwargs: {
        "raw": refusal.raw_message, "parsed": None, "parsing_error": refusal})
    with pytest.raises(graph.ModelRefusalError):
        graph.invoke_screening(graph.TitleTriage, "prompt", {}, step="screening_fit", model=graph.FIT_MODEL)


def test_title_triage_stops_after_a_provider_billing_refusal(monkeypatch):
    monkeypatch.setattr(worker, "TITLE_TRIAGE_BATCH", 2)
    calls = []

    def triage(batch, _brief):
        calls.append(batch)
        if batch == ("C", "D"):
            response = httpx.Response(429, request=httpx.Request("POST", "https://example.com"))
            raise RateLimitError("Out of credits", response=response, body={"code": "insufficient_quota"})
        return {batch[0]}, {"model_calls": 1, "input_tokens": 10, "output_tokens": 2}

    monkeypatch.setattr(worker, "triage_titles", triage)
    source = {"title_triage": None}
    assert worker.board_title_filter(source, BRIEF)("ABCDEF") == {"A"}
    assert calls == [("A", "B"), ("C", "D")]
    assert source["triage_billing_blocked"]
    assert source["title_triage_usage"] == {
        "model_calls": 2, "input_tokens": 10, "output_tokens": 2, "failed_batches": 1,
    }
    assert source["title_triage"]["titles"] == {"A": True, "B": False}


def test_title_triage_does_not_count_a_local_allowance_refusal_as_a_provider_call(monkeypatch):
    def triage(_batch, _brief):
        raise paid_usage.PaidUsageLimit("Local allowance reached", None, reason="account_screening")

    monkeypatch.setattr(worker, "triage_titles", triage)
    source = {"title_triage": None}
    assert worker.board_title_filter(source, BRIEF)(["Data Engineer"]) == {"Data Engineer"}
    assert source["triage_deferred"] == "account_screening"
    assert source["title_triage_usage"]["model_calls"] == 0


def test_title_triage_target_dispatches_three_model_calls_for_120_titles(monkeypatch, tmp_path):
    from rolewatch.evals import __main__ as runner

    assert worker.TITLE_TRIAGE_BATCH == 0
    calls = []

    def invoke(_model, messages, **_config):
        calls.append(json.loads(messages[-1][1])["titles"])
        return {"raw": AIMessage(content="", usage_metadata={"input_tokens": 2, "output_tokens": 1, "total_tokens": 3}),
                "parsed": graph.TitleTriage(excluded=[]), "parsing_error": None}

    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", invoke)
    titles = [{"id": index, "title": f"Title {index:03d}"} for index in range(120)]
    case = {"id": "board", "group": "board", "split": "private",
            "input": {"brief": BRIEF, "unseen_titles": titles}, "expected": {"labels": {}}}
    dataset = tmp_path / "cases.json"
    dataset.write_text(json.dumps({"cases": [case]}))
    report = tmp_path / "report.json"
    assert runner.main(["title_triage", "--dataset", str(dataset), "--set", "worker.TITLE_TRIAGE_BATCH=50",
                        "--record", str(tmp_path / "recording"), "--out", str(report)]) == 0
    score = json.loads(report.read_text())["items"][0]
    assert [len(call) for call in calls] == [50, 50, 20]
    assert [call["step"] for call in score["calls"]] == ["title_triage"] * 3
    assert score["forwarded"] == 120
    assert score["failed_batches"] == 0
    assert worker.TITLE_TRIAGE_BATCH == 0


def test_drop_audit_includes_shared_drops_with_no_saved_job_row(monkeypatch):
    listing = {"opening_id": "unseen-opening", "title": "Data Engineer", "unseen_title_id": 0,
               "detail_locator": {"url": "https://example.com/jobs/unseen"}, "has_job_row": False}
    case = {"id": "board", "input": {"source": {"id": "board", "kind": "ashby"},
                                    "brief": BRIEF, "unseen_titles": [{"id": 0, "title": "Data Engineer"}],
                                    "listings": [listing]},
            "expected": {"labels": {"0": "protected"}}}
    monkeypatch.setattr(worker, "triage_titles", lambda *_: ({"Data Engineer"}, {}))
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
    monkeypatch.setattr(worker, "TITLE_TRIAGE_BATCH", value)
    with pytest.raises(ValueError, match="TITLE_TRIAGE_BATCH"):
        worker.board_title_filter({"title_triage": None}, BRIEF)


def test_title_triage_panel_records_and_replays_through_cli(monkeypatch, tmp_path):
    from rolewatch.evals import __main__ as runner

    def invoke(_model, _messages, **_config):
        return {"raw": AIMessage(content=""), "parsed": graph.TitleTriage(excluded=[]), "parsing_error": None}

    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", invoke)
    panel = ["title_triage"]
    recording = tmp_path / "recording"
    report = tmp_path / "report.json"
    assert runner.main([*panel, "--record", str(recording), "--max-usd", "2", "--out", str(report)]) == 0

    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", lambda *_args, **_kwargs: pytest.fail("Live call in replay"))
    replay = tmp_path / "replay.json"
    assert runner.main([*panel, "--replay", str(recording), "--baseline", str(report), "--out", str(replay)]) == 0
    saved = json.loads(replay.read_text())
    assert saved["header"]["dataset"] == "tests/fixtures/title_triage_eval.json"
    cases = title_triage.read(FIXTURES / "title_triage_eval.json")["cases"]
    titles = sum(len(case["input"]["unseen_titles"]) for case in cases)
    assert saved["quality"]["labeled_titles"] == titles
    assert saved["coverage"]["comparable"] == len(cases)
    assert saved["downstream"]["forwarded"] == titles
