"""A signed-out visitor's preview: match their answers against the shared index, screen the best few, and keep the
answers for a day so signing up carries them into the new account.

Guest work is billed to the index workspace under one daily budget for every guest. Fact reads stay shared, as for
any account."""
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import copy_context
from datetime import UTC, datetime
from threading import Lock
from typing import Annotated
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from . import graph, index_match, read_reuse, resume, screening_runs
from .config import INDEX_WORKSPACE_ID, guest_preview_daily_usd
from .countries import Country
from .criteria import MinimumPay, PayCurrency, PayPeriod, SearchCriteria, Term, WorkStatement, criteria_from
from .graph import ScreeningAttempt
from .paid_usage import GUEST_PREVIEW_BUDGET, PaidUsageLimit, daily_budget
from .posting_facts import WorkArrangement
from .telemetry import event, failure_reason
from .store import (bind_workspace, connect, current_conninfo, db, normalize_screening_posting, profile_data,
                    save_profile, screening_envelope)

# The index ranks this many openings that pass the location keys, and screening reads each of them.
SCREENED = 5
SHOWN = 3
# Previews in the API process share these screening slots. A fact read can hold one connection while borrowing
# another. The pool leaves a spare for other preview queries.
PARALLEL = 2
POOL_SIZE = 2 * PARALLEL + 1
_screening_pool = ThreadPoolExecutor(max_workers=PARALLEL)
MAX_JOB_TITLES = 5
MAX_FOCUS_AREAS = 8
EMPTY_PROFILE = {"facts": [], "languages": []}
SCREENING_GRAPH = graph.build_graph()


class Answers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    titles: Annotated[list[Term], Field(min_length=1, max_length=MAX_JOB_TITLES)]
    skills: Annotated[list[WorkStatement], Field(max_length=MAX_FOCUS_AREAS)] = []
    residence: Country
    work_arrangements: Annotated[list[WorkArrangement], Field(max_length=3)] = []
    salary_minimum: MinimumPay = None
    pay_currency: PayCurrency | None = None
    pay_period: PayPeriod = "annual"

    def criteria(self):
        return SearchCriteria(**self.model_dump()).model_dump()


class PreviewInProgress(Exception):
    """The same guest preview already has a match in flight."""


class MatchLocks:
    """Share one database session for preview locks without holding a screening pool connection."""

    def __init__(self):
        self._guard = Lock()
        self._active = set()
        self._connection = None

    @contextmanager
    def claim(self, preview_id):
        key = f"rolewatch:guest-preview:{preview_id}"
        with self._guard:
            # PostgreSQL session locks are reentrant, so check the IDs held by this session too.
            if key in self._active:
                raise PreviewInProgress
            if self._connection is None:
                self._connection = connect(current_conninfo(), autocommit=True)
            connection = self._connection
            try:
                if not connection.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (key,)).fetchone()[0]:
                    raise PreviewInProgress
                self._active.add(key)
            finally:
                if not self._active:
                    connection.close()
                    self._connection = None
        try:
            yield
        finally:
            with self._guard:
                self._active.remove(key)
                if not self._active:
                    connection.close()
                    self._connection = None
                elif not connection.closed:
                    connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (key,))


_match_locks = MatchLocks()


@contextmanager
def guest_spend():
    with bind_workspace(INDEX_WORKSPACE_ID), daily_budget(GUEST_PREVIEW_BUDGET, guest_preview_daily_usd()):
        yield


def _save(conn, preview_id, *, profile=None, criteria=None):
    """Save to the preview, or to a new one when it has none or it expired."""
    return conn.execute("""
        INSERT INTO rolewatch_control.guest_previews AS saved (id, profile, criteria)
        VALUES (COALESCE(%(id)s, gen_random_uuid()), COALESCE(%(profile)s, '{}'::jsonb), %(criteria)s)
        ON CONFLICT (id) DO UPDATE SET profile=COALESCE(%(profile)s, saved.profile),
                                       criteria=COALESCE(%(criteria)s, saved.criteria)
        WHERE saved.created_at >= now() - interval '1 day'
        RETURNING id, profile
    """, {"id": preview_id, "profile": profile and Jsonb(profile), "criteria": criteria and Jsonb(criteria)}).fetchone() or (
        preview_id and _save(conn, None, profile=profile, criteria=criteria))


