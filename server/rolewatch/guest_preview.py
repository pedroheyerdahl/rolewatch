"""A signed-out visitor's preview: match their answers against the shared index, screen the best few, and keep the
answers for a day so signing up carries them into the new account.

Guest work is billed to the index workspace under one daily budget for every guest. Fact reads stay shared, as for
any account."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import BoundedSemaphore
from time import monotonic
from typing import Annotated
from uuid import UUID, uuid4
from psycopg.errors import LockNotAvailable

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from . import graph, index_match, index_store, read_reuse, resume, screening_runs
from .api_responses import GuestMatch
from .config import INDEX_WORKSPACE_ID, guest_preview_daily_usd
from .countries import Country
from .criteria import MinimumPay, PayCurrency, PayPeriod, SearchCriteria, Term, WorkStatement, criteria_from
from .graph import ScreeningAttempt
from .paid_usage import GUEST_PREVIEW_BUDGET, PaidUsageLimit, daily_budget
from .posting_facts import WorkArrangement
from .telemetry import event, failure_reason
from .store import (bind_workspace, db, normalize_screening_posting, profile_data,
                    save_profile, screening_envelope)

# Screen a shortlist first. Keep the rest of the ranked pool for previews with too few matches.
MAX_CANDIDATES = 65
SCREEN_FIRST = 12
FOCUS_SLOTS = 3
RANK_SECONDS = 25
# Stop starting checks with time left for in-flight reads before the web proxy's 120-second timeout.
START_SCREENING_SECONDS = 60
RESPONSE_SECONDS = 95
MAX_COLD_CANDIDATES = 5
SHOWN = 3
# Previews share four screening slots. Only a cold fact read may hold a connection
# while taking another. Limit those reads so the existing pool can still serve both.
PARALLEL = 4
COLD_READS = 2
POOL_SIZE = 2 * COLD_READS + 1
_screening_pool = ThreadPoolExecutor(max_workers=PARALLEL)
_cold_read_slots = BoundedSemaphore(COLD_READS)
MAX_JOB_TITLES = 5
MAX_FOCUS_AREAS = 8
# Recover abandoned work after an API restart. The lease outlasts the browser's two-minute request.
MATCH_LEASE = timedelta(minutes=10)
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


@dataclass
class PreviewProgress:
    """A best-so-far snapshot the API can return while the screening worker still owns the lease."""
    preview_id: UUID | None
    deadline: float
    matches: list[dict] = field(default_factory=list)
    timed_out: bool = False
    checked: int | None = None
    revision: UUID | None = None
    resume_revision: UUID | None = None


class PreviewInProgress(Exception):
    """The same guest preview already has a match in flight."""


class PreviewExpired(Exception):
    """The browser needs a fresh preview ID before it can run another match."""


class PreviewResumeChanged(Exception):
    """The tab's selected résumé is no longer attached to the preview."""


@contextmanager
def guest_spend():
    with bind_workspace(INDEX_WORKSPACE_ID), daily_budget(GUEST_PREVIEW_BUDGET, guest_preview_daily_usd()):
        yield


def _reserve_preview(conn, preview_id):
    """Start an upload or match. The activity timestamp also fences older uploads."""
    return conn.execute("""
        INSERT INTO rolewatch_control.guest_previews AS saved (id, profile)
        VALUES (COALESCE(%s, gen_random_uuid()), '{}')
        ON CONFLICT (id) DO UPDATE
        SET created_at=GREATEST(clock_timestamp(), saved.created_at + interval '1 microsecond')
        WHERE saved.created_at >= now() - interval '1 day'
        RETURNING id, profile, created_at
    """, (preview_id,)).fetchone()


def reserve_resume(preview_id: UUID | None):
    with db(control=True) as conn:
        reservation = _reserve_preview(conn, preview_id) or _reserve_preview(conn, None)
        conn.execute("UPDATE rolewatch_control.guest_previews SET criteria=NULL WHERE id=%s", (reservation["id"],))
        return reservation


def revision(preview_id: UUID):
    with db(control=True) as conn:
        row = conn.execute("""
            SELECT criteria->>'_revision' AS revision FROM rolewatch_control.guest_previews
            WHERE id=%s AND created_at >= now() - interval '1 day'
        """, (preview_id,)).fetchone()
    return row["revision"] if row else None


def read_resume(text: str, filename: str, reservation):
    """Save the résumé profile and return starting job titles and skills for the search."""
    reservation = reservation or reserve_resume(None)
    with guest_spend():
        draft = resume.preview(EMPTY_PROFILE, text, filename)
    profile = resume.merge(EMPTY_PROFILE, resume.ResumeImport.model_validate(draft), datetime.now(UTC).isoformat())
    revision = uuid4()
    with db(control=True) as conn:
        saved = conn.execute("""
            UPDATE rolewatch_control.guest_previews SET profile=%s
            WHERE id=%s AND created_at=%s
        """, (Jsonb({**profile, "_resume_revision": str(revision)}), reservation["id"], reservation["created_at"]))
        if not saved.rowcount:
            raise ValueError("The preview changed while reading this résumé.")
    titles = {}
    for role in profile.get("work_history", []):
        if (title := role["title"].strip()) and len(title) <= 100:
            titles.setdefault(title.casefold(), title)
    skills = [resume.skill_name(fact) for fact in profile["facts"] if fact["id"].startswith("skill-")]
    return reservation["id"], list(titles.values())[:MAX_JOB_TITLES - 1], skills[:5], revision


