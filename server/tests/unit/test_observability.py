from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import json
from unittest.mock import Mock
from urllib.error import HTTPError

import httpx
from fastapi.testclient import TestClient
from langchain_core.exceptions import ModelRefusalError
from langchain_openai import ChatOpenAI
from openai import APIStatusError, LengthFinishReasonError, RateLimitError
from psycopg import OperationalError
import pytest
from pydantic import ValidationError, create_model

from rolewatch import api, api_profile, paid_usage, resume, telemetry, title_triage
from rolewatch.store import WorkspaceBlocked

REQUEST_ID = "f7e62e72-3141-4f17-9fb8-fc2581331244"


@pytest.mark.parametrize(("path", "body", "location", "error_type", "message"), [
    ("profile", {"facts": [{"id": "dup", "text": "Private profile text"}] * 2, "languages": []},
     ["body", "facts"], "value_error", "Profile fact IDs must be unique"),
    ("companies/cover", {"name": "x" * 121, "url": "https://example.org/private", "covered": True},
     ["body"], "value_error", "Company names can be up to 120 characters."),
    ("profile", {"facts": [{"id": "id", "text": "Private" * 300}], "languages": []},
     ["body", "facts", 0, "text"], "string_too_long", "String should have at most 2000 characters"),
    ("criteria", {"private unknown key": "Private field value"},
     ["body"], "extra_forbidden", "Extra inputs are not permitted"),
])
def test_api_validation_omits_submitted_data(path, body, location, error_type, message, capsys):
    response = TestClient(api.app).put(f"/api/{path}", json=body, headers={"x-request-id": REQUEST_ID})

    assert response.status_code == 422
    assert response.headers["x-request-id"] == REQUEST_ID
    assert response.json() == {"detail": [{"type": error_type, "loc": location, "msg": message}]}
    logs = capsys.readouterr().out
    assert "private" not in logs.lower()
    event = json.loads(logs)
    assert event["request_id"] == REQUEST_ID
    assert event["route"] == f"/api/{path}"
    assert event["status"] == 422
    assert event["reason"] == "validation_error"


def test_search_suggestions_logs_one_failed_stage(monkeypatch, capsys):
    model = Mock()
    model.invoke.return_value = {"parsed": None}
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(paid_usage, "reserve_call", lambda *_: None)
    monkeypatch.setattr(api_profile, "db", nullcontext)
    monkeypatch.setattr(api_profile, "profile_data", lambda _: {"facts": [{"id": "skill-python", "text": "Skill: Python"}]})
    monkeypatch.setattr(resume, "structured_model", lambda *_args, **_kwargs: model)

    response = TestClient(api.app).post("/api/profile/work-suggestions", json={"prompt": "Focus on data engineering"},
                                        headers={"x-request-id": REQUEST_ID})

    assert response.status_code == 502
    model.invoke.assert_called_once()
    event, = [record for record in map(json.loads, capsys.readouterr().out.splitlines())
              if record["message"] == "stage_completed"]
    assert (event["stage"], event["outcome"], event["reason"], event["request_id"]) == (
        "search_suggestions", "error", "validation_error", REQUEST_ID,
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
    monkeypatch.setattr(api_profile, "db", nullcontext)
    monkeypatch.setattr(api_profile, "profile_data", lambda _: {"facts": [], "languages": []})
    monkeypatch.setattr(resume, "structured_model", lambda *_a, **_kw: reader)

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
    (APIStatusError("private provider detail", response=httpx.Response(
        402, request=httpx.Request("POST", "https://ai-gateway.vercel.sh/v1/responses")), body=None),
     None, "error", "error", "openai_billing"),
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


def test_openai_request_identity_tracks_schema_and_reasoning_effort_across_timeouts():
    requests = []

    def observe(_provider, _step, request, _maximum_cost, _live_call):
        requests.append(request)
        return {"parsed": {"value": "1"}, "raw": None, "raw_parsed_model": False,
                "parsing_error": None, "raised": False}

    integer_output = create_model("Output", value=(int, ...))
    string_output = create_model("Output", value=(str, ...))
    with paid_usage.replay_provider_calls(observe, providers={"openai"}):
        for schema, effort, timeout in ((integer_output, None, 35), (string_output, None, 35),
                                        (string_output, "low", 35), (string_output, "low", 10)):
            model = paid_usage.structured_model("openai:gpt-6-luna", schema, "prompt",
                                               reasoning_effort=effort, timeout=timeout)
            paid_usage.invoke_openai(model, "prompt", {"value": 1}, step="title_triage")
    first, same_name, changed_reasoning, changed_timeout = requests
    assert first["schema"] != same_name["schema"]
    assert same_name == {**changed_reasoning, "reasoning_effort": None}
    assert changed_reasoning == changed_timeout
    assert "timeout" not in changed_timeout

@pytest.mark.parametrize(("finish", "content", "refusal", "error_type"), [
    ("stop", None, "Fixture refusal", ModelRefusalError),
    ("content_filter", None, None, ModelRefusalError),
    ("stop", '{"excluded":"wrong type"}', None, ValidationError),
    ("length", '{"excluded":', None, LengthFinishReasonError),
])
def test_openai_replay_preserves_provider_errors(monkeypatch, record_provider_replies, finish, content, refusal, error_type):
    response = {
        "id": "chatcmpl-error", "object": "chat.completion", "created": 0, "model": "gpt-6-luna",
        "choices": [{"index": 0, "finish_reason": finish, "message":
                     {"role": "assistant", "content": content, "refusal": refusal}}],
        "usage": {"prompt_tokens": 17, "completion_tokens": 3, "total_tokens": 20},
    }

    def run():
        with pytest.raises(error_type) as caught:
            paid_usage.invoke_openai(model, "prompt", {}, step="title_triage")
        return caught.value

    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response))) as http:
        monkeypatch.setattr(paid_usage, "init_chat_model", lambda name, **options:
                            ChatOpenAI(model=name.removeprefix("openai:"), api_key="fixture", http_client=http, **options))
        model = paid_usage.structured_model.__wrapped__("openai:gpt-6-luna", title_triage.TitleTriage, "prompt")
        original = run()
        with record_provider_replies() as (records, replay):
            assert str(run()) == str(original)
    with paid_usage.replay_provider_calls(replay, providers={"openai"}):
        result = run()
    assert type(result) is type(original) and str(result) == str(original)
    if isinstance(original, ModelRefusalError):
        assert result.raw_message.usage_metadata == original.raw_message.usage_metadata
    if isinstance(original, (ModelRefusalError, LengthFinishReasonError)):
        _, reply = next(iter(records.values()))
        assert reply["input_tokens"] == 17 and reply["dollars"] > 0


def test_replay_live_callback_stays_blocked_in_another_thread():
    with ThreadPoolExecutor(max_workers=1) as pool:
        def dispatch(_provider, _step, _request, _maximum, live_call):
            return pool.submit(live_call).result()

        with paid_usage.replay_provider_calls(dispatch, providers={"openai"}):
            with pytest.raises(RuntimeError, match="Live openai calls are disabled"):
                paid_usage.observe_provider_call("openai", "title_triage", {}, 1,
                                                 lambda: pytest.fail("Live transport called during replay"))
