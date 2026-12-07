import ast
import json
from importlib.util import resolve_name
from inspect import Parameter, signature
from pathlib import Path

import httpx
import pytest
from langchain_core.exceptions import ModelRefusalError
from langchain_openai import ChatOpenAI
from openai import LengthFinishReasonError
from pydantic import ValidationError, create_model

from rolewatch import ai_steps, exa, exa_client, graph, jev, paid_usage


PACKAGE = Path(ai_steps.__file__).parent


def test_step_digests_match_fixture():
    expected = json.loads(ai_steps.DIGEST_FILE.read_text())
    actual = ai_steps.digests()
    changed = sorted(step for step in expected.keys() | actual.keys() if expected.get(step) != actual.get(step))
    assert not changed, (
        f"AI steps changed: {', '.join(changed)}. The pull request needs a paired scorecard for each changed step. "
        "Regenerate the digests with python -m rolewatch.ai_steps --write."
    )


def test_provider_step_literals_are_registered():
    literals = {
        node.value.value
        for path in PACKAGE.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.keyword) and node.arg == "step"
        and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
    }
    assert literals <= ai_steps.STEPS.keys()


def test_ai_constants_are_read_from_their_owning_module():
    listed = {ref for refs in ai_steps.STEPS.values() for ref in refs}
    copied = set()
    for path in PACKAGE.rglob("*.py"):
        package = ".".join(("rolewatch", *path.relative_to(PACKAGE).parts[:-1]))
        for node in ast.parse(path.read_text()).body:
            # Function-local imports resolve the current value when the function runs.
            if not isinstance(node, ast.ImportFrom):
                continue
            module = resolve_name("." * node.level + (node.module or ""), package).removeprefix("rolewatch.")
            copied.update(ref for name in node.names if (ref := f"{module}.{name.name}") in listed)
    assert not copied, f"Read these constants through their owning module: {sorted(copied)}"


@pytest.mark.parametrize("function", [
    paid_usage.invoke_openai, graph.invoke_screening, exa_client.post, exa.search, exa.career_subpages,
    exa_client.get_live_pages, jev.evaluate,
])
def test_provider_entry_points_require_a_keyword_step(function):
    step = signature(function).parameters["step"]
    assert step.kind is Parameter.KEYWORD_ONLY and step.default is Parameter.empty


def test_provider_replies_round_trip_without_a_workspace_or_keys(monkeypatch, exa_transport, capsys):
    calls = []
    recordings = {}

    def observe(provider, step, request, maximum_cost, live_call):
        key = provider, step, json.dumps(request, sort_keys=True)
        if key not in recordings:
            calls.append((provider, step, maximum_cost))
            recordings[key] = json.dumps(live_call(), allow_nan=False)
        return json.loads(recordings[key])

    def openai_reply(request):
        return httpx.Response(200, json={
            "id": "chatcmpl-ai-steps", "object": "chat.completion", "created": 0, "model": "gpt-6-luna",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": '{"excluded":[0]}'}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
        })

    exa_transport.body = b'{"results":[{"url":"https://example.com/job"}],"costDollars":{"total":0.007}}'
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    monkeypatch.setattr(jev, "read_response", lambda *_: json.dumps({
        "answers": {"match": {"probability": 0.8}}, "usage": {"inputTokens": 17, "outputTokens": 0},
        "providerMetadata": {"gateway": {"cost": "0.0001"}},
    }))
    questions = {"match": {"type": "boolean", "instructions": "Does the title match?"}}
    with httpx.Client(transport=httpx.MockTransport(openai_reply)) as http:
        monkeypatch.setattr(paid_usage, "init_chat_model", lambda name, **options:
                            ChatOpenAI(model=name.removeprefix("openai:"), api_key="fixture", http_client=http, **options))
        model = paid_usage.structured_model.__wrapped__(
            "openai:gpt-6-luna", graph.TitleTriage, graph.TITLE_TRIAGE_PROMPT, include_raw=True,
        )

        def run():
            return (
                paid_usage.invoke_openai(model, graph.TITLE_TRIAGE_PROMPT, {"titles": {0: "Sales"}},
                                         step="title_triage"),
                exa_client.post("search", {"query": "Data Engineer"}, step="discovery_search"),
                jev.evaluate({"title": "Data Engineer"}, questions, "fixture", step="jev_title_choice"),
            )

        live = run()
        token = paid_usage.provider_observer.set(observe)
        try:
            recorded = run()
            monkeypatch.delenv("EXA_API_KEY")
            http.close()
            monkeypatch.setattr(paid_usage, "init_chat_model", lambda *_a, **_kw: pytest.fail("OpenAI initialized on replay"))
            model = paid_usage.structured_model.__wrapped__(
                "openai:gpt-6-luna", graph.TitleTriage, graph.TITLE_TRIAGE_PROMPT, include_raw=True,
            )
            monkeypatch.setattr(jev, "read_response", lambda *_: pytest.fail("Jev called on replay"))
            assert run() == recorded
        finally:
            paid_usage.provider_observer.reset(token)

    assert recorded[0]["parsed"] == live[0]["parsed"] == graph.TitleTriage(excluded=[0])
    assert recorded[0]["raw"].additional_kwargs == live[0]["raw"].additional_kwargs
    assert recorded[1:] == live[1:]
    assert [(provider, step) for provider, step, _ in calls] == [
        ("openai", "title_triage"), ("exa", "discovery_search"), ("jev", "jev_title_choice"),
    ]
    assert calls[0][2] > 0 and calls[1][2] > 0
    openai_record, exa_record, jev_record = map(json.loads, recordings.values())
    assert (openai_record["input_tokens"], openai_record["output_tokens"]) == (20, 5)
    assert openai_record["dollars"] > 0
    assert exa_record["dollars"] == 0.007
    assert all(reply["latency_ms"] >= 0 for reply in (openai_record, exa_record, jev_record))

    assert (jev_record["input_tokens"], jev_record["output_tokens"], jev_record["dollars"]) == (17, 0, 0.0001)
    events = list(map(json.loads, capsys.readouterr().out.splitlines()))
    assert any(record["message"] == "openai_input_usage" and record["step"] == "title_triage" for record in events)
    assert any(record.get("stage") == "exa_request" and record["step"] == "discovery_search" for record in events)


