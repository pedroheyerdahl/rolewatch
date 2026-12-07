import json

import pytest
from langchain_core.messages import AIMessage

from rolewatch import graph, paid_usage, worker
from rolewatch.store import digest


BRIEF = {"titles": ["Data Engineer"], "skills": [], "avoid": []}


def test_title_triage_keeps_decisions_from_batches_around_a_failure(monkeypatch):
    monkeypatch.setattr(worker, "TITLE_TRIAGE_BATCH", 2, raising=False)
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
        "model_calls": 2, "input_tokens": 20, "output_tokens": 4, "failed_batches": 1,
    }
    assert select("ABCDEF") == {"A", "E"}


def test_invalid_reply_passes_titles_through_and_reports_tokens(monkeypatch):
    usage = {"model_calls": 1, "input_tokens": 20, "output_tokens": 2}
    monkeypatch.setattr(graph, "invoke_screening", lambda *_args, **_kw: ({"parsed": {"excluded": [7]}}, usage))
    source = {"title_triage": None}
    assert worker.board_title_filter(source, BRIEF)(["Data Engineer"]) == set()
    assert source["title_triage"] is None
    assert source["title_triage_usage"] == {**usage, "failed_batches": 1}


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
    from rolewatch.evals.targets import title_triage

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


@pytest.mark.parametrize("value", [-1, None])
def test_title_triage_rejects_invalid_batch_cap(monkeypatch, value):
    monkeypatch.setattr(worker, "TITLE_TRIAGE_BATCH", value)
    with pytest.raises(ValueError, match="TITLE_TRIAGE_BATCH"):
        worker.board_title_filter({"title_triage": None}, BRIEF)


def test_title_triage_panel_records_and_replays_through_cli(monkeypatch, tmp_path):
    from rolewatch.evals import __main__ as runner
    from rolewatch.evals.targets import title_triage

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
