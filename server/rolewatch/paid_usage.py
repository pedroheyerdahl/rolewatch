"""Reserve provider capacity and record reported usage per workspace."""
import base64
import json
import re
from array import array
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, UTC
from decimal import Decimal
from functools import cached_property, lru_cache
from hashlib import sha256
from time import monotonic

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.exceptions import ModelRefusalError
from langchain_core.messages import AIMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.runnables import ConfigurableField
from langchain_openai.chat_models.base import OpenAIRefusalError
from openai import APIStatusError, ContentFilterFinishReasonError, LengthFinishReasonError, OpenAI
from openai.types.chat import ChatCompletion
from pydantic import BaseModel, ValidationError

from . import ai_route
from .config import (INDEX_SUBJECT, INDEX_WORKSPACE_ID, LOCAL_SUBJECT, admin_subject, daily_ceilings, provider_call_limit,
                     replay_providers)
from .store import WorkspaceBlocked, bind_workspace, check_worker_stopping, current_workspace_id, db, workspace_blocked
from .telemetry import MONTHLY_BUDGET_ERROR, OPENAI_QUOTA_ERROR, classify_failure, event

# Index work names its paid calls for the daily spend report, and some cap them too: (name, dollars or None), set by
# daily_budget.
_daily_budget = ContextVar("daily_budget", default=None)
# The observer receives (provider, step, request, maximum_cost, live_call).
# live_call returns a JSON-ready reply; replay can return that reply without calling it.
provider_observer = ContextVar("provider_observer", default=None)
# Work nobody waits on, such as a scheduled refresh, runs its model calls on the Flex tier.
_background_work = ContextVar("background_work", default=False)
# A re-check replayed from saved answers refuses every paid call, set by saved_answers_only.
_saved_answers_only = ContextVar("saved_answers_only", default=False)

# Each account's provider spend per calendar month (UTC). Reads saved for every account are billed to the index.
MONTHLY_PROVIDER_BUDGET = Decimal("2.00")
# The monthly budget replaced a lifetime one mid-month, after per-user discovery had already spent most accounts' first
# $2 of December. Spend counts from this day; once January starts it changes nothing and can go.
MONTHLY_BUDGET_SINCE = date(2026, 12, 11)
MONTHLY_RESERVATION_PENDING = "account_monthly_pending"
SHARED_READS_BUDGET = "shared_reads"
GUEST_PREVIEW_BUDGET = "guest_preview"
# Index calls made for someone waiting: a user's screening or a visitor's preview. Every other index call is background.
FOREGROUND_BUDGETS = (SHARED_READS_BUDGET, GUEST_PREVIEW_BUDGET)
# Reasons a ceiling stopped every account's calls, not one account's.
INFERENCE_CEILING = "shared_inference"
BACKGROUND_CEILING = "shared_background"
OPENAI_OUTPUT_TOKEN_LIMIT = 16_384
OPENAI_SCHEMA_BYTE_LIMIT = 16_384
# Batch and Flex bill half the standard rates.
OPENAI_BATCH_RATE = Decimal("0.5")
# Flex queues a request until capacity frees, so it waits longer than a standard call.
FLEX_TIMEOUT = 300

# Standard USD per million tokens (input, cache read, 30-minute cache write, output).
# https://developers.openai.com/api/docs/pricing
OPENAI_TOKEN_RATES = {
    "gpt-6-luna": (Decimal("0.10"), Decimal("0.01"), Decimal("0.125"), Decimal("0.50")),
}
# Standard USD per million input tokens.
EMBEDDING_TOKEN_RATES = {"text-embedding-3-small": Decimal("0.02")}
EMBEDDING_TIMEOUT = 60


@contextmanager
def replay_provider_calls(observer, *, providers):
    """Enable the recorded providers at workflow gates and disable live dispatch."""
    replay_token = replay_providers.set(frozenset(providers))
    observer_token = provider_observer.set(observer)
    try:
        yield
    finally:
        provider_observer.reset(observer_token)
        replay_providers.reset(replay_token)


def observe_provider_call(provider, step, request, maximum_cost, invoke):
    context = copy_context()

    def live_call():
        if context.get(replay_providers) is not None:
            raise RuntimeError(f"Live {provider} calls are disabled during replay")
        if maximum_cost is None:
            raise ValueError(f"No provider reservation pricing for {request['model']}")
        return context.run(invoke)

    return provider_observer.get()(provider, step, request, maximum_cost, live_call)


