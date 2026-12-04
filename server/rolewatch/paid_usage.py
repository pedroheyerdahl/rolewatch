"""Reserve shared daily provider capacity and record reported usage per workspace."""
import json
from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
from hashlib import sha256

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.exceptions import ModelRefusalError
from langchain_core.messages import AIMessage
from openai import ContentFilterFinishReasonError

from .config import open_signup_cap, provider_call_limit
from .telemetry import event


class PaidUsageLimit(Exception):
    status_code = 429
    work_deferred = True

    def __init__(self, provider, day, *, workspace_share=False):
        super().__init__(self.message_for(provider, workspace_share=workspace_share))
        self.retry_at = datetime.combine(day + timedelta(days=1), time(), timezone.utc)

    @staticmethod
    def message_for(provider, *, workspace_share=False):
        scope = "This workspace" if workspace_share else "Rolewatch"
        return f"{scope} reached its daily {provider} call limit. Try again after midnight UTC."


def reserve_call(provider):
    # The store imports the web posting reader, which also makes metered calls.
    from .store import WorkspaceBlocked, current_workspace_id, db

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
            if usage["total"] >= limit:
                raise PaidUsageLimit(provider, day)
            seats = max(usage["workspaces"], open_signup_cap() or 1)
            if usage["workspace_calls"] >= max(1, limit // seats):
                raise PaidUsageLimit(provider, day, workspace_share=True)
        conn.execute("""INSERT INTO rolewatch_control.provider_usage(workspace_id,day,provider,calls)
            VALUES (%s,%s,%s,1) ON CONFLICT (workspace_id,day,provider)
            DO UPDATE SET calls=provider_usage.calls+1""", (workspace, day, provider))
    return workspace, day, provider


def record_usage(call, *, input_tokens=0, output_tokens=0, estimated_dollars=None):
    from .store import db

    with db() as conn:
        conn.execute("""UPDATE rolewatch_control.provider_usage SET
            input_tokens=input_tokens+%s, output_tokens=output_tokens+%s,
            estimated_dollars=COALESCE(estimated_dollars+%s, estimated_dollars, %s)
            WHERE workspace_id=%s AND day=%s AND provider=%s""",
            (input_tokens, output_tokens, estimated_dollars, estimated_dollars, *call))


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
    filtered_usage = None
    try:
        if usage is None:
            return model.invoke(messages)
        return model.invoke(messages, config={"callbacks": [usage]})
    except ContentFilterFinishReasonError as error:
        # The SDK can raise before LangChain has a response or runs its usage callback.
        if error.completion is not None and (tokens := error.completion.usage) is not None:
            filtered_usage = {"input_tokens": tokens.prompt_tokens, "output_tokens": tokens.completion_tokens,
                              "total_tokens": tokens.total_tokens}
            if details := tokens.prompt_tokens_details:
                filtered_usage["input_token_details"] = {"cache_read": details.cached_tokens or 0,
                                                         "cache_creation": details.cache_write_tokens or 0}
        raise ModelRefusalError(raw_message=AIMessage(content="", usage_metadata=filtered_usage)) from None
    finally:
        if usage is not None:
            reported = usage.usage_metadata.values() or ((filtered_usage,) if filtered_usage else ())
            if reported:
                input_tokens = sum(item["input_tokens"] for item in reported)
                details = [(kind, count) for item in reported for kind, count in item.get("input_token_details", {}).items()]
                record_usage(call, input_tokens=input_tokens,
                             output_tokens=sum(item["output_tokens"] for item in reported))
                event("openai_input_usage", provider="openai", workspace_id=str(call[0]), input_tokens=input_tokens,
                      cache_read_tokens=sum(count for kind, count in details if kind.endswith("cache_read")),
                      cache_write_tokens=sum(count for kind, count in details if kind.endswith("cache_creation")))
