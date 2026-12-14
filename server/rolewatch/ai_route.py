"""Where OpenAI-model calls go: OpenAI direct first, the Vercel AI Gateway while direct has no credit.

The gateway serves the same models at the same prices. After a billing refusal from OpenAI, calls use the gateway for
PROBE_SECONDS, then direct is tried again. Batch stays on OpenAI direct, since the gateway's Batch API differs. Set
ROLEWATCH_AI_FALLBACK=off, or leave AI_GATEWAY_API_KEY unset, to keep every call direct.

When every route refuses for billing, OpenAI-model calls pause for PROBE_SECONDS: paid_usage defers them before they
reserve, so a backlog waits instead of sending each item to a refusal."""

import os
from time import monotonic

from openai import APIStatusError

from .telemetry import OPENAI_QUOTA_ERROR, classify_failure, event

GATEWAY_URL = "https://ai-gateway.vercel.sh/v1"
PROBE_SECONDS = 600

_gateway_until = 0.0
_paused_until = 0.0


def fallback_enabled() -> bool:
    return os.getenv("ROLEWATCH_AI_FALLBACK", "") != "off" and bool(os.getenv("AI_GATEWAY_API_KEY", "").strip())


def via_gateway() -> bool:
    return monotonic() < _gateway_until


def gateway_options() -> dict:
    return {"base_url": GATEWAY_URL, "api_key": os.environ["AI_GATEWAY_API_KEY"].strip()}


def paused_seconds() -> float:
    """How long OpenAI-model calls stay paused after every route refused for billing."""
    return max(0.0, _paused_until - monotonic())


def client_options() -> dict:
    """OpenAI client arguments for the current route. Empty means OpenAI direct."""
    return gateway_options() if via_gateway() else {}


def run(call):
    """Run `call`, which reads client_options() each time. If OpenAI refuses it for billing, run it again through the
    gateway and keep later calls there until the next probe. A billing refusal on the last route pauses later calls."""
    global _gateway_until
    # The route this call goes out on: another call may open the gateway while this one waits on OpenAI direct.
    last_route = via_gateway() or not fallback_enabled()
    try:
        return call()
    except APIStatusError as error:
        _pause_on_billing(error, last_route)
    if not via_gateway():
        _gateway_until = monotonic() + PROBE_SECONDS
        event("ai_route_gateway_fallback", level="warn", provider="openai", reason=OPENAI_QUOTA_ERROR)
    try:
        return call()
    except APIStatusError as error:
        _pause_on_billing(error, True)


def _pause_on_billing(error, last_route):
    """Re-raise anything but a billing refusal on OpenAI direct with the gateway still to try."""
    global _paused_until
    billing = classify_failure(error) == OPENAI_QUOTA_ERROR
    if billing and last_route:
        _paused_until = monotonic() + PROBE_SECONDS
    if not billing or last_route:
        raise error