def log_openai_usage(step, input_tokens, output_tokens, dollars, tier, route, *, cache_read, cache_write):
    """One cost event per OpenAI-model call, so spend can be summed by step, route and tier."""
    event("openai_input_usage", provider="openai", ai_route=route, step=step,
          workspace_id=str(current_workspace_id()), input_tokens=input_tokens, output_tokens=output_tokens,
          cost_usd=float(dollars) if dollars is not None else None, service_tier=tier,
          cache_read_tokens=cache_read, cache_write_tokens=cache_write)


def _gateway_billed(tokens):
    """The AI Gateway bills a chat call's uncached input at the cache-write rate, and LangChain drops the count it
    reports (cache_creation_input_tokens), so charge the input that was not read from the cache at that rate."""
    details = tokens.get("input_token_details", {})
    if any(kind.endswith("cache_creation") for kind in details):
        return tokens
    cached = sum(count or 0 for kind, count in details.items() if kind.endswith("cache_read"))
    return {**tokens, "input_token_details": {**details, "cache_creation": tokens["input_tokens"] - cached}}


def _openai_cost(model_name: str, usage: UsageMetadata, *, discounted=False) -> Decimal | None:
    """Price usage at the model's rates, halved for Batch and Flex. LangChain names Flex usage details with a flex_
    prefix and a flex count, so Flex usage it reports is discounted without being told."""
    alias = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model_name.removeprefix("openai/"))
    rates = OPENAI_TOKEN_RATES.get(alias)
    if rates is None:
        return None
    input_rate, read_rate, write_rate, output_rate = rates
    details = usage.get("input_token_details", {})
    cached = sum(count or 0 for kind, count in details.items() if kind.endswith("cache_read"))
    written = sum(count or 0 for kind, count in details.items() if kind.endswith("cache_creation"))
    input_tokens = usage["input_tokens"]
    input_cost = (input_tokens - cached - written) * input_rate + cached * read_rate + written * write_rate
    output_cost = usage["output_tokens"] * output_rate
    if input_tokens > 272_000:
        input_cost *= 2
        output_cost *= Decimal("1.5")
    cost = (input_cost + output_cost) / 1_000_000
    return cost * OPENAI_BATCH_RATE if discounted or "flex" in details else cost


class PaidCallNeeded(Exception):
    """Work inside `saved_answers_only` needed a read or reply that nobody saved, so it must run with paid calls."""
    work_deferred = True


class PaidUsageLimit(Exception):
    status_code = 429

    def __init__(self, message, day, *, reason="unknown", resumes=None):
        """`day` is the UTC day whose limit was reached, so the work waits for the next one, or for `resumes` when
        the limit lasts longer."""
        super().__init__(message)
        self.reason = reason
        # Every limit reached is a stop, except a wait for reservations still in flight.
        if reason != MONTHLY_RESERVATION_PENDING:
            workspace = current_workspace_id()
            event("paid_limit_reached", level="warn", reason=reason, workspace_id=workspace and str(workspace))
        self.work_deferred = day is not None
        self.retry_at = resumes or (datetime.combine(day + timedelta(days=1), time(), UTC) if day is not None else None)


_provider_claim_check = ContextVar("provider_claim_check", default=None)


@contextmanager
def daily_budget(name, dollars: Decimal | None = None):
    """Count each paid call inside under `name` in the bound workspace's spend for the UTC day, at its worst-case cost
    until it settles. With `dollars`, a call that would take the name's reserved and spent dollars past them raises
    PaidUsageLimit. Without, the inference ceilings alone bound it."""
    token = _daily_budget.set((name, dollars))
    try:
        yield
    finally:
        _daily_budget.reset(token)


@contextmanager
def saved_answers_only(enabled=True):
    """Refuse every paid call inside: the first one raises PaidCallNeeded instead of reserving or calling."""
    token = _saved_answers_only.set(enabled)
    try:
        yield
    finally:
        _saved_answers_only.reset(token)


@contextmanager
def background_work(enabled=True):
    """Run the model calls inside on the Flex tier, unless a person waits on them."""
    token = _background_work.set(enabled)
    try:
        yield
    finally:
        _background_work.reset(token)


def _index_background(workspace, budget):
    """Index work that no person waits on: everything but the reads paid for screening and guest previews."""
    return workspace == INDEX_WORKSPACE_ID and (budget is None or budget[0] not in FOREGROUND_BUDGETS)


def flex_tier() -> bool:
    """Whether the next OpenAI call goes to the Flex tier: background work on either route, outside replay."""
    if provider_observer.get() is not None:
        return False
    return _background_work.get() or _index_background(current_workspace_id(), _daily_budget.get())


