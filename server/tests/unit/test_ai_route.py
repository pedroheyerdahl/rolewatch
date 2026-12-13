import httpx
import pytest
from openai import APIStatusError

from rolewatch import ai_route
from rolewatch.telemetry import OPENAI_QUOTA_ERROR, classify_failure


def refusal(status, code):
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    response = httpx.Response(status, request=request)
    return APIStatusError("refused", response=response, body={"code": code})


@pytest.fixture(autouse=True)
def gateway(monkeypatch):
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "gateway-key")
    monkeypatch.setattr(ai_route, "_gateway_until", 0.0)


def test_billing_refusal_reruns_through_gateway_until_probe(monkeypatch):
    routes = []

    def call():
        routes.append(ai_route.client_options().get("base_url"))
        if len(routes) == 1:
            raise refusal(429, "insufficient_quota")
        return "ok"

    assert ai_route.run(call) == "ok"
    assert routes == [None, ai_route.GATEWAY_URL]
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


def test_gateway_without_credit_counts_as_billing():
    assert classify_failure(refusal(402, "insufficient_funds")) == OPENAI_QUOTA_ERROR
