"""Reserve provider capacity and record reported usage per workspace."""
import json
from contextlib import contextmanager
from contextvars import ContextVar
import re
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.exceptions import ModelRefusalError
from langchain_core.messages import AIMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.runnables import ConfigurableField
from openai import ContentFilterFinishReasonError

from .config import LOCAL_SUBJECT, admin_subject, open_signup_cap, provider_call_limit
from .store import WorkspaceBlocked, check_worker_stopping, current_workspace_id, db
from .telemetry import LIFETIME_BUDGET_ERROR, event

SCREENING_LIMIT_MESSAGE = "Daily screening limit reached. Screening resumes at 00:00 UTC."
ACCOUNT_SCREENING = "account_screening"
RUN_RECHECKS = "run_rechecks"
LIFETIME_PROVIDER_BUDGET = Decimal("2.50")
LIFETIME_RESERVATION_PENDING = "account_lifetime_pending"
OPENAI_OUTPUT_TOKEN_LIMIT = 16_384
OPENAI_SCHEMA_BYTE_LIMIT = 16_384

# Standard USD per million tokens (input, cache read, 30-minute cache write, output).
# https://developers.openai.com/api/docs/pricing
OPENAI_TOKEN_RATES = {
    "gpt-6.1-terra": (Decimal("1.00"), Decimal("0.05"), Decimal("1.25"), Decimal("5.00")),
    "gpt-6-luna": (Decimal("0.10"), Decimal("0.01"), Decimal("0.125"), Decimal("0.50")),
}


def _openai_cost(model_name: str, usage: UsageMetadata) -> Decimal | None:
    alias = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model_name)
    rates = OPENAI_TOKEN_RATES.get(alias)
    if rates is None:
        return None
    input_rate, read_rate, write_rate, output_rate = rates
    details = usage.get("input_token_details", {})
    cached = details.get("cache_read", 0)
    written = details.get("cache_creation", 0)
    input_tokens = usage["input_tokens"]
    input_cost = (input_tokens - cached - written) * input_rate + cached * read_rate + written * write_rate
    output_cost = usage["output_tokens"] * output_rate
    if input_tokens > 272_000:
        input_cost *= 2
        output_cost *= Decimal("1.5")
    return (input_cost + output_cost) / 1_000_000


class PaidUsageLimit(Exception):
    status_code = 429

    def __init__(self, message, day, *, reason="unknown"):
        super().__init__(message)
        self.reason = reason
        self.work_deferred = day is not None
        self.retry_at = datetime.combine(day + timedelta(days=1), time(), timezone.utc) if day is not None else None


_provider_claim_check = ContextVar("provider_claim_check", default=None)


@contextmanager
def bind_provider_claim_check(check):
    token = _provider_claim_check.set(check)
    try:
        yield
    finally:
        _provider_claim_check.reset(token)