def flex_unavailable(error, step) -> bool:
    """Flex refuses a request it has no capacity for with an unbilled 429, and a model without Flex with a 400. The
    call then runs at the standard price, so each refusal is logged."""
    unavailable = error.status_code in (400, 429) and classify_failure(error) != OPENAI_QUOTA_ERROR
    if unavailable:
        event("flex_unavailable", level="warn", provider="openai", step=step, status=error.status_code)
    return unavailable


@contextmanager
def bind_provider_claim_check(check):
    token = _provider_claim_check.set(check)
    try:
        yield
    finally:
        _provider_claim_check.reset(token)


@contextmanager
def shared_read():
    """Bill the paid calls inside to the index, counted as shared reads: they read a posting once for every account, so
    no account's own budget pays for them. The account's claim is checked once before the read."""
    if current_workspace_id() is None:
        yield
        return
    # Guest previews already run as the index and have no worker claim.
    if _provider_claim_check.get() is not None:
        check_provider_access()
    with (bind_workspace(INDEX_WORKSPACE_ID), bind_provider_claim_check(None),
          daily_budget(SHARED_READS_BUDGET)):
        yield


def check_provider_access():
    """Check access before an unbilled read or a switch to the shared index budget."""
    check_worker_stopping()
    if current_workspace_id() is not None:
        with db() as conn:
            if workspace_blocked(conn, lock=True):
                raise WorkspaceBlocked
            if check_claim := _provider_claim_check.get():
                check_claim(conn)


def refuse_during_replay(provider, step=None):
    """A replay decides from saved answers only, so it makes no provider request, free ones included."""
    if _saved_answers_only.get():
        raise PaidCallNeeded(step or provider)


def remaining_daily(conn, workspace, day, name, dollars):
    """Uncommitted dollars under a named daily limit, including holds still in flight."""
    row = conn.execute("""SELECT reserved_dollars + spent_dollars AS dollars
        FROM rolewatch_control.daily_budgets WHERE workspace_id=%s AND day=%s AND budget=%s""",
        (workspace, day, name)).fetchone()
    return dollars - (row["dollars"] if row else 0)


def reserve_call(provider, maximum_cost: Decimal, *, count=1, conn=None):  # noqa: C901
    refuse_during_replay(provider)
    check_worker_stopping()
    workspace = current_workspace_id()
    # Fixture replay, model-regression, and tests/model can call providers without a database.
    if workspace is None:
        return None
    if count < 1 or not maximum_cost.is_finite() or maximum_cost <= 0:
        raise ValueError("A positive provider reservation is required")
    day = datetime.now(UTC).date()
    if provider in ("openai", "embedding") and (paused := ai_route.paused_seconds()):
        raise PaidUsageLimit("OpenAI has no credit, so model calls wait for it to return.", day,
                             reason=OPENAI_QUOTA_ERROR, resumes=datetime.now(UTC) + timedelta(seconds=paused))
    limit = provider_call_limit(provider)
    budget = _daily_budget.get()
    background = _index_background(workspace, budget)
    total_ceiling, background_ceiling = daily_ceilings(day)
    with (db() if conn is None else nullcontext(conn)) as conn:
        # Order paid reservations and block changes on the same workspace row.
        access = conn.execute("""SELECT auth_subject, blocked_at FROM rolewatch_control.workspaces
            WHERE id=%s FOR SHARE""", (workspace,)).fetchone()
        if access["blocked_at"] is not None:
            raise WorkspaceBlocked
        # Every call holds its worst case in the provider ledger until it settles, so a failed call without usage is
        # still counted, and the ceilings see calls in flight.
        conn.execute("SELECT pg_advisory_xact_lock(111919)")
        if check_claim := _provider_claim_check.get():
            check_claim(conn)
        # The monthly budget is per user.
        if access["auth_subject"] not in (LOCAL_SUBJECT, admin_subject(), INDEX_SUBJECT):
            month = day.replace(day=1)
            since = max(month, MONTHLY_BUDGET_SINCE)
            totals = conn.execute("""SELECT
                    COALESCE(sum(COALESCE(estimated_dollars,0) + unreported_dollars),0) AS spent,
                    COALESCE(sum(reserved_dollars),0) AS held
                FROM rolewatch_control.provider_usage WHERE workspace_id=%s AND day>=%s""", (workspace, since)).fetchone()
            if totals["spent"] + maximum_cost > MONTHLY_PROVIDER_BUDGET:
                next_month = (month + timedelta(days=32)).replace(day=1)
                raise PaidUsageLimit(
                    f"This request would exceed your workspace's ${MONTHLY_PROVIDER_BUDGET} monthly provider budget. "
                    "It resumes on the 1st (UTC).",
                    day, reason=MONTHLY_BUDGET_ERROR, resumes=datetime.combine(next_month, time(), UTC),
                )
            if totals["spent"] + totals["held"] + maximum_cost > MONTHLY_PROVIDER_BUDGET:
                raise PaidUsageLimit(
                    "Other requests are holding the remaining monthly provider budget. Try again shortly.",
                    None, reason=MONTHLY_RESERVATION_PENDING,
                )
        # Every account's calls and the index's share the ceiling. Background calls stop at their share, so the
        # screening people wait on keeps the rest.
        total, background_total = spend_today(conn, day)
        if total + maximum_cost > total_ceiling:
            raise PaidUsageLimit("Rolewatch reached its daily AI spending limit. It resumes after midnight UTC.",
                                 day, reason=INFERENCE_CEILING)
        if background and background_total + maximum_cost > background_ceiling:
            raise PaidUsageLimit("Index work reached its share of the daily AI spending limit. It resumes after "
                                 "midnight UTC.", day, reason=BACKGROUND_CEILING)
        if limit is not None and conn.execute("""SELECT COALESCE(sum(calls),0) AS calls FROM rolewatch_control.provider_usage
                WHERE day=%s AND provider=%s""", (day, provider)).fetchone()["calls"] + count > limit:
            raise PaidUsageLimit(f"Rolewatch reached its daily {provider} call limit. Try again after midnight UTC.",
                                 day, reason=f"shared_{provider}")
        if budget is not None:
            name, dollars = budget
            if dollars is not None and maximum_cost > remaining_daily(conn, workspace, day, name, dollars):
                raise PaidUsageLimit(f"The daily {name} budget of ${dollars} is spent. It resumes after midnight UTC.",
                                     day, reason=f"budget_{name}")
            conn.execute("""INSERT INTO rolewatch_control.daily_budgets(workspace_id,day,budget,reserved_dollars)
                VALUES (%s,%s,%s,%s) ON CONFLICT (workspace_id,day,budget)
                DO UPDATE SET reserved_dollars=daily_budgets.reserved_dollars+excluded.reserved_dollars""",
                         (workspace, day, name, maximum_cost))
        conn.execute("""INSERT INTO rolewatch_control.provider_usage(workspace_id,day,provider,calls,reserved_dollars)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT (workspace_id,day,provider)
            DO UPDATE SET calls=provider_usage.calls+excluded.calls,
                          reserved_dollars=provider_usage.reserved_dollars+excluded.reserved_dollars""",
                     (workspace, day, provider, count, maximum_cost))
    return workspace, day, provider, maximum_cost, budget and (budget[0], maximum_cost)


