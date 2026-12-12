"""Select titles worth reading against a workspace's Search Brief."""
from itertools import batched

from langchain_core.exceptions import ModelRefusalError
from openai import APIError, LengthFinishReasonError
from pydantic import BaseModel

from . import graph
from .config import OPENAI_MODEL, RESULT_SALT
from .criteria import TITLE_REVIEW_RULES
from .paid_usage import PaidUsageLimit, completion_usage
from .content_hash import digest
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


class Triage:
    """Decisions and usage for one pass, including any retry of the listing."""

    @property
    def skipped(self):
        return self.excluded | self.deferred

    def __init__(self, brief, cache=None):
        if type(TITLE_TRIAGE_BATCH) is not int or TITLE_TRIAGE_BATCH < 0:
            raise ValueError("TITLE_TRIAGE_BATCH must be a nonnegative integer")
        self._brief = brief
        self._context = digest([RESULT_SALT, TITLE_TRIAGE_PROMPT, brief])
        self._decisions = dict(cache["titles"]) if cache and cache.get("context") == self._context else {}
        self._failed = set()
        self.cache = cache
        self.excluded: set[str] = set()
        self.deferred: set[str] = set()
        self.usage: dict[str, int] = {}
        self.issue: str | None = None

    def select(self, titles, *, complete=True):
        titles = set(filter(None, titles))
        # A retried Workday listing can present new titles. It reuses the first read's allowance.
        if not self.usage and (pending := sorted(titles - self._decisions.keys())):
            self._read(pending)
        if complete:
            active = {title: self._decisions[title] for title in titles & self._decisions.keys()}
            self.cache = {"context": self._context, "titles": active} if active else None
        self.excluded = {title for title in titles if self._decisions.get(title)}
        if self.issue and self.issue != OPENAI_QUOTA_ERROR:
            self.deferred = titles - self._decisions.keys() - self._failed
        return self

    def _read(self, pending):
        self.usage = {"model_calls": 0, "input_tokens": 0, "output_tokens": 0, "failed_batches": 0}
        for batch in batched(pending, TITLE_TRIAGE_BATCH or len(pending)):
            try:
                excluded, usage = read_batch(batch, self._brief)
            except PaidUsageLimit as error:
                self.issue = error.reason
                break
            except (APIError, ValueError, TimeoutError) as error:
                if isinstance(error, (APIError, TimeoutError)):
                    self.usage["model_calls"] += 1
                reason = failure_reason(error)
            else:
                for field, amount in usage.items():
                    self.usage[field] += amount
                if excluded is not None:
                    self._decisions.update({title: title in excluded for title in batch})
                    self.cache = {"context": self._context, "titles": self._decisions}
                    continue
                reason = "validation_error"
            self.usage["failed_batches"] += 1
            self._failed.update(batch)
            event("title_triage_unavailable", level="warn", reason=reason)
            if reason == OPENAI_QUOTA_ERROR:
                self.issue = reason
                break
