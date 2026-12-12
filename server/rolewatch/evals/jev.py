"""Ask Jev through Vercel AI Gateway. Only the evaluation judge uses it."""
import json
import os
from decimal import Decimal
from math import isfinite
from time import monotonic

from ..paid_usage import observe_provider_call, provider_observer, provider_reply, record_usage, reserve_call
from ..source_http import build_request, read_response

MODEL = "typesafe-ai/jev-1.14.0"

# Standard text context and USD per million input tokens. Output tokens are free.
# https://vercel.com/ai-gateway/models/typesafe-ai/jev-1.14.0
# https://help.typesafe.ai/articles/5187202169-how-much-does-jev-cost
JEV_INPUT_PRICING = {"typesafe-ai/jev-1.14.0": (32_768, Decimal("0.042"))}
TIMEOUT = 10


def api_key():
    return os.getenv("AI_GATEWAY_API_KEY", "").strip()


def evaluate(state, questions, *, step):
    payload = {
        "model": MODEL,
        "state": json.dumps(state, ensure_ascii=False),
        "questions": questions,
    }
    observer = provider_observer.get()
    maximum_cost = None
    if pricing := JEV_INPUT_PRICING.get(payload["model"]):
        context_tokens, input_rate = pricing
        # Allow a full context per question, even when the gateway shares the state.
        maximum_cost = input_rate * context_tokens * max(1, len(questions)) / 1_000_000

    def invoke():
        request = build_request("https://ai-gateway.vercel.sh/v1/evaluate", "application/json", payload,
                                crawler=False)
        request.add_unredirected_header("Authorization", f"Bearer {api_key()}")
        started = monotonic()
        if maximum_cost is None:
            raise ValueError(f"No provider reservation pricing for {payload['model']}")
        reservation = reserve_call("jev", maximum_cost)
        measured = {}
        try:
            body = read_response(request, TIMEOUT)
            response = json.loads(body)
            measured = _reported_usage(response, model=payload["model"])
        except (json.JSONDecodeError, UnicodeDecodeError):
            if observer is None:
                raise
            malformed = {"text": body} if isinstance(body, str) else {"hex": body.hex()}
            return provider_reply(None, started, parsing_error=malformed)
        finally:
            if reservation is not None:
                record_usage(reservation, input_tokens=measured.get("input_tokens") or 0,
                             output_tokens=measured.get("output_tokens") or 0,
                             estimated_dollars=measured.get("dollars"))
        answers = response.get("answers") if isinstance(response, dict) else None
        if not isinstance(answers, dict) or any(not isinstance(answers.get(name), dict) for name in questions):
            message = "Missing Jev answers"
            if observer is None:
                raise ValueError(message)
            return provider_reply(None, started, parsing_error={"message": message},
                                  **measured)
        if observer is None:
            return answers
        return provider_reply(answers, started, **measured)

    if observer is None:
        return invoke()
    reply = observe_provider_call("jev", step, payload, maximum_cost, invoke)
    if (error := reply["parsing_error"]) is not None:
        if "message" in error:
            raise ValueError(error["message"])
        # Recreate the decoder's original error from the malformed body.
        return json.loads(error["text"] if "text" in error else bytes.fromhex(error["hex"]))
    return reply["parsed"]


def _reported_usage(response, *, model):
    if not isinstance(response, dict):
        return {}
    usage = response.get("usage")
    input_tokens = usage.get("inputTokens") if isinstance(usage, dict) else None
    if type(input_tokens) is not int or input_tokens < 0:
        input_tokens = None
    metadata = response.get("providerMetadata")
    gateway = metadata.get("gateway") if isinstance(metadata, dict) else None
    try:
        dollars = float(gateway.get("cost")) if isinstance(gateway, dict) else None
    except (ValueError, TypeError, OverflowError):
        dollars = None
    if dollars is not None and (not isfinite(dollars) or dollars < 0):
        dollars = None
    if dollars is None and input_tokens is not None and (pricing := JEV_INPUT_PRICING.get(model)):
        _, input_rate = pricing
        dollars = input_tokens * input_rate / 1_000_000
    output_tokens = usage.get("outputTokens") if isinstance(usage, dict) else None
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens if type(output_tokens) is int and output_tokens >= 0 else None,
        "dollars": dollars,
    }


def read_probability(value):
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError("Invalid Jev probability")
    return value