def spend_today(conn, day):
    """The UTC day's (total, background) dollars, settled or held. Background is the index's whole ledger less the reads
    it pays for people waiting on them. The connection must see the index's own budget rows."""
    row = conn.execute("""SELECT
            (SELECT COALESCE(sum(COALESCE(estimated_dollars,0)+unreported_dollars+reserved_dollars),0)
             FROM rolewatch_control.provider_usage WHERE day=%(day)s) AS total,
            (SELECT COALESCE(sum(COALESCE(estimated_dollars,0)+unreported_dollars+reserved_dollars),0)
             FROM rolewatch_control.provider_usage WHERE workspace_id=%(index)s AND day=%(day)s)
          - (SELECT COALESCE(sum(reserved_dollars+spent_dollars),0) FROM rolewatch_control.daily_budgets
             WHERE workspace_id=%(index)s AND day=%(day)s AND budget=ANY(%(foreground)s)) AS background""",
                       {"index": INDEX_WORKSPACE_ID, "day": day, "foreground": list(FOREGROUND_BUDGETS)}).fetchone()
    return row["total"], row["background"]


def remaining_background(conn):
    """A sizing snapshot of the background dollars left today. The reservation rechecks the ceilings under the lock."""
    day = datetime.now(UTC).date()
    total_ceiling, background_ceiling = daily_ceilings(day)
    total, background = spend_today(conn, day)
    return max(Decimal(0), min(background_ceiling - background, total_ceiling - total))


def openai_batch_cost(model, input_tokens, output_tokens, *, cached=0, written=0):
    usage = {"input_tokens": input_tokens, "output_tokens": output_tokens,
             "input_token_details": {"cache_read": cached, "cache_creation": written}}
    cost = _openai_cost(model, usage)
    return cost * OPENAI_BATCH_RATE if cost is not None else None


