import json
from dataclasses import replace

import httpx
import pytest
from langchain_core.messages import AIMessage
from openai import RateLimitError

from rolewatch import graph, jev, paid_usage, worker
from rolewatch.collector import PartialBoardRead
from rolewatch.evals import scorecard
from rolewatch.evals.recordings import Recorder
from rolewatch.evals.targets import title_triage
from rolewatch.store import digest


BRIEF = {"titles": ["Data Engineer"], "skills": [], "avoid": []}


def test_jev_title_triage_escalates_only_the_band_and_isolates_cached_decisions(monkeypatch):
    titles = ["Above", "Below", "High boundary", "Low boundary"]
    luna_calls = []

    def luna(_schema, _prompt, data, **_kwargs):
        luna_calls.append(list(data["titles"].values()))
        return {"parsed": {"excluded": [0]}}, {"model_calls": 1, "input_tokens": 10, "output_tokens": 2}

    def jev_choices(batch, _brief, _key):
        assert list(batch) == titles
        return {title: ("ambiguous", {jev.TITLE_CONFLICT: probability})
                for title, probability in zip(batch, (0.81, 0.29, 0.80, 0.30), strict=True)}

    monkeypatch.setattr(graph, "invoke_screening", luna)
    monkeypatch.setattr(jev, "title_choices", jev_choices)
    legacy_context = digest([worker.SEARCH_MODEL, graph.TITLE_TRIAGE_PROMPT, BRIEF])
    source = {"title_triage": {"context": legacy_context, "titles": {title: title == "Above" for title in titles}}}
    assert worker.board_title_filter(source, BRIEF)(titles) == {"Above"}
    assert source["title_triage"]["context"] != legacy_context
    monkeypatch.setattr(graph, "TITLE_TRIAGE_ENGINE", "jev")
    assert worker.board_title_filter(source, BRIEF)(titles) == {"Above", "High boundary"}
    assert source["title_triage_usage"]["escalated_titles"] == 2
    assert worker.board_title_filter(source, BRIEF)(titles) == {"Above", "High boundary"}
    monkeypatch.setattr(graph, "TITLE_ESCALATION_BAND", (0.20, 0.90))
    assert worker.board_title_filter(source, BRIEF)(titles) == {"Above"}
    assert luna_calls == [["High boundary", "Low boundary"], titles]


def test_jev_fallback_applies_for_one_scan_even_if_a_later_batch_is_deferred(monkeypatch):
    calls = []

    def choose(batch, _brief, _key):
        calls.append(batch)
        if len(calls) == 1:
            raise TimeoutError
        return {title: ("ambiguous", {jev.TITLE_CONFLICT: 0.5 if title == "Wanted" else 0.1}) for title in batch}

    def luna(_schema, _prompt, data, **_kwargs):
        titles = list(data["titles"].values())
        if titles == ["Wanted"] and len(calls) == 2:
            raise paid_usage.PaidUsageLimit("Local allowance reached", None, reason="account_screening")
        assert titles == ["Engineer", "Sales"] or titles == ["Wanted"]
        return {"parsed": {"excluded": [1] if len(titles) == 2 else []}}, {}

    monkeypatch.setattr(worker, "TITLE_TRIAGE_BATCH", 2)
    monkeypatch.setattr(graph, "TITLE_TRIAGE_ENGINE", "jev")
    monkeypatch.setattr(jev, "title_choices", choose)
    monkeypatch.setattr(graph, "invoke_screening", luna)
    titles = ("Engineer", "Sales", "Wanted")
    source = {"title_triage": None}
    assert worker.board_title_filter(source, BRIEF)(titles) == {"Sales", "Wanted"}
    assert source["title_triage"] is None
    assert source["title_triage_usage"]["jev_fallback_titles"] == 2
    assert worker.board_title_filter({"title_triage": source["title_triage"]}, BRIEF)(titles) == set()
    assert calls == [("Engineer", "Sales"), ("Wanted",)] * 2


def test_title_triage_cli_rejects_an_invalid_escalation_band_before_running_cases(monkeypatch, capsys, tmp_path):
    from rolewatch.evals import __main__ as runner

    monkeypatch.setattr(runner, "run_cases", lambda *_args: pytest.fail("Evaluation should reject the band first"))
    with pytest.raises(SystemExit) as error:
        runner.main(["title_triage", "--cache", str(tmp_path), "--max-usd", "0", "--set", "graph.TITLE_TRIAGE_ENGINE=jev",
                     "--set", "graph.TITLE_ESCALATION_BAND=[0.8,0.3]"])
    assert error.value.code == 2
    assert "TITLE_ESCALATION_BAND must satisfy 0 <= low <= high <= 1" in capsys.readouterr().err