def _card(posting, result):
    found = result.get("work_location")
    salary = posting.get("salary")
    if not salary or salary.strip().casefold() in ("not disclosed", "undisclosed"):
        salary = result.get("published_pay_quote")
    relationship = result.get("preview_relationship")
    reason = relationship and result.get("preview_fit_reason")
    return GuestMatch(
        title=posting["title"], company=posting["company"], location=posting.get("location") or None,
        # The page names the mode in the visitor's language. Places stay as screening found them.
        work_location=found and {"arrangement": found["arrangement"], "places": found["places"]},
        salary=salary or None,
        needs_review=result["outcome"] == "needs_review" or result.get("location_scope") == "unknown",
        relationship=relationship, fit_reason=" ".join(reason.split()) if reason else None,
    ).model_dump()


@contextmanager
def _claim_fact_read(step, read_digest):
    with _cold_read_slots, read_reuse.SAVED_FACTS.claim(step, read_digest):
        yield


def _screen(envelope, *, saved_facts_only, start_before, response_deadline):
    if monotonic() >= start_before:
        return None
    posting = envelope["posting"]
    attempt = ScreeningAttempt(
        saved_facts=read_reuse.SAVED_FACTS._replace(claim=_claim_fact_read),
        saved_facts_only=saved_facts_only,
        show_deferred_facts=True,
        rank_deadline=response_deadline,
        # A guest waits on the page, so the preview skips employer research. A fact it would find stays unknown.
        research=lambda _posting, **_needs: (None, None))
    try:
        collected = index_store.collected_posting(posting)
        if collected is None:
            return posting, None, False
        posting = collected
        result = SCREENING_GRAPH.invoke({"input": {**envelope, "posting": posting}}, context=attempt)["result"]
    except PaidUsageLimit:
        raise
    except Exception as error:
        # One opening that cannot finish is left out, or shown with what was read before its fit step failed.
        event("guest_screening_failed", level="warn", reason=failure_reason(error))
        return posting, attempt.draft_result, True
    return posting, result, False


def _screen_candidates(candidates, profile, progress, start_before):
    matches = []
    drafts = {}
    screened = 0
    futures = {}
    next_rank = 0
    budget_error = None
    reason = "candidate_limit" if len(candidates) == MAX_CANDIDATES else "exhausted"
    try:
        while futures or next_rank < len(candidates):
            # Past the shortlist, only start as many checks as there are open spots.
            remaining = max(SCREEN_FIRST - next_rank, SHOWN - len(matches) - len(futures))
            to_start = min(remaining, PARALLEL - len(futures), len(candidates) - next_rank)
            if to_start > 0 and not (budget_error or progress.timed_out or reason == "time_limit"):
                if monotonic() >= start_before:
                    reason = "time_limit"
                else:
                    end = next_rank + to_start
                    with db(control=True) as conn:
                        envelopes = [
                            screening_envelope(normalize_screening_posting(row["posting"]), profile, conn=conn)
                            for row in candidates[next_rank:end]
                        ]
                    for envelope in envelopes:
                        future = _screening_pool.submit(copy_context().run, _screen, envelope,
                                                        saved_facts_only=next_rank >= MAX_COLD_CANDIDATES,
                                                        start_before=start_before, response_deadline=progress.deadline)
                        futures[future] = next_rank
                        next_rank += 1
            if not futures:
                break
            done, _ = wait(futures, return_when=FIRST_COMPLETED)
            for future in done:
                rank = futures.pop(future)
                try:
                    screening = future.result()
                except PaidUsageLimit as error:
                    budget_error = error
                    continue
                if screening is None:
                    reason = "time_limit"
                    continue
                posting, result, is_draft = screening
                screened += 1
                event("guest_candidate_screened", opening_id=candidates[rank]["id"],
                      outcome=result["outcome"] if result else "unavailable",
                      reason=result.get("screening_criterion") if result else None)
                if result and result["outcome"] != "excluded":
                    if is_draft:
                        drafts[rank] = _card(posting, result)
                    else:
                        score = result.get("preference_score", -1)
                        unplaced = score < 0 and result.get("location_scope") == "unknown"
                        direct = result.get("preview_relationship") == "target"
                        matches.append((score < 0, not direct, -score, unplaced, rank, _card(posting, result)))
            ranked = [match[-1] for match in sorted(matches)[:SHOWN]]
            progress.matches = ranked + [drafts[i] for i in sorted(drafts)[:SHOWN - len(ranked)]]
            progress.checked = screened
    finally:
        # Keep the preview lease and budget until every started check has settled.
        wait([future for future in futures if not future.cancel()])
    if budget_error:
        if not progress.matches:
            raise budget_error
        reason = "budget"
    elif progress.timed_out or reason == "time_limit":
        reason = "time_limit"
        progress.timed_out = progress.timed_out or not progress.matches
    elif next_rank < len(candidates):
        reason = "shortlist_complete"
    return screened, reason