def reserve_call(provider, maximum_cost: Decimal):
    check_worker_stopping()
    workspace = current_workspace_id()
    # Fixture replay, model-regression, and tests/model can call providers without a database.
    if workspace is None:
        return None
    if not maximum_cost.is_finite() or maximum_cost <= 0:
        raise ValueError("A positive provider reservation is required")
    day = datetime.now(timezone.utc).date()
    limit = provider_call_limit(provider)
    with db() as conn:
        # Order paid reservations and block changes on the same workspace row.
        access = conn.execute("""SELECT auth_subject, blocked_at FROM rolewatch_control.workspaces
            WHERE id=%s FOR SHARE""", (workspace,)).fetchone()
        if access["blocked_at"] is not None:
            raise WorkspaceBlocked
        reserved = Decimal(0) if access["auth_subject"] in (LOCAL_SUBJECT, admin_subject()) else maximum_cost
        if limit is not None or reserved:
            conn.execute("SELECT pg_advisory_xact_lock(111919)")
        if check_claim := _provider_claim_check.get():
            check_claim(conn)
        if reserved:
            totals = conn.execute("""SELECT
                    COALESCE(sum(COALESCE(estimated_dollars,0) + unreported_dollars),0) AS spent,
                    COALESCE(sum(reserved_dollars),0) AS held
                FROM rolewatch_control.provider_usage WHERE workspace_id=%s""", (workspace,)).fetchone()
            if totals["spent"] + reserved > LIFETIME_PROVIDER_BUDGET:
                raise PaidUsageLimit(
                    f"This request would exceed your workspace's ${LIFETIME_PROVIDER_BUDGET} lifetime provider budget.",
                    None, reason=LIFETIME_BUDGET_ERROR,
                )
            if totals["spent"] + totals["held"] + reserved > LIFETIME_PROVIDER_BUDGET:
                raise PaidUsageLimit(
                    "Other requests are holding the remaining lifetime provider budget. Try again shortly.",
                    None, reason=LIFETIME_RESERVATION_PENDING,
                )
        if limit is not None:
            usage = conn.execute("""SELECT COALESCE(sum(calls),0) AS total,
                    COALESCE(sum(calls) FILTER (WHERE workspace_id=%s),0) AS workspace_calls,
                    (SELECT count(*) FROM rolewatch_control.workspaces WHERE blocked_at IS NULL) AS workspaces
                FROM rolewatch_control.provider_usage WHERE provider=%s AND day=%s""",
                (workspace, provider, day)).fetchone()
            seats = max(usage["workspaces"], open_signup_cap() or 1)
            anonymous_calls = 0
            if provider == "openai":
                anonymous_calls = conn.execute(
                    "SELECT COALESCE(sum(calls),0) AS total FROM rolewatch_control.onboarding_model_usage WHERE day=%s",
                    (day,),
                ).fetchone()["total"]
            shared_limit_reached = usage["total"] + anonymous_calls >= limit
            if shared_limit_reached or usage["workspace_calls"] >= max(1, limit // seats):
                scope, label = ("shared", "Rolewatch") if shared_limit_reached else ("account", "This workspace")
                raise PaidUsageLimit(
                    f"{label} reached its daily {provider} call limit. Try again after midnight UTC.",
                    day, reason=f"{scope}_{provider}",
                )
        conn.execute("""INSERT INTO rolewatch_control.provider_usage(workspace_id,day,provider,calls,reserved_dollars)
            VALUES (%s,%s,%s,1,%s) ON CONFLICT (workspace_id,day,provider)
            DO UPDATE SET calls=provider_usage.calls+1,
                          reserved_dollars=provider_usage.reserved_dollars+excluded.reserved_dollars""",
                     (workspace, day, provider, reserved))
    return workspace, day, provider, reserved


def record_usage(call, *, input_tokens=0, output_tokens=0, estimated_dollars=None):
    workspace, day, provider, reserved = call
    cost = Decimal(str(estimated_dollars)) if estimated_dollars is not None else None
    if not (reserved or input_tokens or output_tokens) and cost is None:
        return
    # A completed attempt without usage can still be billed at up to its reservation.
    unreported = reserved if cost is None else Decimal(0)
    with db() as conn:
        conn.execute("""UPDATE rolewatch_control.provider_usage SET
            input_tokens=input_tokens+%s, output_tokens=output_tokens+%s,
            reserved_dollars=reserved_dollars-%s,
            unreported_dollars=unreported_dollars+%s,
            estimated_dollars=COALESCE(estimated_dollars+%s, estimated_dollars, %s)
            WHERE workspace_id=%s AND day=%s AND provider=%s""",
            (input_tokens, output_tokens, reserved, unreported, cost, cost, workspace, day, provider))
    if reserved and cost is not None and cost > reserved:
        event("provider_reservation_exceeded", level="warn", provider=provider,
              workspace_id=str(workspace), cost_usd=float(cost))


@lru_cache(maxsize=16)
def structured_model(name, schema, prompt, *, timeout=35, include_raw=False, reasoning_effort=None):
    provider, _, model_name = name.partition(":")
    if provider != "openai" or model_name not in OPENAI_TOKEN_RATES:
        raise ValueError(f"No provider reservation pricing for {name}")
    if len(json.dumps(schema.model_json_schema()).encode()) > OPENAI_SCHEMA_BYTE_LIMIT:
        raise ValueError("The structured output schema exceeds the provider reservation allowance")
    options = {} if reasoning_effort is None else {"reasoning_effort": reasoning_effort}
    key = "rolewatch-" + sha256(prompt.encode()).hexdigest()[:24]
    # The worker owns retries so each provider attempt goes through the call ledger.
    model = init_chat_model(name, timeout=timeout, max_retries=0, **options)
    response_options = {"include_raw": include_raw, "prompt_cache_key": key}
    # Bind request options at the chat model, before the raw response wrapper.
    budgeted = model.with_structured_output(
        schema, max_completion_tokens=OPENAI_OUTPUT_TOKEN_LIMIT, service_tier="default", **response_options,
    )
    return model.with_structured_output(schema, **response_options).configurable_alternatives(
        ConfigurableField(id="rolewatch_openai_request"), budgeted=budgeted,
    ).with_config(metadata={"rolewatch_openai_model": model_name})


def invoke_openai(model, prompt: str, payload: str | dict):
    content = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    messages = [("system", prompt), ("human", content)]
    # Text tokenizers cannot emit more body tokens than UTF-8 bytes. Allow for the schema and message framing.
    input_bound = len(prompt.encode()) + len(content.encode()) + 2 * OPENAI_SCHEMA_BYTE_LIMIT
    upper_usage = {"input_tokens": input_bound, "output_tokens": OPENAI_OUTPUT_TOKEN_LIMIT,
                   "total_tokens": input_bound + OPENAI_OUTPUT_TOKEN_LIMIT,
                   "input_token_details": {"cache_creation": input_bound}}
    config = getattr(model, "config", None) or {}
    model_name = config.get("metadata", {}).get("rolewatch_openai_model")
    priced_models = (model_name,) if model_name in OPENAI_TOKEN_RATES else OPENAI_TOKEN_RATES
    call = reserve_call("openai", max(_openai_cost(name, upper_usage) for name in priced_models))
    usage = UsageMetadataCallbackHandler() if call is not None else None
    try:
        if usage is None:
            return model.invoke(messages)
        config = {"callbacks": [usage]}
        if call[3]:
            config["configurable"] = {"rolewatch_openai_request": "budgeted"}
        return model.invoke(messages, config=config)
    except ContentFilterFinishReasonError as error:
        # The SDK can raise before LangChain has a response or runs its usage callback.
        filtered_usage: UsageMetadata | None = None
        if error.completion is not None and (tokens := error.completion.usage) is not None:
            filtered_usage = {"input_tokens": tokens.prompt_tokens, "output_tokens": tokens.completion_tokens,
                              "total_tokens": tokens.total_tokens}
            if details := tokens.prompt_tokens_details:
                filtered_usage["input_token_details"] = {"cache_read": details.cached_tokens or 0,
                                                         "cache_creation": details.cache_write_tokens or 0}
            if usage is not None and not usage.usage_metadata:
                usage.usage_metadata[error.completion.model or ""] = filtered_usage
        raise ModelRefusalError(raw_message=AIMessage(content="", usage_metadata=filtered_usage)) from None
    finally:
        if usage is not None:
            reported = usage.usage_metadata.values()
            input_tokens = sum(item["input_tokens"] for item in reported)
            output_tokens = sum(item["output_tokens"] for item in reported)
            details = [(kind, count) for item in reported for kind, count in item.get("input_token_details", {}).items()]
            estimates = [cost for name, tokens in usage.usage_metadata.items()
                         if (cost := _openai_cost(name, tokens)) is not None]
            estimated_dollars = sum(estimates) if estimates and len(estimates) == len(reported) else None
            record_usage(call, input_tokens=input_tokens, output_tokens=output_tokens, estimated_dollars=estimated_dollars)
            if reported:
                event("openai_input_usage", provider="openai", workspace_id=str(call[0]), input_tokens=input_tokens,
                      output_tokens=output_tokens,
                      cost_usd=float(estimated_dollars) if estimated_dollars is not None else None,
                      cache_read_tokens=sum(count for kind, count in details if kind.endswith("cache_read")),
                      cache_write_tokens=sum(count for kind, count in details if kind.endswith("cache_creation")))