def record_usage(call, *, input_tokens=0, output_tokens=0, estimated_dollars=None, conn=None):
    workspace, day, provider, reserved, budget_hold = call
    cost = Decimal(str(estimated_dollars)) if estimated_dollars is not None else None
    # A completed attempt without usage can still be billed at up to its reservation, so it counts at its worst case.
    unreported = reserved if cost is None else Decimal(0)
    if unreported:
        event("provider_usage_unpriced", level="warn", provider=provider, workspace_id=str(workspace),
              hold_usd=float(unreported))
    with (db() if conn is None else nullcontext(conn)) as conn:
        if budget_hold:
            name, held = budget_hold
            conn.execute("""UPDATE rolewatch_control.daily_budgets
                SET reserved_dollars=reserved_dollars-%s, spent_dollars=spent_dollars+%s
                WHERE workspace_id=%s AND day=%s AND budget=%s""",
                         (held, held if cost is None else cost, workspace, day, name))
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


def provider_reply(parsed, started, *, input_tokens=None, output_tokens=None, dollars=None, parsing_error=None):
    return {"parsed": parsed, "input_tokens": input_tokens, "output_tokens": output_tokens,
            "dollars": float(dollars) if dollars is not None else None,
            "latency_ms": (monotonic() - started) * 1_000, "parsing_error": parsing_error}


@dataclass(frozen=True)
class _StructuredOpenAI:
    name: str
    schema: type[BaseModel]
    prompt: str
    timeout: int
    include_raw: bool
    reasoning_effort: str | None
    output_token_limit: int

    @property
    def budgeted_options(self):
        return self._tier_options("default")

    def _tier_options(self, tier):
        return {"max_completion_tokens": self.output_token_limit, "service_tier": tier}

    @cached_property
    def runnable(self):
        return self._build({})

    @cached_property
    def gateway_runnable(self):
        return self._build(ai_route.gateway_options(), flex_options=ai_route.FLEX_GATEWAY_REQUEST)

    def _build(self, route, *, flex_options=None):
        options = {} if self.reasoning_effort is None else {"reasoning_effort": self.reasoning_effort}
        if self.output_token_limit != OPENAI_OUTPUT_TOKEN_LIMIT:
            options["max_completion_tokens"] = self.output_token_limit
        key = "rolewatch-" + sha256(self.prompt.encode()).hexdigest()[:24]
        # The worker owns retries so each provider attempt goes through the call ledger.
        model = init_chat_model(self.name, timeout=self.timeout, max_retries=0, **options, **route)
        response_options = {"include_raw": self.include_raw, "prompt_cache_key": key}
        # Bind request options at the chat model, before the raw response wrapper.
        budgeted = model.with_structured_output(self.schema, **self.budgeted_options, **response_options)
        flex = init_chat_model(
            self.name, timeout=FLEX_TIMEOUT, max_retries=0, **options, **route, **(flex_options or {}),
        ).with_structured_output(self.schema, **self._tier_options("flex"), **response_options)
        return model.with_structured_output(self.schema, **response_options).configurable_alternatives(
            ConfigurableField(id="rolewatch_openai_request"), budgeted=budgeted, budgeted_flex=flex,
        )

    def invoke(self, *args, **kwargs):
        return ai_route.run(lambda: (self.gateway_runnable if ai_route.via_gateway() else self.runnable).invoke(*args, **kwargs))


@lru_cache
def _serialized_schema(schema):
    return json.dumps(schema.model_json_schema())


@lru_cache(maxsize=16)
def structured_model(name, schema, prompt, *, timeout=35, include_raw=False, reasoning_effort=None,
                     output_token_limit=None):
    provider, _, model_name = name.partition(":")
    if provider != "openai" or model_name not in OPENAI_TOKEN_RATES:
        raise ValueError(f"No provider reservation pricing for {name}")
    if len(_serialized_schema(schema).encode()) > OPENAI_SCHEMA_BYTE_LIMIT:
        raise ValueError("The structured output schema exceeds the provider reservation allowance")
    model = _StructuredOpenAI(name, schema, prompt, timeout, include_raw, reasoning_effort,
                              output_token_limit or OPENAI_OUTPUT_TOKEN_LIMIT)
    if provider_observer.get() is None:
        # Preserve normal model initialization. An offline replay does not need an SDK client or key.
        _ = model.runnable
    return model


def _encode_openai_error(error):
    if error is None:
        return None
    data = {"type": type(error).__name__, "message": str(error)}
    if isinstance(error, ValidationError):
        # Pydantic formats some validation errors differently for JSON input.
        _, (title, _, input_type, hide_input) = error.__reduce__()
        data.update(title=title, errors=json.loads(error.json(include_url=False)),
                    input_type=input_type, hide_input=hide_input)
    elif isinstance(error, json.JSONDecodeError):
        data.update(message=error.msg, doc=error.doc, pos=error.pos)
    elif isinstance(error, LengthFinishReasonError):
        data["completion"] = error.completion.model_dump(mode="json")
    return data


