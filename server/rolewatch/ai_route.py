"""Where OpenAI-model calls go: OpenAI direct first, the Vercel AI Gateway while direct has no credit.

The gateway serves the same models at the same prices. After a billing refusal from OpenAI, calls use the gateway for
PROBE_SECONDS, then direct is tried again. Batch stays on OpenAI direct, since the gateway's Batch API differs. Set
ROLEWATCH_AI_FALLBACK=off, or leave AI_GATEWAY_API_KEY unset, to keep every call direct."""

import os
from time import monotonic

from openai import APIStatusError

from .telemetry import OPENAI_QUOTA_ERROR, classify_failure, event

GATEWAY_URL = "https://ai-gateway.vercel.sh/v1"
PROBE_SECONDS = 600
OPENAI, GATEWAY = "openai", "gateway"

_gateway_until = 0.0


def fallback_enabled() -> bool:
    return os.getenv("ROLEWATCH_AI_FALLBACK", "") != "off" and bool(os.getenv("AI_GATEWAY_API_KEY", "").strip())


def via_gateway() -> bool:
    return monotonic() < _gateway_until


def current_provider() -> str:
    return GATEWAY if via_gateway() else OPENAI


def provider_options(provider) -> dict:
    """OpenAI client arguments for one provider. Batches name theirs, since one in flight keeps its own."""
    return gateway_options() if provider == GATEWAY else {}


def gateway_options() -> dict:
    return {"base_url": GATEWAY_URL, "api_key": os.environ["AI_GATEWAY_API_KEY"].strip()}


def client_options() -> dict:
    """OpenAI client arguments for the current route. Empty means OpenAI direct."""
    return provider_options(current_provider())


def run(call):
    """Run `call`, which reads client_options() each time. If OpenAI refuses it for billing, run it again through the
    gateway and keep later calls there until the next probe."""
    try:
        return call()
    except APIStatusError as error:
        if via_gateway() or not fallback_enabled() or classify_failure(error) != OPENAI_QUOTA_ERROR:
            raise
    trip()
    return call()


def trip():
    global _gateway_until
    _gateway_until = monotonic() + PROBE_SECONDS
    event("ai_route_gateway_fallback", level="warn", provider="openai", reason=OPENAI_QUOTA_ERROR)
