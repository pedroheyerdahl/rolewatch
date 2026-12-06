from contextlib import nullcontext
import json
from unittest.mock import Mock
from urllib.error import HTTPError

import httpx
from fastapi.testclient import TestClient
from openai import APITimeoutError, ContentFilterFinishReasonError, RateLimitError
from psycopg import OperationalError
import pytest

from rolewatch import api, discovery, paid_usage, telemetry
from rolewatch.store import WorkspaceBlocked

REQUEST_ID = "f7e62e72-3141-4f17-9fb8-fc2581331244"


def test_api_validation_logs_safe_reason_and_propagates_request_id(capsys):
    prompt = "Private search preferences." * 100
    response = TestClient(api.app).post("/api/profile/work-suggestions", json={"prompt": prompt},
                                        headers={"x-request-id": REQUEST_ID})

    assert response.status_code == 422
    assert response.headers["x-request-id"] == REQUEST_ID
    logs = capsys.readouterr().out
    assert prompt not in logs
    event = json.loads(logs)
    assert event["request_id"] == REQUEST_ID
    assert event["route"] == "/api/profile/work-suggestions"
    assert event["status"] == 422
    assert event["reason"] == "validation_error"


@pytest.mark.parametrize(("failure", "reason"), [
    ("timeout", "timeout"), ("validation", "validation_error"), ("content_filter", "operation_failed"),
])
def test_search_suggestions_logs_one_failed_stage(monkeypatch, capsys, failure, reason):
    model = Mock()
    if failure == "timeout":
        model.invoke.side_effect = APITimeoutError(request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    elif failure == "content_filter":
        model.invoke.side_effect = ContentFilterFinishReasonError()
    else:
        model.invoke.return_value = {"parsed": None}
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(paid_usage, "reserve_call", lambda *_: None)
    monkeypatch.setattr(api, "db", nullcontext)
    monkeypatch.setattr(api, "profile_data", lambda _: {"facts": [{"id": "skill-python", "text": "Skill: Python"}]})
    monkeypatch.setattr(discovery, "structured_model", lambda *_args, **_kwargs: model)

    response = TestClient(api.app).post("/api/profile/work-suggestions", json={"prompt": "Focus on data engineering"},
                                        headers={"x-request-id": REQUEST_ID})

    assert response.status_code == 502
    model.invoke.assert_called_once()
    event, = [record for record in map(json.loads, capsys.readouterr().out.splitlines())
              if record["message"] == "stage_completed"]
    assert (event["stage"], event["outcome"], event["reason"], event["request_id"]) == (
        "search_suggestions", "error", reason, REQUEST_ID,
    )


def test_resume_preview_logs_rejected_suggestion_without_document_text(monkeypatch, capsys):
    title = "Data Engineer"
    source = "Built a scheduled reporting pipeline in Python."
    reader = Mock()
    reader.invoke.return_value = {"work_history": [{"title": title, "responsibilities": [
        {"source": source, "rewrite": "Developed a scheduled Python reporting pipeline."},
        {"source": "Led a Kubernetes migration.", "rewrite": "Migrated workloads to Kubernetes."},
    ]}], "skills": ["Python"]}
    monkeypatch.setattr(paid_usage, "reserve_call", lambda *_: None)
    monkeypatch.setattr(api, "db", nullcontext)
    monkeypatch.setattr(api, "profile_data", lambda _: {"facts": [], "languages": []})
    monkeypatch.setattr(api.resume, "structured_model", lambda *_a, **_kw: reader)

    response = TestClient(api.app).post("/api/profile/resume/preview", content=f"{title}\n{source}",
                                        headers={"content-type": "text/plain", "x-request-id": REQUEST_ID})

    assert response.status_code == 200
    logs = capsys.readouterr().out
    rejected, = [record for record in map(json.loads, logs.splitlines())
                 if record["message"] == "resume_suggestions_rejected"]
    assert rejected["request_id"] == REQUEST_ID
    assert rejected["source_not_found_count"] == 1
    assert source not in logs
    assert "Kubernetes" not in logs


def test_database_failure_logs_reason_and_hides_connection_details(monkeypatch, capsys):
    details = "private connection details"
    monkeypatch.setattr(api, "db", Mock(side_effect=OperationalError(details)))

    response = TestClient(api.app).get("/api/health")

    assert response.status_code == 500
    logs = capsys.readouterr().out
    assert details not in logs
    event = json.loads(logs)
    assert event["reason"] == "database_error"
    assert event["request_id"] == response.headers["x-request-id"]


@pytest.mark.parametrize(("error", "cause", "level", "outcome", "reason"), [
    (RuntimeError("Model call failed"), TimeoutError("private provider detail"), "error", "error", "timeout"),
    (RateLimitError("private provider detail", response=httpx.Response(
        429, request=httpx.Request("POST", "https://api.openai.com/v1/responses")),
        body={"code": "insufficient_quota"}), None, "error", "error", "openai_billing"),
    (RateLimitError("private provider detail", response=httpx.Response(
        429, request=httpx.Request("POST", "https://api.openai.com/v1/responses")),
        body={"code": "rate_limit_exceeded"}), None, "error", "error", "rate_limited"),
    (RuntimeError("Model call failed"), HTTPError("https://api.exa.ai/search?private-query", 402,
                                                "private provider detail", {}, None),
     "error", "error", "exa_billing"),
    (WorkspaceBlocked(), None, "info", "deferred", None),
])
def test_model_stage_logs_safe_outcome_with_run_id(capsys, error, cause, level, outcome, reason):
    with pytest.raises(type(error)), telemetry.context(run_id="test-run"), telemetry.stage("model_call"):
        raise error from cause

    logs = capsys.readouterr().out
    assert "private provider detail" not in logs
    assert "private-query" not in logs
    event = json.loads(logs)
    assert event["stage"] == "model_call"
    assert event["run_id"] == "test-run"
    assert (event["level"], event["outcome"], event.get("reason")) == (level, outcome, reason)
    assert event["duration_ms"] >= 0
