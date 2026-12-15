"""Where OpenAI-model calls go: OpenAI direct first, the Vercel AI Gateway while direct has no credit.

The gateway serves the same models at the same prices. After a billing refusal from OpenAI, calls use the gateway for
PROBE_SECONDS, then direct is tried again. A Batch is collected at the provider that accepted it. Set
ROLEWATCH_AI_FALLBACK=off, or leave AI_GATEWAY_API_KEY unset, to keep every call direct.

When every route refuses for billing, OpenAI-model calls pause for PROBE_SECONDS: paid_usage defers them before they
reserve, so a backlog waits instead of sending each item to a refusal."""

import os
from contextvars import ContextVar
from time import monotonic

from openai import APIStatusError

from .telemetry import OPENAI_QUOTA_ERROR, classify_failure, event

GATEWAY_URL = "https://ai-gateway.vercel.sh/v1"
PROBE_SECONDS = 600
OPENAI, GATEWAY = "openai", "gateway"

_gateway_until = 0.0
_paused_until = 0.0
# The route of the attempt run() is making, so the call and its refusal handling agree on one route.
_attempt_route = ContextVar("ai_route_attempt", default=None)
# The route of the last attempt a call in this context finished, so settlement prices the route that served it.
_served_route = ContextVar("ai_route_served", default=None)


def fallback_enabled() -> bool:
    return os.getenv("ROLEWATCH_AI_FALLBACK", "") != "off" and bool(os.getenv("AI_GATEWAY_API_KEY", "").strip())


def via_gateway() -> bool:
    route = _attempt_route.get()
    return monotonic() < _gateway_until if route is None else route


def current_provider() -> str:
    return GATEWAY if via_gateway() else OPENAI


def served_provider() -> str:
    """The route that served this context's last call, whatever the gateway window says now."""
    route = _served_route.get()
    return current_provider() if route is None else GATEWAY if route else OPENAI


def provider_options(provider) -> dict:
    """OpenAI client arguments for one provider. Batches name theirs, since one in flight keeps its own."""
    return gateway_options() if provider == GATEWAY else {}


def gateway_options() -> dict:
    return {"base_url": GATEWAY_URL, "api_key": os.environ["AI_GATEWAY_API_KEY"].strip()}


# The gateway spreads a model over several providers. Only OpenAI bills Flex at half price and reads the prompt cache
# its own calls wrote, so each chat or Responses request sent to the gateway names OpenAI as its only provider.
GATEWAY_REQUEST = {"extra_body": {"providerOptions": {"gateway": {"only": ["openai"]}}}}


def request_options() -> dict:
    """Arguments for one chat or Responses request on the current route."""
    return GATEWAY_REQUEST if via_gateway() else {}


def paused_seconds() -> float:
    """How long OpenAI-model calls stay paused after every route refused for billing."""
    return max(0.0, _paused_until - monotonic())


def client_options() -> dict:
    """OpenAI client arguments for the current route. Empty means OpenAI direct."""
    return provider_options(current_provider())


def run(call):
    """Run `call`, which reads client_options() each time. If OpenAI refuses it for billing, run it again through the
    gateway and keep later calls there until the next probe. A billing refusal on the last route pauses later calls."""
    global _gateway_until
    gateway = via_gateway()
    try:
        return _attempt(call, gateway)
    except APIStatusError as error:
        _pause_on_billing(error, last_route=gateway or not fallback_enabled())
    # Another call's refusal may have opened the gateway while this one waited on OpenAI direct.
    if not via_gateway():
        _gateway_until = monotonic() + PROBE_SECONDS
        event("ai_route_gateway_fallback", level="warn", provider="openai", reason=OPENAI_QUOTA_ERROR)
    try:
        return _attempt(call, True)
    except APIStatusError as error:
        _pause_on_billing(error, last_route=True)


def _attempt(call, gateway):
    token = _attempt_route.set(gateway)
    try:
        return call()
    finally:
        _attempt_route.reset(token)
        _served_route.set(gateway)


def _pause_on_billing(error, *, last_route):
    """Re-raise anything but a billing refusal on OpenAI direct with the gateway still to try."""
    global _paused_until
    billing = classify_failure(error) == OPENAI_QUOTA_ERROR
    if billing and last_route:
        _paused_until = monotonic() + PROBE_SECONDS
    if not billing or last_route:
        raise error