def _decode_openai_error(data, raw):
    if data is None:
        return None
    kind, message = data["type"], data["message"]
    if kind == "ValidationError":
        return ValidationError.from_exception_data(
            data["title"], data["errors"], input_type=data["input_type"], hide_input=data["hide_input"],
        )
    if kind == "JSONDecodeError":
        return json.JSONDecodeError(message, data["doc"], data["pos"])
    if kind == "LengthFinishReasonError":
        return LengthFinishReasonError(completion=ChatCompletion.model_validate(data["completion"]))
    if kind == "OpenAIRefusalError":
        return OpenAIRefusalError(message, raw_message=raw)
    if kind == "ModelRefusalError":
        return ModelRefusalError(message, raw_message=raw)
    if kind == "ValueError":
        return ValueError(message)
    if kind == "TypeError":
        return TypeError(message)
    raise ValueError(f"Unknown recorded OpenAI parsing error: {kind}")


def completion_usage(completion) -> UsageMetadata | None:
    if completion is None or (tokens := completion.usage) is None:
        return None
    usage: UsageMetadata = {"input_tokens": tokens.prompt_tokens, "output_tokens": tokens.completion_tokens,
                            "total_tokens": tokens.total_tokens}
    if details := tokens.prompt_tokens_details:
        usage["input_token_details"] = {"cache_read": details.cached_tokens or 0,
                                        "cache_creation": details.cache_write_tokens or 0}
    return usage


def invoke_openai(model, prompt: str, payload: str | dict, *, step, context: dict | None = None):  # noqa: C901
    """`context` is input that many calls share, such as one account's profile. It goes in its own instruction message
    before the payload, where the provider's cache ends a prefix, so calls that share it read it from the cache."""
    content = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    shared = json.dumps(context, ensure_ascii=False) if context is not None else None
    messages = [("system", prompt), *([("system", shared)] if shared is not None else []), ("human", content)]
    # Text tokenizers cannot emit more body tokens than UTF-8 bytes. Allow for the schema and message framing.
    input_bound = (len(prompt.encode()) + len(content.encode()) + len((shared or "").encode())
                   + 2 * OPENAI_SCHEMA_BYTE_LIMIT)
    if isinstance(model, _StructuredOpenAI):
        requested = model.name.partition(":")[2]
        priced_models = (requested,)
        output_limit = model.output_token_limit
    else:
        requested = None
        priced_models = OPENAI_TOKEN_RATES
        output_limit = OPENAI_OUTPUT_TOKEN_LIMIT
    upper_usage = {"input_tokens": input_bound, "output_tokens": output_limit,
                   "total_tokens": input_bound + output_limit,
                   "input_token_details": {"cache_creation": input_bound}}
    maximum_cost = max(_openai_cost(name, upper_usage) for name in priced_models)
    observer = provider_observer.get()
    measured = {}

    def invoke():
        refuse_during_replay("openai", step)
        call = reserve_call("openai", maximum_cost)
        usage = UsageMetadataCallbackHandler() if call is not None or observer is not None else None
        refused = False
        try:
            if usage is None:
                return model.invoke(messages)
            # Every call holds its worst case, so it caps the output that the hold was priced at.
            if call is not None and flex_tier():
                try:
                    return model.invoke(messages, config={"callbacks": [usage],
                                                          "configurable": {"rolewatch_openai_request": "budgeted_flex"}})
                except APIStatusError as error:
                    if not flex_unavailable(error, step):
                        raise
            return model.invoke(messages, config={"callbacks": [usage],
                                                  "configurable": {"rolewatch_openai_request": "budgeted"}})
        except ContentFilterFinishReasonError as error:
            # The SDK can raise before LangChain has a response or runs its usage callback.
            filtered_usage = completion_usage(error.completion)
            if filtered_usage is not None and usage is not None and not usage.usage_metadata:
                usage.usage_metadata[error.completion.model or ""] = filtered_usage
            raise ModelRefusalError(raw_message=AIMessage(content="", usage_metadata=filtered_usage)) from None
        except LengthFinishReasonError as error:
            if observer is not None and not usage.usage_metadata and (tokens := completion_usage(error.completion)):
                usage.usage_metadata[error.completion.model or ""] = tokens
            raise
        except APIStatusError:
            refused = True  # OpenAI bills no error response, so it settles at nothing, not at the hold.
            raise
        finally:
            if usage is not None:
                reported = usage.usage_metadata.values()
                input_tokens = sum(item["input_tokens"] for item in reported)
                output_tokens = sum(item["output_tokens"] for item in reported)
                details = [(kind, count) for item in reported for kind, count in item.get("input_token_details", {}).items()]
                # Price what was asked for: a route such as the gateway can name the same model its own way.
                estimates = [cost for name, tokens in usage.usage_metadata.items()
                             if (cost := _openai_cost(requested or name, _gateway_billed(tokens)
                                                      if ai_route.served_provider() == ai_route.GATEWAY else tokens)) is not None]
                estimated_dollars = sum(estimates) if estimates and len(estimates) == len(reported) else None
                if refused and not reported:
                    estimated_dollars = Decimal(0)
                if call is not None:
                    record_usage(call, input_tokens=input_tokens, output_tokens=output_tokens, estimated_dollars=estimated_dollars)
                if reported:
                    measured.update(input_tokens=input_tokens, output_tokens=output_tokens, dollars=estimated_dollars)
                    log_openai_usage(step, input_tokens, output_tokens, estimated_dollars,
                                     "flex" if any(kind == "flex" for kind, _ in details) else "default",
                                     ai_route.served_provider(),
                                     cache_read=sum(count for kind, count in details if kind.endswith("cache_read")),
                                     cache_write=sum(count for kind, count in details if kind.endswith("cache_creation")))

    if observer is None:
        return invoke()

    def live_call():
        started = monotonic()
        raw = parsed = error = None
        raised = False
        try:
            result = invoke()
            if model.include_raw:
                raw, parsed, error = result["raw"], result["parsed"], result["parsing_error"]
            else:
                parsed = result
        except (ModelRefusalError, ValueError, LengthFinishReasonError) as exc:
            error = exc
            raw = exc.raw_message if isinstance(exc, ModelRefusalError) else None
            raised = True
        return {
            **provider_reply(parsed.model_dump(mode="json") if parsed is not None else None, started,
                             parsing_error=_encode_openai_error(error), **measured),
            "raw": raw.model_dump(mode="json") if raw is not None else None,
            "raw_parsed_model": raw is not None and isinstance(raw.additional_kwargs.get("parsed"), BaseModel),
            "raised": raised,
        }

    request = {"prompt": prompt, **({"context": shared} if shared is not None else {}), "payload": content, "schema": _serialized_schema(model.schema),
               "model": model.name, "reasoning_effort": model.reasoning_effort, "include_raw": model.include_raw,
               **model.budgeted_options}
    reply = observe_provider_call("openai", step, request, maximum_cost, live_call)
    raw = AIMessage.model_validate(reply["raw"]) if reply["raw"] is not None else None
    if reply["raw_parsed_model"]:
        raw.additional_kwargs["parsed"] = model.schema.model_validate(raw.additional_kwargs["parsed"])
    parsed = model.schema.model_validate(reply["parsed"]) if reply["parsed"] is not None else None
    error = _decode_openai_error(reply["parsing_error"], raw)
    if reply["raised"]:
        raise error
    if model.include_raw:
        return {"raw": raw, "parsed": parsed, "parsing_error": error}
    return parsed


