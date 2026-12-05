"""Reserve shared daily provider capacity and record reported usage per workspace."""
import json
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
from openai import ContentFilterFinishReasonError
from psycopg import sql

from .config import open_signup_cap, provider_call_limit
from .store import WorkspaceBlocked, current_workspace_id, db
from .telemetry import event

SCREENING_LIMIT_MESSAGE = "Daily screening limit reached. Screening resumes at 00:00 UTC."
ACCOUNT_SCREENING = "account_screening"
RUN_RECHECKS = "run_rechecks"

# Older workers stored display messages on queued assessments.
LEGACY_SCREENING_LIMITS = {
    SCREENING_LIMIT_MESSAGE: ACCOUNT_SCREENING,
    "This workspace reached its daily openai call limit. Try again after midnight UTC.": "account_openai",
    "Rolewatch reached its daily openai call limit. Try again after midnight UTC.": "shared_openai",
}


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
    work_deferred = True

    def __init__(self, message, day, *, reason="unknown"):
        super().__init__(message)
        self.reason = reason
        self.retry_at = datetime.combine(day + timedelta(days=1), time(), timezone.utc)


def reserve_call(provider):
    workspace = current_workspace_id()
    if workspace is None:
        return None
    day = datetime.now(timezone.utc).date()
    limit = provider_call_limit(provider)
    with db() as conn:
        # Order paid reservations and block changes on the same workspace row.
        access = conn.execute("""SELECT blocked_at FROM rolewatch_control.workspaces
            WHERE id=%s FOR SHARE""", (workspace,)).fetchone()
        if access["blocked_at"] is not None:
            raise WorkspaceBlocked
        if limit is not None:
            conn.execute("SELECT pg_advisory_xact_lock(111919)")
            usage = conn.execute("""SELECT COALESCE(sum(calls),0) AS total,
                    COALESCE(sum(calls) FILTER (WHERE workspace_id=%s),0) AS workspace_calls,
                    (SELECT count(*) FROM rolewatch_control.workspaces) AS workspaces
                FROM rolewatch_control.provider_usage WHERE provider=%s AND day=%s""",
                (workspace, provider, day)).fetchone()
            seats = max(usage["workspaces"], open_signup_cap() or 1)
            shared_limit_reached = usage["total"] >= limit
            if shared_limit_reached or usage["workspace_calls"] >= max(1, limit // seats):
                scope, label = ("shared", "Rolewatch") if shared_limit_reached else ("account", "This workspace")
                raise PaidUsageLimit(
                    f"{label} reached its daily {provider} call limit. Try again after midnight UTC.",
                    day, reason=f"{scope}_{provider}",
                )
        conn.execute("""INSERT INTO rolewatch_control.provider_usage(workspace_id,day,provider,calls)
            VALUES (%s,%s,%s,1) ON CONFLICT (workspace_id,day,provider)
            DO UPDATE SET calls=provider_usage.calls+1""", (workspace, day, provider))
    return workspace, day, provider


def record_usage(call, *, input_tokens=0, output_tokens=0, estimated_dollars=None):
    workspace, day, provider = call
    # Older APIs sum estimated_dollars across providers to report Exa spend.
    cost_column = sql.Identifier("openai_estimated_dollars" if provider == "openai" else "estimated_dollars")
    with db() as conn:
        conn.execute(sql.SQL("""UPDATE rolewatch_control.provider_usage SET
            input_tokens=input_tokens+%s, output_tokens=output_tokens+%s,
            {cost}=COALESCE({cost}+%s, {cost}, %s)
            WHERE workspace_id=%s AND day=%s AND provider=%s""").format(cost=cost_column),
            (input_tokens, output_tokens, estimated_dollars, estimated_dollars, workspace, day, provider))


@lru_cache(maxsize=16)
def structured_model(name, schema, prompt, *, timeout=35, include_raw=False, reasoning_effort=None):
    options = {} if reasoning_effort is None else {"reasoning_effort": reasoning_effort}
    key = "rolewatch-" + sha256(prompt.encode()).hexdigest()[:24]
    # The worker owns retries so each provider attempt goes through the call ledger.
    return init_chat_model(name, timeout=timeout, max_retries=0, **options).with_structured_output(
        schema, include_raw=include_raw, prompt_cache_key=key,
    )


def invoke_openai(model, prompt: str, payload: str | dict):
    content = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    messages = [("system", prompt), ("human", content)]
    call = reserve_call("openai")
    usage = UsageMetadataCallbackHandler() if call is not None else None
    try:
        if usage is None:
            return model.invoke(messages)
        return model.invoke(messages, config={"callbacks": [usage]})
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
        if usage is not None and usage.usage_metadata:
            reported = usage.usage_metadata.values()
            input_tokens = sum(item["input_tokens"] for item in reported)
            output_tokens = sum(item["output_tokens"] for item in reported)
            details = [(kind, count) for item in reported for kind, count in item.get("input_token_details", {}).items()]
            estimates = [cost for name, tokens in usage.usage_metadata.items()
                         if (cost := _openai_cost(name, tokens)) is not None]
            estimated_dollars = sum(estimates) if estimates else None
            record_usage(call, input_tokens=input_tokens, output_tokens=output_tokens, estimated_dollars=estimated_dollars)
            event("openai_input_usage", provider="openai", workspace_id=str(call[0]), input_tokens=input_tokens,
                  output_tokens=output_tokens, cost_usd=float(estimated_dollars) if estimated_dollars is not None else None,
                  cache_read_tokens=sum(count for kind, count in details if kind.endswith("cache_read")),
                  cache_write_tokens=sum(count for kind, count in details if kind.endswith("cache_creation")))
