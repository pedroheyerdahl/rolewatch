"""Reserve shared daily provider capacity and record reported usage per workspace."""
from datetime import datetime, time, timedelta, timezone

from langchain_core.callbacks import UsageMetadataCallbackHandler

from .config import provider_call_limit


class PaidUsageLimit(Exception):
    status_code = 429

    def __init__(self, provider, day):
        super().__init__(f"Rolewatch reached its daily {provider} call limit. Try again after midnight UTC.")
        self.retry_at = datetime.combine(day + timedelta(days=1), time(), timezone.utc)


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
            used = conn.execute("""SELECT COALESCE(sum(calls),0) AS total FROM rolewatch_control.provider_usage
                WHERE provider=%s AND day=%s""", (provider, day)).fetchone()["total"]
            if used >= limit:
                raise PaidUsageLimit(provider, day)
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


def invoke_openai(model, messages):
    call = reserve_call("openai")
    if call is None:
        return model.invoke(messages)
    usage = UsageMetadataCallbackHandler()
    try:
        return model.invoke(messages, config={"callbacks": [usage]})
    finally:
        if usage.usage_metadata:
            reported = usage.usage_metadata.values()
            record_usage(call,
                         input_tokens=sum(item["input_tokens"] for item in reported),
                         output_tokens=sum(item["output_tokens"] for item in reported))
