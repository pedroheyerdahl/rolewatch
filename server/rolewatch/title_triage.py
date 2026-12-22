"""Select titles worth reading against a workspace's Search Brief."""
from typing import NamedTuple

from langchain_core.exceptions import ModelRefusalError
from openai import APIError, LengthFinishReasonError
from pydantic import BaseModel

from . import graph
from .config import OPENAI_MODEL, RESULT_SALT
from .criteria import TITLE_REVIEW_RULES
from .paid_usage import PaidUsageLimit, completion_usage
from .content_hash import digest
from .telemetry import OPENAI_QUOTA_ERROR, event, failure_reason

TITLE_TRIAGE_MODEL = OPENAI_MODEL
TITLE_TRIAGE_PROMPT = (
    "Look for plausible matches to the work described in the Search Brief. "
    f"{TITLE_REVIEW_RULES}\n"
    "When several interpretations of a title are possible, keep it if any reasonable interpretation matches. "
    "Return only the supplied numeric IDs for exclusions."
)


class TitleTriage(BaseModel):
    excluded: list[int]


def ordered_brief(brief):
    return {field: sorted(values, key=str.casefold) for field, values in brief.items()}


def read_titles(titles, brief):
    """The titles the step excludes, or None when it gives no usable reply, so every title passes."""
    titles_by_id = dict(enumerate(titles))
    parsed = None
    try:
        reply = graph.invoke_screening(
            TitleTriage, TITLE_TRIAGE_PROMPT, {"search_brief": brief, "titles": titles_by_id},
            step="title_triage", model=TITLE_TRIAGE_MODEL,
        )
        parsed, tokens = reply["parsed"], getattr(reply["raw"], "usage_metadata", None)
    except ModelRefusalError as error:
        tokens = getattr(error.raw_message, "usage_metadata", None)
    except LengthFinishReasonError as error:
        tokens = completion_usage(error.completion)
    tokens = tokens or {}
    usage = {"model_calls": 1, "input_tokens": tokens.get("input_tokens", 0),
             "output_tokens": tokens.get("output_tokens", 0)}
    try:
        excluded = TitleTriage.model_validate(parsed).excluded
    except ValueError:
        return None, usage
    if any(title_id not in titles_by_id for title_id in excluded):
        return None, usage
    return {titles_by_id[title_id] for title_id in excluded}, usage


class TriageResult(NamedTuple):
    skipped: set[str]
    cache: dict | None
    usage: dict[str, int]
    issue: str | None


def select_titles(titles, brief, cache=None):
    """Triage one pass and keep decisions for its current titles."""
    titles = set(filter(None, titles))
    context = digest([RESULT_SALT, TITLE_TRIAGE_PROMPT, brief])
    saved = cache["titles"] if cache and cache.get("context") == context else {}
    decisions = {title: saved[title] for title in titles & saved.keys()}
    skipped = {title for title, excluded in decisions.items() if excluded}
    usage, issue, failure = {}, None, None
    if pending := sorted(titles - decisions.keys()):
        usage = dict.fromkeys(("model_calls", "input_tokens", "output_tokens", "failed_batches"), 0)
        try:
            excluded, reply_usage = read_titles(pending, brief)
        except PaidUsageLimit as error:
            issue = error.reason
            if issue != OPENAI_QUOTA_ERROR:
                skipped.update(pending)
        except (APIError, ValueError, TimeoutError) as error:
            usage["model_calls"] = int(isinstance(error, (APIError, TimeoutError)))
            failure = failure_reason(error)
        else:
            usage |= reply_usage
            if excluded is None:
                failure = "validation_error"
            else:
                decisions.update({title: title in excluded for title in pending})
                skipped |= excluded
    if failure:
        usage["failed_batches"] = 1
        event("title_triage_unavailable", level="warn", reason=failure)
        if failure == OPENAI_QUOTA_ERROR:
            issue = failure
    return TriageResult(skipped, {"context": context, "titles": decisions} if decisions else None, usage, issue)
