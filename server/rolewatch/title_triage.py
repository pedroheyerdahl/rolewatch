"""Select titles worth reading against a workspace's Search Brief."""
from dataclasses import dataclass, field
from itertools import batched

from langchain_core.exceptions import ModelRefusalError
from openai import APIError, LengthFinishReasonError
from pydantic import BaseModel

from . import graph
from .config import OPENAI_MODEL, RESULT_SALT
from .criteria import TITLE_REVIEW_RULES
from .paid_usage import PaidUsageLimit, completion_usage
from .store import digest
from .telemetry import OPENAI_QUOTA_ERROR, event, failure_reason

TITLE_TRIAGE_BATCH = 0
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


def read_batch(titles, brief):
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


@dataclass
class TriageResult:
    cache: dict | None = None
    excluded: set[str] = field(default_factory=set)
    deferred: set[str] = field(default_factory=set)
    usage: dict[str, int] = field(default_factory=dict)
    issue: str | None = None

    @property
    def skipped(self):
        return self.excluded | self.deferred


class Triage:
    """One selection pass. A retried listing reuses decisions and the original allowance outcome."""

    def __init__(self, brief, cache=None):
        if type(TITLE_TRIAGE_BATCH) is not int or TITLE_TRIAGE_BATCH < 0:
            raise ValueError("TITLE_TRIAGE_BATCH must be a nonnegative integer")
        self.brief = brief
        self.context = digest([RESULT_SALT, TITLE_TRIAGE_PROMPT, brief])
        self.decisions = dict(cache["titles"]) if cache and cache.get("context") == self.context else {}
        self.failed = set()
        self.result = TriageResult(cache=cache)

    def select(self, titles, *, complete=True):
        titles = set(filter(None, titles))
        pending = sorted(titles - self.decisions.keys())
        result = self.result
        # Workday can retry the listing after triage, with a different set of titles.
        if pending and not result.usage:
            self._read(pending)
        if complete:
            active = {title: self.decisions[title] for title in titles & self.decisions.keys()}
            result.cache = {"context": self.context, "titles": active} if active else None
        result.excluded = {title for title in titles if self.decisions.get(title)}
        result.deferred = (titles - self.decisions.keys() - self.failed
                           if result.issue and result.issue != OPENAI_QUOTA_ERROR else set())
        return result

    def _read(self, pending):
        result = self.result
        result.usage = {"model_calls": 0, "input_tokens": 0, "output_tokens": 0, "failed_batches": 0}
        for batch in batched(pending, TITLE_TRIAGE_BATCH or len(pending)):
            try:
                excluded, usage = read_batch(batch, self.brief)
            except PaidUsageLimit as error:
                result.issue = error.reason
                break
            except (APIError, ValueError, TimeoutError) as error:
                if isinstance(error, (APIError, TimeoutError)):
                    result.usage["model_calls"] += 1
                reason = failure_reason(error)
            else:
                for field, amount in usage.items():
                    result.usage[field] += amount
                if excluded is not None:
                    self.decisions.update({title: title in excluded for title in batch})
                    result.cache = {"context": self.context, "titles": self.decisions}
                    continue
                reason = "validation_error"
            result.usage["failed_batches"] += 1
            self.failed.update(batch)
            event("title_triage_unavailable", level="warn", reason=reason)
            if reason == OPENAI_QUOTA_ERROR:
                result.issue = reason
                break