def _screen_best(criteria, profile, progress):
    """Screen and rank the shortlist, going deeper only when too few checks passed."""
    if progress.timed_out:
        return
    start_before = min(monotonic() + START_SCREENING_SECONDS, progress.deadline)
    settings = graph.settings({"profile": profile})
    with guest_spend():
        candidates = index_match.match(None, criteria, settings, limit=MAX_CANDIDATES, rank_seconds=RANK_SECONDS,
                                       queue_fact_reads=False, focus_slots=(SCREEN_FIRST - FOCUS_SLOTS, FOCUS_SLOTS))
        progress.checked = 0
        screened, reason = _screen_candidates(candidates, profile, progress, start_before)
    event("guest_search_completed", reason=reason, candidates=len(candidates), seen=screened,
          shown=len(progress.matches))


def start_match(answers: Answers, progress: PreviewProgress):
    """Save the answers and take the lease before the API starts sending the response."""
    criteria = answers.criteria()
    progress.revision = progress.revision or uuid4()
    try:
        return _admit_match(criteria, progress)
    except LockNotAvailable as error:
        raise PreviewInProgress from error


def _admit_match(criteria, progress):
    with db(control=True) as conn:
        conn.execute("SET LOCAL lock_timeout = '5s'")
        saved = _reserve_preview(conn, progress.preview_id)
        if saved is None:
            raise PreviewExpired
        profile = saved["profile"]
        if progress.resume_revision and profile.get("_resume_revision") != str(progress.resume_revision):
            raise PreviewResumeChanged
        # Preserve the upload for its own tab. Only attach it to a claim when this search selected it.
        selection = {**criteria, "_revision": str(progress.revision),
                     "_resume_revision": str(progress.resume_revision) if progress.resume_revision else None}
        lease = conn.execute("""
            UPDATE rolewatch_control.guest_previews
            SET match_lease_expires_at=clock_timestamp()+%s, criteria=%s
            WHERE id=%s AND (match_lease_expires_at IS NULL OR match_lease_expires_at<=clock_timestamp())
            RETURNING match_lease_expires_at
        """, (MATCH_LEASE, Jsonb(selection), saved["id"])).fetchone()
        if lease is None:
            # Another attempt owns this preview. Roll back the reservation too.
            raise PreviewInProgress
    progress.preview_id = saved["id"]
    selected = {key: value for key, value in profile.items() if key != "_resume_revision"} if progress.resume_revision else {}
    return {**EMPTY_PROFILE, **selected, "criteria": criteria}, lease["match_lease_expires_at"]


def preview(reservation, progress: PreviewProgress):
    """Screen under the admitted lease. None means today's guest budget is spent."""
    profile, lease = reservation
    try:
        _screen_best(profile["criteria"], profile, progress)
    except PaidUsageLimit:
        return None
    finally:
        with db(control=True) as conn:
            conn.execute("""
                UPDATE rolewatch_control.guest_previews SET match_lease_expires_at=NULL
                WHERE id=%s AND match_lease_expires_at=%s
            """, (progress.preview_id, lease))
    return progress.matches


def claim(preview_id: UUID, revision: UUID):
    """Import the selected preview into the bound account when it has no preferences or profile facts of its own."""
    with db() as conn:
        # Consume the control row and save the scoped profile in the same transaction.
        conn.execute("SET LOCAL ROLE NONE")
        saved = conn.execute("""SELECT profile, criteria, match_lease_expires_at>now() AS matching
                                FROM rolewatch_control.guest_previews
                                WHERE id=%s AND created_at >= now() - interval '1 day'
                                  AND criteria->>'_revision'=%s
                                FOR UPDATE""", (preview_id, str(revision))).fetchone()
        if saved is not None:
            if saved["matching"]:
                conn.execute("""UPDATE rolewatch_control.guest_previews
                                SET profile='{}', criteria=NULL, created_at=created_at + interval '1 microsecond'
                                WHERE id=%s""",
                             (preview_id,))
            else:
                conn.execute("DELETE FROM rolewatch_control.guest_previews WHERE id=%s", (preview_id,))
        if saved is None or saved["criteria"] is None:
            return "stale"
        conn.execute("SET LOCAL ROLE rolewatch_workspace")
        current = profile_data(conn, lock=True)
        if current.get("criteria") or current["facts"]:
            return "existing_profile"
        criteria = saved["criteria"]
        profile = saved["profile"]
        resume_revision = criteria.pop("_resume_revision")
        criteria.pop("_revision")
        selected = {key: value for key, value in profile.items() if key != "_resume_revision"} if resume_revision else {}
        save_profile(conn, {**current, **selected, "criteria": criteria_from({"criteria": criteria})})
        screening_runs.queue_match(conn)
    return "claimed"
