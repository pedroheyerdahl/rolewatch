"""Exa Search and fixed-effort Agent runs."""
import json
import math
import re
from contextlib import suppress
from decimal import Decimal
from time import monotonic
from urllib.error import HTTPError

from .config import exa_api_key
from .paid_usage import PaidUsageLimit, observe_provider_call, provider_observer, provider_reply, record_usage, reserve_call
from .store import current_workspace_id
from .source_http import ResponseTooLarge, build_request, read_response
from .telemetry import stage, event

AGENT_EFFORT = "low"
AGENT_COST = Decimal("0.025")
AGENT_ENDPOINT = "agent/runs"


class ExaError(RuntimeError):
    def __init__(self, message: str, *, stop=False):
        super().__init__(message)
        self.stop = stop


def search_reservation(payload):
    """Worst-case charge for a supported Search request."""
    kind = payload.get("type", "auto")
    if kind not in ("auto", "fast", "lite", "instant"):
        raise ValueError("No provider reservation pricing for this Exa search")
    # Search includes text and highlights. Summaries and extra results cost per item.
    results = payload.get("numResults", 10)
    base = Decimal("0.004") if kind in ("lite", "instant") else Decimal("0.007")
    summaries = results if payload.get("contents", {}).get("summary") else 0
    return base + Decimal("0.001") * (max(0, results - 10) + summaries)


def post(endpoint, payload, error_type=ExaError, *, step):
    """Post to a fixed Exa endpoint, with shared limits and failure handling."""
    agent = endpoint == AGENT_ENDPOINT and payload.get("effort") == AGENT_EFFORT and not payload.get("dataSources")
    if endpoint != "search" and not agent:
        raise ValueError("No provider reservation pricing for this Exa endpoint")
    maximum_cost = AGENT_COST if agent else search_reservation(payload)
    observer = provider_observer.get()

    def invoke():
        key = exa_api_key()
        if not key:
            raise error_type("Set EXA_API_KEY in .env and recreate the worker.", stop=True)
        request = build_request(f"https://api.exa.ai/{endpoint}", "application/json", payload,
                                headers={"x-api-key": key}, crawler=False)
        try:
            call = reserve_call("exa", maximum_cost)
        except PaidUsageLimit as error:
            raise error_type(str(error), stop=True) from error
        total = None
        started = monotonic()
        try:
            try:
                body = _read_body(request, endpoint, error_type, step=step)
            except ExaError as error:
                if isinstance(error.__cause__, HTTPError):
                    total = 0  # Exa refused the request (credits, key, rate limit), so nothing was billed.
                raise
            try:
                result = _parse_result(body, endpoint, error_type)
            except ExaError as error:
                if observer is None:
                    raise
                return provider_reply(None, started, parsing_error=str(error))
            cost = result.get("costDollars")
            # A successfully submitted fixed-effort run is charged once, even if
            # the worker resumes its free status reads in another UTC day.
            amount = float(AGENT_COST) if agent else cost.get("total") if isinstance(cost, dict) else None
            if type(amount) in (float, int) and math.isfinite(amount) and amount >= 0:
                total = amount
            event("exa_usage", provider="exa", step=step, endpoint=endpoint,
                  workspace_id=str(current_workspace_id()),
                  cost_usd=total)
            return result if observer is None else provider_reply(result, started, dollars=total)
        finally:
            if call is not None:
                record_usage(call, estimated_dollars=total)

    if observer is None:
        return invoke()
    reply = observe_provider_call("exa", step, {"endpoint": endpoint, "payload": payload}, maximum_cost, invoke)
    if reply["parsing_error"] is not None:
        raise error_type(reply["parsing_error"])
    return reply["parsed"]


def agent_status(run_id, *, step):
    if not valid_agent_id(run_id):
        raise ValueError("Invalid Exa Agent run ID")
    endpoint = f"{AGENT_ENDPOINT}/{run_id}"
    observer = provider_observer.get()

    def invoke():
        started = monotonic()
        request = build_request(f"https://api.exa.ai/{endpoint}", "application/json",
                                headers={"x-api-key": exa_api_key()}, crawler=False)
        result = _parse_result(_read_body(request, endpoint, ExaError, step=step), endpoint, ExaError)
        return result if observer is None else provider_reply(result, started, dollars=0)

    if observer is None:
        return invoke()
    return observe_provider_call("exa", step, {"endpoint": endpoint}, Decimal(0), invoke)["parsed"]


def valid_agent_id(value):
    return isinstance(value, str) and re.fullmatch(r"agent_run_[A-Za-z0-9_.:-]{1,180}", value) is not None


def _read_body(request, endpoint, error_type, *, step):
    body = None
    try:
        with stage("exa_request", provider="exa", step=step), suppress(ResponseTooLarge):
            body = read_response(request, timeout=25, max_bytes=2_000_000)
    except HTTPError as error:
        event("provider_failed", level="warn", provider="exa", reason="http_error", status=error.code)
        raise error_type(f"Exa returned HTTP {error.code}. Check the key, credits, or rate limit.",
                         stop=error.code in (401, 402, 403, 429)) from error
    except (OSError, ValueError) as error:
        raise error_type(f"Exa did not return a readable {endpoint} response.") from error
    if body is None:
        raise error_type("Exa response exceeded the size limit.")
    return body


def _parse_result(body, endpoint, error_type):
    try:
        result = json.loads(body)
    except ValueError:
        raise error_type(f"Exa did not return a readable {endpoint} response.") from None
    if endpoint.startswith(AGENT_ENDPOINT):
        if not isinstance(result, dict) or not valid_agent_id(result.get("id")):
            raise error_type("Exa did not return an Agent run ID.")
    elif not isinstance(result, dict) or not isinstance(result.get("results"), list):
        raise error_type("Exa did not return a result list.")
    return result