def test_title_triage_keeps_decisions_from_batches_around_a_failure(monkeypatch):
    monkeypatch.setattr(worker, "TITLE_TRIAGE_BATCH", 2, raising=False)
    source = {"title_triage": None}

    def triage(batch, brief):
        if batch == ("C", "D"):
            raise TimeoutError
        return graph.TitleTriageResult({batch[0]: True, batch[1]: False},
                                       {"model_calls": 1, "input_tokens": 10, "output_tokens": 2})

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
    monkeypatch.setattr(graph, "invoke_screening", lambda *_args, **_kw: ({"parsed": {"excluded": [7]}}, usage))
    source = {"title_triage": None}
    assert worker.board_title_filter(source, BRIEF)(["Data Engineer"]) == set()
    assert source["title_triage"] is None
    assert source["title_triage_usage"] == {**usage, "failed_batches": 1}


def test_title_triage_stops_after_a_provider_billing_refusal(monkeypatch):
    monkeypatch.setattr(worker, "TITLE_TRIAGE_BATCH", 2)
    calls = []

    def triage(batch, _brief):
        calls.append(batch)
        if batch == ("C", "D"):
            response = httpx.Response(429, request=httpx.Request("POST", "https://example.com"))
            raise RateLimitError("Out of credits", response=response, body={"code": "insufficient_quota"})
        return graph.TitleTriageResult({batch[0]: True, batch[1]: False},
                                       {"model_calls": 1, "input_tokens": 10, "output_tokens": 2})

    monkeypatch.setattr(worker, "triage_titles", triage)
    source = {"title_triage": None}
    assert worker.board_title_filter(source, BRIEF)("ABCDEF") == {"A"}
    assert calls == [("A", "B"), ("C", "D")]
    assert source["triage_billing_blocked"]
    assert source["title_triage_usage"] == {
        "model_calls": 2, "input_tokens": 10, "output_tokens": 2, "failed_batches": 1,
    }
    assert source["title_triage"]["titles"] == {"A": True, "B": False}


@pytest.mark.parametrize("engine", ["luna", "jev"])
def test_title_triage_defers_unresolved_titles_without_counting_a_refused_call(monkeypatch, engine):
    def luna(_schema, _prompt, data, **_kwargs):
        assert list(data["titles"].values()) == (["Uncertain"] if engine == "jev" else list(titles))
        raise paid_usage.PaidUsageLimit("Local allowance reached", None, reason="account_screening")

    titles = ("Exclude", "Keep", "Uncertain")
    monkeypatch.setattr(graph, "TITLE_TRIAGE_ENGINE", engine)
    monkeypatch.setattr(jev, "title_choices", lambda *_: {
        title: ("ambiguous", {jev.TITLE_CONFLICT: probability})
        for title, probability in zip(titles, (0.9, 0.1, 0.5), strict=True)
    })
    monkeypatch.setattr(graph, "invoke_screening", luna)
    source = {"title_triage": None}
    skipped = worker.board_title_filter(source, BRIEF)(titles)
    assert source["triage_deferred"] == "account_screening"
    assert source["title_triage_usage"]["model_calls"] == 0
    if engine == "jev":
        assert skipped == {"Exclude", "Uncertain"}
        assert source["title_triage"]["titles"] == {"Exclude": True, "Keep": False}
    else:
        assert skipped == set(titles)
        assert source["title_triage"] is None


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
    monkeypatch.setattr(worker, "triage_titles", lambda *_: graph.TitleTriageResult({"Data Engineer": True}, {}))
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
    saved = title_triage.read(title_triage.FIXTURE.parent / "recordings/title_triage/report.json")
    changed, comparable, _ = saved["items"]
    before = [{**row, "protected_drops": []} for row in (changed, comparable)]
    after = [{**changed, "expected": {"labels": {"0": "protected"}}, "protected_drops": [0]},
             {**comparable, "protected_drops": [0]}]
    report = scorecard.build_report(saved["header"], saved["panel"], after, Recorder(), title_triage,
                                    saved, scorecard.index_cases(before), None)

    assert report["comparison"]["summary"]["by_status"] == {"comparable": 1, "expectation_changed": 1}
    assert report["comparison"]["new_protected_drops"] == {comparable["id"]: [0]}


def test_scorecard_formats_whole_and_unknown_usage_counts():
    saved = title_triage.read(title_triage.FIXTURE.parent / "recordings/title_triage/report.json")
    saved["items"][0]["usage"]["input_tokens"] = None
    output_tokens = sum(row["usage"]["output_tokens"] for row in saved["items"])

    assert f"Calls 3 · input tokens — · output tokens {output_tokens:,}" in scorecard.markdown(saved, title_triage)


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
    panel = ["title_triage", "--dataset", str(title_triage.FIXTURE)]
    recording = tmp_path / "recording"
    report = tmp_path / "report.json"
    assert runner.main([*panel, "--record", str(recording), "--max-usd", "2", "--out", str(report)]) == 0

    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", lambda *_args, **_kwargs: pytest.fail("Live call in replay"))
    replay = tmp_path / "replay.json"
    assert runner.main([*panel, "--replay", str(recording), "--baseline", str(report), "--out", str(replay)]) == 0
    saved = json.loads(replay.read_text())
    assert saved["quality"]["labeled_titles"] == 60
    assert saved["coverage"]["comparable"] == 3
    assert saved["downstream"]["forwarded"] == 60