def count_response_input(client, body):
    """Count the same prompt, structured schema and framing that inference will receive."""
    refuse_during_replay("openai")
    counted = {key: body[key] for key in ("model", "input", "text", "reasoning", "truncation")}
    # This endpoint is free and idempotent. Keep retries off the paid inference request.
    return client.with_options(max_retries=3).responses.input_tokens.count(**counted).input_tokens


def response_usage(tokens):
    details = tokens.get("input_tokens_details") or {}
    cached = details.get("cached_tokens") or 0
    written = details.get("cache_write_tokens")
    # Keep the highest possible price for non-cached input when the provider omits cache-write usage.
    if written is None:
        written = tokens["input_tokens"] - cached
    return {
        "input_tokens": tokens["input_tokens"],
        "output_tokens": tokens["output_tokens"],
        "input_token_details": {"cache_read": cached, "cache_creation": written},
    }


def response_text(body):
    if body.get("status") == "completed":
        return "".join(part["text"] for item in (body.get("output") or ()) if item["type"] == "message"
                       for part in item["content"] if part["type"] == "output_text")


def response_cost(body, input_tokens, output_tokens):
    # The explicit cache breakpoint uses the 30-minute write rate, the highest input price for this request.
    usage = {"input_tokens": input_tokens, "output_tokens": output_tokens,
             "input_token_details": {"cache_creation": input_tokens}}
    return _openai_cost(body["model"], usage)


def response_maximum_cost(body, input_tokens):
    return response_cost(body, input_tokens, body["max_output_tokens"])


def response_input_bound(body):
    """The gateway cannot count tokens, so its reservation holds the byte bound, which no token count exceeds."""
    return len(json.dumps(body, ensure_ascii=False).encode()) + 1024


