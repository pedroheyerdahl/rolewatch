import httpx
from contextvars import ContextVar
from unittest.mock import MagicMock, call

import pytest
from openai import APIStatusError

from rolewatch import ai_route, paid_usage, store
from rolewatch.config import LOCAL_WORKSPACE_ID
from rolewatch.telemetry import OPENAI_QUOTA_ERROR


def refusal(status, code):
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    response = httpx.Response(status, request=request)
    return APIStatusError("refused", response=response, body={"code": code})


@pytest.fixture(autouse=True)
def gateway(monkeypatch):
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "gateway-key")
    monkeypatch.setattr(ai_route, "_gateway_until", 0.0)
    monkeypatch.setattr(ai_route, "_paused_until", 0.0)


def test_billing_refusal_reruns_through_gateway_until_probe(monkeypatch, caplog):
    from rolewatch import stops

    routes = []

    def call():
        routes.append(ai_route.client_options().get("base_url"))
        if len(routes) == 1:
            raise refusal(429, "insufficient_quota")
        return "ok"

    assert ai_route.run(call) == "ok"
    assert routes == [None, ai_route.GATEWAY_URL]
    # Calls go on, so the fallback is a digest stop, not an urgent billing alert.
    fallback, = (stops._stop(record) for record in caplog.records if record.getMessage() == "ai_route_gateway_fallback")
    assert fallback == ("ai_route_gateway_fallback", "openai", None)
    assert not stops._urgent(*fallback)
    assert ai_route.client_options()["api_key"] == "gateway-key"
    clock = ai_route.monotonic() + ai_route.PROBE_SECONDS + 1
    monkeypatch.setattr(ai_route, "monotonic", lambda: clock)
    assert ai_route.client_options() == {}


@pytest.mark.parametrize("env", [{"ROLEWATCH_AI_FALLBACK": "off"}, {"AI_GATEWAY_API_KEY": ""}])
def test_fallback_off_or_unkeyed_keeps_direct(monkeypatch, env):
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    def call():
        raise refusal(429, "insufficient_quota")

    with pytest.raises(APIStatusError):
        ai_route.run(call)
    assert ai_route.client_options() == {}


def test_other_errors_are_not_rerouted():
    def call():
        raise refusal(500, "server_error")

    with pytest.raises(APIStatusError):
        ai_route.run(call)
    assert not ai_route.via_gateway()


def test_a_billing_refusal_on_every_route_defers_later_calls_until_the_probe(monkeypatch):
    def call():
        raise refusal(402 if ai_route.via_gateway() else 429, "insufficient_quota")

    with pytest.raises(APIStatusError):
        ai_route.run(call)
    # The next item of a backlog waits before it reserves, rather than sending another refused request.
    with store.bind_workspace(LOCAL_WORKSPACE_ID), pytest.raises(paid_usage.PaidUsageLimit) as paused:
        paid_usage.reserve_call("openai", paid_usage.Decimal("0.01"))
    assert paused.value.reason == OPENAI_QUOTA_ERROR and paused.value.work_deferred
    clock = ai_route.monotonic() + ai_route.PROBE_SECONDS + 1
    monkeypatch.setattr(ai_route, "monotonic", lambda: clock)
    assert ai_route.paused_seconds() == 0


def test_a_direct_refusal_after_another_call_opened_the_gateway_reruns_there_without_pausing(monkeypatch):
    routes = []

    def call():
        routes.append(ai_route.client_options().get("base_url"))
        if len(routes) == 1:
            # Another call's refusal opens the gateway while this one waits on OpenAI direct.
            monkeypatch.setattr(ai_route, "_gateway_until", ai_route.monotonic() + ai_route.PROBE_SECONDS)
            raise refusal(429, "insufficient_quota")
        return "ok"

    assert ai_route.run(call) == "ok"
    assert routes == [None, ai_route.GATEWAY_URL] and ai_route.paused_seconds() == 0


def test_an_attempt_keeps_its_route_when_the_gateway_window_ends_mid_call(monkeypatch):
    monkeypatch.setattr(ai_route, "_gateway_until", ai_route.monotonic() + ai_route.PROBE_SECONDS)
    routes = []

    def call():
        monkeypatch.setattr(ai_route, "_gateway_until", 0.0)
        routes.append(ai_route.client_options().get("base_url"))
        raise refusal(402, "insufficient_quota")

    with pytest.raises(APIStatusError):
        ai_route.run(call)
    # The refusal came from the gateway it was sent to, the last route, so later calls pause.
    assert routes == [ai_route.GATEWAY_URL] and ai_route.paused_seconds() > 0