def read_resume(text: str, filename: str, preview_id: UUID | None):
    """Save the résumé profile and return starting job titles and skills for the search."""
    with guest_spend():
        draft = resume.preview(EMPTY_PROFILE, text, filename)
    profile = resume.merge(EMPTY_PROFILE, resume.ResumeImport.model_validate(draft), datetime.now(UTC).isoformat())
    with db(control=True) as conn:
        saved = _save(conn, preview_id, profile=profile)
    titles = {}
    for role in profile.get("work_history", []):
        if (title := role["title"].strip()) and len(title) <= 100:
            titles.setdefault(title.casefold(), title)
    skills = [resume.skill_name(fact) for fact in profile["facts"] if fact["id"].startswith("skill-")]
    return saved["id"], list(titles.values())[:MAX_JOB_TITLES - 1], skills[:5]


def _card(posting, result):
    found = result.get("work_location")
    salary = posting.get("salary")
    if not salary or salary.strip().casefold() in ("not disclosed", "undisclosed"):
        salary = result.get("published_pay_quote")
    return {"title": posting["title"], "company": posting["company"], "location": posting.get("location") or None,
            # The page names the mode in the visitor's language. Places stay as screening found them.
            "work_location": found and {"arrangement": found["arrangement"], "places": found["places"]},
            "salary": salary or None,
            "needs_review": result["outcome"] == "needs_review" or result.get("location_scope") == "unknown"}


def _screen(envelope):
    attempt = ScreeningAttempt(
        saved_facts=read_reuse.SAVED_FACTS,
        show_deferred_facts=True,
        # A guest waits on the page, so the preview skips employer research. A fact it would find stays unknown.
        research=lambda _posting, **_needs: (None, None))
    try:
        return SCREENING_GRAPH.invoke({"input": envelope}, context=attempt)["result"]
    except PaidUsageLimit:
        raise
    except Exception as error:
        # One opening that cannot finish is left out, or shown with what was read before its fit step failed.
        event("guest_screening_failed", level="warn", reason=failure_reason(error))
        return attempt.draft_result


def _screen_best(criteria, profile):
    """Match the index under the guest budget and screen the openings it ranks best."""
    settings = graph.settings({"profile": profile})
    with guest_spend():
        candidates = index_match.match(None, criteria, settings, limit=SCREENED)
        with db(control=True) as conn:
            envelopes = [screening_envelope(normalize_screening_posting(row["posting"]), profile, conn=conn)
                         for row in candidates]
        futures = [_screening_pool.submit(copy_context().run, _screen, envelope) for envelope in envelopes]
        try:
            results = [future.result() for future in futures]
        finally:
            # Cancel this preview's queued work and let running calls settle before returning.
            wait([future for future in futures if not future.cancel()])
    return envelopes, results


def preview(answers: Answers, preview_id: UUID | None):
    """The preview's id and the best matches for the answers, best first, or None when today's guest budget is spent.
    The answers are kept either way, so signing up can carry them over."""
    criteria = answers.criteria()
    preview_id = preview_id or uuid4()
    with _match_locks.claim(preview_id):
        with db(control=True) as conn:
            saved = _save(conn, preview_id, criteria=criteria)
        profile = {**EMPTY_PROFILE, **saved["profile"], "criteria": criteria}
        try:
            envelopes, results = _screen_best(criteria, profile)
        except PaidUsageLimit:
            return saved["id"], None
    shown = [(envelope["posting"], result) for envelope, result in zip(envelopes, results)
             if result and result["outcome"] != "excluded"]
    # Strong fits first, keeping the index's order otherwise.
    shown.sort(key=lambda pair: pair[1]["outcome"] != "strong")
    return saved["id"], [_card(posting, result) for posting, result in shown[:SHOWN]]


def claim(preview_id: UUID):
    """Carry a preview's answers and résumé profile into the bound account, if it has none of its own yet. Its first search
    starts now when the guest described the work they want. Otherwise the account confirms it first. Returns whether the account took them."""
    with db(control=True) as conn:
        saved = conn.execute("""DELETE FROM rolewatch_control.guest_previews
                                WHERE id=%s AND created_at >= now() - interval '1 day' RETURNING profile, criteria""",
                             (preview_id,)).fetchone()
    if saved is None or saved["criteria"] is None:
        return False
    with db() as conn:
        current = profile_data(conn, lock=True)
        if current.get("criteria") or current["facts"]:
            return False
        save_profile(conn, {**current, **saved["profile"], "criteria": criteria_from({"criteria": saved["criteria"]})})
        screening_runs.queue_match(conn)
    return True