def _sync_input_tokens(client, body):
    if ai_route.via_gateway():
        return response_input_bound(body)
    return count_response_input(client, body)


def invoke_openai_responses(body, *, step):
    """Run and observe the same Responses request the index sends through Batch."""
    def attempt():
        started = monotonic()
        tokens, dollars = None, None
        refuse_during_replay("openai", step)
        with OpenAI(timeout=60, max_retries=0, **ai_route.client_options()) as client:
            call = reserve_call("openai", response_maximum_cost(body, _sync_input_tokens(client, body)))
            try:
                answer = None
                if call is not None and flex_tier():
                    try:
                        answer = client.with_options(timeout=FLEX_TIMEOUT).responses.create(
                            **body, **ai_route.flex_request_options(), service_tier="flex",
                        )
                    except APIStatusError as error:
                        if not flex_unavailable(error, step):
                            raise
                answer = (answer or client.responses.create(**body, service_tier="default")).model_dump(mode="json")
                if answer.get("usage"):
                    tokens = response_usage(answer["usage"])
                    # Price what was asked for: a route such as the gateway can name the same model its own way.
                    dollars = _openai_cost(body["model"], tokens, discounted=answer.get("service_tier") == "flex")
                    log_openai_usage(step, tokens["input_tokens"], tokens["output_tokens"], dollars,
                                     answer.get("service_tier"), ai_route.current_provider(), cache_read=tokens["input_token_details"]["cache_read"],
                                     cache_write=tokens["input_token_details"]["cache_creation"])
            except APIStatusError:
                dollars = Decimal(0)  # OpenAI bills no error response.
                raise
            finally:
                if call is not None:
                    record_usage(call, input_tokens=tokens["input_tokens"] if tokens else 0,
                                 output_tokens=tokens["output_tokens"] if tokens else 0, estimated_dollars=dollars)
        text = response_text(answer)
        return provider_reply(json.loads(text) if text else None, started,
                              input_tokens=tokens["input_tokens"] if tokens else None,
                              output_tokens=tokens["output_tokens"] if tokens else None, dollars=dollars)

    def live():
        return ai_route.run(attempt)

    observer = provider_observer.get()
    if observer is None:
        return live()["parsed"]
    # The offline eval gate still needs an upper bound before it can dispatch the free count.
    bound = len(json.dumps(body, ensure_ascii=False).encode()) + 1024
    return observe_provider_call("openai", step, body, response_maximum_cost(body, bound), live)["parsed"]


def embedding_cost_upper_bound(model, texts):
    # A token covers at least one UTF-8 byte.
    return sum(len(text.encode()) for text in texts) * EMBEDDING_TOKEN_RATES[model] / 1_000_000


def invoke_embedding(model, texts, *, dimensions, step):
    """Embed texts with one OpenAI request. Return the vectors and the recorded input cost."""
    rate = EMBEDDING_TOKEN_RATES[model]
    maximum_cost = embedding_cost_upper_bound(model, texts)
    observer = provider_observer.get()

    def invoke():
        call = reserve_call("embedding", maximum_cost)
        started = monotonic()
        tokens = None
        refused = False
        try:
            # The client retries rate limits and server errors itself, so one reserved call covers the attempts.
            response = ai_route.run(lambda: OpenAI(max_retries=3, timeout=EMBEDDING_TIMEOUT,
                                                   **ai_route.client_options()).embeddings.create(
                model=model, input=texts, dimensions=dimensions, encoding_format="base64"))
            tokens = response.usage.prompt_tokens
        except APIStatusError:
            refused = True  # OpenAI bills no error response.
            raise
        finally:
            dollars = Decimal(0) if refused else None if tokens is None else tokens * rate / 1_000_000
            if call is not None:
                record_usage(call, input_tokens=tokens or 0, estimated_dollars=dollars)
        # Base64 float32 keeps a recorded reply exact and compact.
        vectors = [item.embedding for item in sorted(response.data, key=lambda item: item.index)]
        return provider_reply(vectors, started, input_tokens=tokens, output_tokens=0, dollars=dollars)

    if observer is None:
        reply = invoke()
    else:
        request = {"model": model, "dimensions": dimensions, "input": texts}
        reply = observe_provider_call("embedding", step, request, maximum_cost, invoke)
    vectors = []
    for encoded in reply["parsed"]:
        vector = array("f")
        vector.frombytes(base64.b64decode(encoded))
        vectors.append(vector.tolist())
    if len(vectors) != len(texts) or any(len(vector) != dimensions for vector in vectors):
        raise ValueError("The embedding reply does not match the request")
    return vectors, Decimal(reply["input_tokens"]) * rate / 1_000_000