def test_background_work_uses_flex_on_the_gateway_too(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-direct-key")
    monkeypatch.setattr(ai_route, "_gateway_until", ai_route.monotonic() + ai_route.PROBE_SECONDS)
    assert ai_route.via_gateway()
    assert not paid_usage.flex_tier()
    with paid_usage.background_work():
        assert paid_usage.flex_tier()
    class Reply(paid_usage.BaseModel):
        text: str

    flex = paid_usage._StructuredOpenAI("openai:gpt-6-luna", Reply, "Reply.", 35, False, None,
                                        paid_usage.OPENAI_OUTPUT_TOKEN_LIMIT)
    assert flex.gateway_runnable.alternatives["budgeted_flex"].first.root_client.base_url.host == "ai-gateway.vercel.sh"
    # Only Flex pins the provider. Standard keeps the gateway's normal routing.
    only_openai = {"providerOptions": {"gateway": {"only": ["openai"]}}}
    assert flex.gateway_runnable.alternatives["budgeted_flex"].first.bound.extra_body == only_openai
    assert flex.gateway_runnable.alternatives["budgeted"].first.bound.extra_body is None
    assert flex.runnable.alternatives["budgeted_flex"].first.bound.extra_body is None
    assert ai_route.flex_request_options() == {"extra_body": only_openai}
    monkeypatch.setattr(ai_route, "_gateway_until", 0.0)
    assert ai_route.flex_request_options() == {}


def test_gateway_responses_pin_only_flex_and_leave_the_standard_fallback_available(monkeypatch):
    monkeypatch.setattr(ai_route, "_gateway_until", ai_route.monotonic() + ai_route.PROBE_SECONDS)
    client = MagicMock()
    client.__enter__.return_value = client
    client.with_options.return_value = client
    answer = MagicMock()
    answer.model_dump.return_value = {"status": "completed", "output_text": "{}"}
    client.responses.create.side_effect = [refusal(429, "capacity"), answer]
    monkeypatch.setattr(paid_usage, "OpenAI", lambda **_: client)
    monkeypatch.setattr(paid_usage, "reserve_call", lambda *_: object())
    monkeypatch.setattr(paid_usage, "record_usage", lambda *_, **__: None)

    body = {"model": "gpt-6-luna", "input": "Fixture", "max_output_tokens": 32}
    with paid_usage.background_work():
        paid_usage.invoke_openai_responses(body, step="description_facts")
    assert client.responses.create.call_args_list == [
        call(**body, **ai_route.FLEX_GATEWAY_REQUEST, service_tier="flex"),
        call(**body, service_tier="default"),
    ]


def test_gateway_chat_input_is_priced_at_the_cache_write_rate_it_is_billed_at():
    # Measured on the gateway: 1,610 uncached input and 17 output tokens cost $0.000209675 standard, half on Flex.
    usage = {"input_tokens": 1610, "output_tokens": 17}
    standard = paid_usage._openai_cost("gpt-6-luna", paid_usage._gateway_billed(usage))
    assert round(standard, 8) == paid_usage.Decimal("0.00020975")
    flex = {**usage, "input_token_details": {"flex": 1610}}
    assert paid_usage._openai_cost("gpt-6-luna", paid_usage._gateway_billed(flex)) == standard / 2
    cached = {**usage, "input_token_details": {"cache_read": 1000, "cache_creation": 100}}
    assert paid_usage._gateway_billed(cached) is cached
    # Past 272,000 input tokens the whole request costs double for input and half again for output.
    assert paid_usage._openai_cost("gpt-6-luna", {"input_tokens": 300_000, "output_tokens": 1_000}) == paid_usage.Decimal("0.06075")


def test_a_call_is_settled_on_the_route_that_served_it(monkeypatch):
    # Another call opens the gateway window while this one runs on OpenAI direct.
    def call():
        monkeypatch.setattr(ai_route, "_gateway_until", ai_route.monotonic() + ai_route.PROBE_SECONDS)
        return "ok"

    monkeypatch.setattr(ai_route, "_served_route", ContextVar("served", default=None))
    ai_route.run(call)
    assert ai_route.via_gateway() and ai_route.served_provider() == ai_route.OPENAI
