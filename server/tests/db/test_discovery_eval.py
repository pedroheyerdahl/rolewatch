import json
import os
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import psycopg
import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from psycopg import sql
from psycopg.conninfo import make_conninfo

from rolewatch import description_facts, discovery, discovery_leads, exa_client, graph, paid_usage, screening_runs, source_http, store, worker
from rolewatch.evals.__main__ import main
from rolewatch.evals.targets import discovery_run
from tests.search_fixtures import POSTING


def test_discovery_run_evaluates_a_brief_in_its_own_database(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_EVAL_DB_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("EXA_API_KEY", "test-key")
    monkeypatch.setattr(discovery_run, "CAPTURE_ROOT", tmp_path / "planner")
    monkeypatch.setattr(discovery, "hacker_news", lambda _: ([], 0, []))
    monkeypatch.setattr(source_http, "fetch_json", lambda *_args, **_kwargs: {"jobs": []})
    monkeypatch.setattr(discovery_leads, "collect", lambda *_args, **_kwargs: [POSTING])
    exa_calls = []

    def exa_reply(request, **_kwargs):
        exa_calls.append(json.loads(request.data)["query"])
        return json.dumps({"results": [{"url": POSTING["url"], "title": POSTING["title"]}],
                           "costDollars": {"total": 0.007}}).encode()

    def model_reply(model, messages, *, config):
        data = json.loads(messages[-1][1])
        usage = {"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100}
        raw = AIMessage(content="", response_metadata={"model_name": model.name.split(":")[1]}, usage_metadata=usage)
        config["callbacks"][0].on_llm_end(LLMResult(generations=[[ChatGeneration(message=raw)]]))
        if model.schema is discovery.DiscoveryStep:
            queries = [] if data["previous_searches"] else [{"query": "Applied AI jobs in Brazil", "scope": "web"}]
            return discovery.DiscoveryStep(queries=queries, inspect=[])
        if model.schema is description_facts.DetailReading:
            result = model.schema.model_validate({
                "work_options": [], "application_requirements": [], "pay": [], "employer_hq_country": None,
                "employment": {"employment_types": [], "local_payroll_only": None}, "required_languages": [],
                "role_level": None, "duties_and_skills": {"statements": []}, "primary_work": []})
            return result
        assert model.schema is graph.FitAssessment
        result = model.schema.model_validate({
            "outcome": "plausible", "reason": "Check the work against your experience.", "evidence": [],
            "uncertainties": [], "primary_work": "unclear", "requirements_fit": "unknown", "central_duty": None,
        })
        return {"raw": raw, "parsed": result, "parsing_error": None}

    responses_client = MagicMock()
    responses_client.__enter__.return_value = responses_client
    responses_client.with_options.return_value = responses_client
    responses_client.responses.input_tokens.count.return_value = SimpleNamespace(input_tokens=1000)
    responses_client.responses.create.return_value.model_dump.return_value = {
        "status": "completed", "model": "gpt-6-luna",
        "usage": {"input_tokens": 1000, "output_tokens": 100,
                  "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}},
        "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"work_options": []}'}]}],
    }
    monkeypatch.setattr(paid_usage, "OpenAI", lambda **_: responses_client)
    monkeypatch.setattr(exa_client, "read_response", exa_reply)
    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", model_reply)
    dataset, report, markdown = [tmp_path / name for name in ("brief.json", "report.json", "report.md")]
    dataset.write_text(json.dumps({"cases": [{"id": "brief", "group": "brief", "split": "development", "input": {
        "criteria": {"residence": "BR", "titles": ["AI Engineer"], "skills": ["Own production agent workflows."],
                     "exclude_local_payroll": True},
    }}]}))
    args = ["discovery_run", "--dataset", str(dataset), "--cache", str(tmp_path / "cache"),
            "--max-usd", "1", "--set", "discovery.DISCOVERY_MAX_SEARCHES=1", "--set", "discovery.DISCOVERY_MAX_INSPECTIONS=3",
            "--set", "discovery._FEEDBACK_QUERY_LIMIT=0", "--out", str(report), "--markdown", str(markdown)]

    assert main(args) == 0
    first = json.loads(report.read_text())
    # The posting names no work mode, so its location read asks no model.
    assert first["cost"]["live_calls"] == 6
    assert set(first["cost"]["by_step"]) == {"discovery_planner", "discovery_search", "description_facts",
                                             "eligibility_research", "screening_fit"}
    # No source states where the opening hires, so it is visible but not counted as eligible.
    assert first["quality"]["yield"] == {"searches_used": 1, "inspections_used": 0, "verified_openings": 1,
                                        "visible_openings": 1, "eligible_openings": 0, "visible_eligible_openings": 0}
    assert "| brief | 1 | 0 | 1 | 1 | 0 | 0 |" in markdown.read_text()
    captures = [json.loads(path.read_text()) for path in sorted(discovery_run.CAPTURE_ROOT.rglob("*.json"))]
    assert len(captures) == 2
    assert all(case["run_complete"] is True for case in captures)
    assert captures[0]["input"]["payload"]["searches_left"] == 1
    assert captures[0]["input"]["payload"]["inspections_left"] == 3
    assert captures[0]["input"]["payload"]["brief"]["exclude_local_payroll"] is True
    assert captures[0]["input"]["criteria"]["exclude_local_payroll"] is True

    assert main(args) == 0
    second = json.loads(report.read_text())
    assert second["cost"]["live_calls"] == 0
    # The cached second run makes no new search: one discovery search and one hiring-area search in all.
    assert exa_calls == ["Applied AI jobs in Brazil", "Fixture careers AI Engineer remote hiring locations countries"]
    assert second["items"][0]["openings"] == first["items"][0]["openings"]


def test_discovery_eval_cannot_grant_an_existing_workspace_role(workspace_database, monkeypatch):
    admin_url = os.environ["ROLEWATCH_TEST_DB_URL"]
    username = f"rolewatch_eval_test_{uuid4().hex}"
    login = sql.Identifier(username)
    password = uuid4().hex
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN CREATEDB PASSWORD {}").format(login, sql.Literal(password)))
        try:
            monkeypatch.setenv("ROLEWATCH_EVAL_DB_URL", make_conninfo(admin_url, user=username, password=password))
            monkeypatch.setattr(store, "migrate", lambda **_: pytest.fail("Evaluator attempted to provision the database"))

            with pytest.raises(ValueError, match="existing workspace role"):
                with discovery_run.disposable_database():
                    pytest.fail("Evaluator opened a database")
        finally:
            admin.execute(sql.SQL("DROP ROLE {}").format(login))


def test_screen_openings_waits_for_a_scheduled_retry(workspace_database, monkeypatch, profile):
    attempts, waits = [], []

    def assess(task, _graph, *, attempt):
        attempts.append(task["attempt"])
        if task["attempt"] == 1:
            raise TimeoutError("transient fixture failure")
        with store.db() as conn:
            screening_runs.record_assessment_result(conn, task, {"outcome": "strong"})

    def advance_retry(seconds):
        waits.append(seconds)
        with store.db() as conn:
            conn.execute("UPDATE assessments SET retry_at=now() WHERE run_id=%s", (run_id,))

    monkeypatch.setattr(worker, "process_assessment", assess)
    monkeypatch.setattr(discovery_run, "sleep", advance_retry)
    with store.db() as conn:
        run_id = store.enqueue_run(conn, "search")
        assert store.version_posting(conn, POSTING, profile, run_id)
        store.record_presence(conn, "fixture", [store.posting_id(POSTING)])
        screening_runs.save_run_step(conn, run_id, "agent:done", "Discovery agent")

    discovery_run.screen_openings(run_id, Event())

    assert attempts == [1, 2]
    assert len(waits) == 1 and 0 < waits[0] <= 15
    with store.db() as conn:
        assert conn.execute("SELECT state FROM runs WHERE id=%s", (run_id,)).fetchone()["state"] == "complete"


def test_partial_discovery_keeps_a_raw_capture_without_verification_labels(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_EVAL_DB_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    monkeypatch.setattr(discovery_run, "CAPTURE_ROOT", tmp_path)

    def collect(run_id):
        paid_usage.provider_observer.get()("openai", "discovery_planner", {"payload": '{"leads":[]}'}, 0, lambda: None)
        with store.db() as conn:
            screening_runs.save_run_step(conn, run_id, "agent:done", "Discovery agent", state="error")

    monkeypatch.setattr(discovery, "discovery_run", collect)
    token = paid_usage.provider_observer.set(lambda _provider, _step, _request, _maximum, call: call())
    try:
        result = discovery_run.run({"group": "brief", "input": {"criteria": {"residence": "BR"}}})
    finally:
        paid_usage.provider_observer.reset(token)

    assert result["run_state"] == "partial"
    (capture_path,) = tmp_path.rglob("*.json")
    saved = json.loads(capture_path.read_text())
    assert saved["run_complete"] is False
    assert "expected" not in saved
