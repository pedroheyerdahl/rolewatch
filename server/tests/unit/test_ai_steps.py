import ast
import json
from decimal import Decimal
from importlib.util import resolve_name
from inspect import Parameter, signature
from pathlib import Path

import httpx
import pytest
from langchain_core.exceptions import ModelRefusalError
from langchain_openai import ChatOpenAI
from openai import LengthFinishReasonError
from pydantic import ValidationError, create_model

from rolewatch import ai_steps, config, employer, exa, exa_client, graph, jev, paid_usage, web_postings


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
    openai_requests = []

    def observe(provider, step, request, maximum_cost, live_call):
        key = provider, step, json.dumps(request, sort_keys=True)
        if key not in recordings:
            calls.append((provider, step, maximum_cost))
            recordings[key] = json.dumps(live_call(), allow_nan=False)
        return json.loads(recordings[key])

    def openai_reply(request):
        openai_requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "chatcmpl-ai-steps", "object": "chat.completion", "created": 0, "model": "gpt-6-luna",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": '{"excluded":[0]}'}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
        })

    exa_transport.body = b'{"results":[{"url":"https://example.com/job"}],"costDollars":{"total":0.007}}'
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    monkeypatch.setattr(jev, "read_response", lambda *_: json.dumps({
        "answers": {"match": {"probability": 0.8}, "eligible": {"probability": 0.9}},
        "usage": {"inputTokens": 17, "outputTokens": 0},
        "providerMetadata": {"gateway": {"cost": "0.0001"}},
    }))
    questions = {"match": {"type": "boolean", "instructions": "Does the title match?"},
                 "eligible": {"type": "boolean", "instructions": "Is the candidate eligible?"}}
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
    assert "max_completion_tokens" not in openai_requests[0]
    assert openai_requests[1]["max_completion_tokens"] == paid_usage.OPENAI_OUTPUT_TOKEN_LIMIT
    assert openai_requests[1]["service_tier"] == "default"
    openai_identity = json.loads(next(iter(recordings))[2])
    for option in ("max_completion_tokens", "service_tier"):
        assert openai_identity[option] == openai_requests[1][option]
    assert calls[0][2] > 0 and calls[1][2] > 0
    assert calls[2][2] == Decimal("0.002752512")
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


def test_observed_jev_requires_a_cost_bound_before_dispatch(monkeypatch):
    monkeypatch.setattr(jev, "MODEL", "typesafe-ai/unpriced")
    monkeypatch.setattr(jev, "read_response", lambda *_: pytest.fail("Dispatched a Jev request with unknown cost"))

    def observe(_provider, _step, _request, maximum_cost, live_call):
        assert maximum_cost is None
        return live_call()

    token = paid_usage.provider_observer.set(observe)
    try:
        with pytest.raises(ValueError, match="reservation pricing"):
            jev.evaluate({}, {"match": {"type": "boolean"}}, "fixture", step="jev_title_choice")
    finally:
        paid_usage.provider_observer.reset(token)


def test_keyless_replay_runs_page_verification(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    monkeypatch.setattr(paid_usage, "init_chat_model", lambda *_a, **_kw: pytest.fail("Initialized OpenAI during replay"))
    url = "https://fixture.com/jobs/engineer"
    quote = "This exact opening has been filled."
    pages = {url: web_postings.LivePage(url, quote, "Engineer")}

    def replay(provider, step, request, _maximum_cost, _live_call):
        assert (provider, step) == ("openai", "page_reader")
        assert json.loads(request["payload"])["pages"][0]["url"] == url
        return {"parsed": {"openings": [], "closures": [{"page": 0, "quote": quote}]}, "raw": None,
                "raw_parsed_model": False, "parsing_error": None, "raised": False}

    with paid_usage.replay_provider_calls(replay, providers={"openai"}):
        assert not config.exa_configured()
        assert web_postings.verify_pages(pages).closures == {url: quote}
    assert config.exa_configured() and not config.model_configured()


def test_replay_blocks_live_calls_at_all_three_provider_boundaries(monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    monkeypatch.setattr(exa_client, "read_response", lambda *_a, **_kw: pytest.fail("Exa dispatched during replay"))
    monkeypatch.setattr(jev, "read_response", lambda *_: pytest.fail("Jev dispatched during replay"))
    monkeypatch.setattr(paid_usage, "init_chat_model", lambda *_a, **_kw: pytest.fail("OpenAI dispatched during replay"))

    def dispatch(_provider, _step, _request, _maximum_cost, live_call):
        return live_call()

    with paid_usage.replay_provider_calls(dispatch, providers={"openai", "exa", "jev"}):
        assert config.model_configured() and config.exa_configured()
        model = paid_usage.structured_model("openai:gpt-6-luna", graph.TitleTriage, "offline")
        with pytest.raises(RuntimeError, match="Live openai"):
            paid_usage.invoke_openai(model, "offline", {}, step="title_triage")
        with pytest.raises(RuntimeError, match="Live exa"):
            exa.search("Engineer", step="discovery_search")
        with pytest.raises(RuntimeError, match="Live jev"):
            jev.evaluate({}, {"match": {"type": "boolean"}}, "fixture", step="jev_title_choice")


def test_observed_eligibility_research_applies_each_arms_limit(monkeypatch):
    seen = []

    def observe(_provider, step, request, _maximum_cost, _live_call):
        assert step == "eligibility_research"
        seen.append(request["payload"]["numResults"])
        pages = [{"url": f"https://replay-fixture.com/job/{i}", "text": "We hire in Brazil."}
                 for i in range(2)]
        return {"parsed": {"results": pages}, "parsing_error": None}

    posting = {"url": "https://replay-fixture.com/jobs/engineer", "key": "web:fixture", "company": "Fixture",
               "title": "Engineer"}
    token = paid_usage.provider_observer.set(observe)
    try:
        first, _ = employer.research(posting, "Brazil", need_remote=True, need_employer=False)
        monkeypatch.setattr(employer, "RESEARCH_RESULT_LIMIT", 1)
        second, _ = employer.research(posting, "Brazil", need_remote=True, need_employer=False)
    finally:
        paid_usage.provider_observer.reset(token)
    assert seen == [8, 1]
    assert len(first) == 2 and len(second) == 1


def test_preferred_careers_subpage_limit_changes_request_and_step_digest(monkeypatch):
    counts = []

    def observe(_provider, _step, request, _maximum_cost, _live_call):
        counts.append(request["payload"]["subpages"])
        return {"parsed": {"results": []}, "parsing_error": None}

    token = paid_usage.provider_observer.set(observe)
    try:
        before = ai_steps.digests()["preferred_careers"]
        exa.career_subpages("https://fixture.com/careers", ["Engineer"], step="preferred_careers")
        monkeypatch.setattr(exa, "CAREER_SUBPAGE_LIMIT", 4)
        exa.career_subpages("https://fixture.com/careers", ["Engineer"], step="preferred_careers")
        after = ai_steps.digests()["preferred_careers"]
    finally:
        paid_usage.provider_observer.reset(token)
    assert counts == [5, 4]
    assert before != after