def test_openai_request_identity_uses_the_schema_contents_and_reasoning_effort():
    requests = []

    def observe(_provider, _step, request, _maximum_cost, _live_call):
        requests.append(request)
        return {"parsed": {"value": "1"}, "raw": None, "raw_parsed_model": False,
                "parsing_error": None, "raised": False}

    integer_output = create_model("Output", value=(int, ...))
    string_output = create_model("Output", value=(str, ...))
    token = paid_usage.provider_observer.set(observe)
    try:
        for schema, effort in ((integer_output, None), (string_output, None), (string_output, "low")):
            model = paid_usage.structured_model("openai:gpt-6-luna", schema, "prompt", reasoning_effort=effort)
            paid_usage.invoke_openai(model, "prompt", {"value": 1}, step="title_triage")
    finally:
        paid_usage.provider_observer.reset(token)
    first, same_name, changed_reasoning = requests
    assert first["schema"] != same_name["schema"]
    assert same_name == {**changed_reasoning, "reasoning_effort": None}


@pytest.mark.parametrize(("finish", "content", "refusal", "error_type"), [
    ("stop", None, "Fixture refusal", ModelRefusalError),
    ("content_filter", None, None, ModelRefusalError),
    ("stop", "not JSON", None, ValidationError),
    ("stop", '{"excluded":"wrong type"}', None, ValidationError),
    ("length", '{"excluded":', None, LengthFinishReasonError),
])
def test_openai_refusals_and_parse_errors_replay(monkeypatch, finish, content, refusal, error_type):
    def respond(_request):
        return httpx.Response(200, json={
            "id": "chatcmpl-error", "object": "chat.completion", "created": 0, "model": "gpt-6-luna",
            "choices": [{"index": 0, "finish_reason": finish, "message":
                         {"role": "assistant", "content": content, "refusal": refusal}}],
            "usage": {"prompt_tokens": 17, "completion_tokens": 3, "total_tokens": 20},
        })

    recorded = None

    def observe(_provider, _step, _request, _maximum_cost, live_call):
        nonlocal recorded
        if recorded is None:
            recorded = json.dumps(live_call(), allow_nan=False)
        return json.loads(recorded)

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        monkeypatch.setattr(paid_usage, "init_chat_model", lambda name, **options:
                            ChatOpenAI(model=name.removeprefix("openai:"), api_key="fixture", http_client=http, **options))
        model = paid_usage.structured_model.__wrapped__("openai:gpt-6-luna", graph.TitleTriage, "prompt")

        def run():
            with pytest.raises(error_type) as caught:
                paid_usage.invoke_openai(model, "prompt", {}, step="title_triage")
            return caught.value

        original = run()
        token = paid_usage.provider_observer.set(observe)
        try:
            live = run()
            http.close()
            replayed = run()
        finally:
            paid_usage.provider_observer.reset(token)

    assert type(original) is type(live) is type(replayed)
    assert str(original) == str(live) == str(replayed)
    if isinstance(original, ModelRefusalError):
        assert original.raw_message.usage_metadata == replayed.raw_message.usage_metadata
    if isinstance(original, (ModelRefusalError, LengthFinishReasonError)):
        assert json.loads(recorded)["input_tokens"] == 17
