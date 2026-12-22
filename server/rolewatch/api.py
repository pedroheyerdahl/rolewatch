"""Local HTTP interface for Rolewatch."""
import asyncio
import json
import time
from uuid import UUID, uuid4
from contextlib import asynccontextmanager
from datetime import datetime, UTC
from typing import Annotated, Literal, get_args
from urllib.parse import unquote

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from langchain_core.exceptions import ModelRefusalError
from openai import OpenAIError
from psycopg import Error as DatabaseError
from psycopg import sql
from psycopg.types.json import Jsonb
from pydantic.json_schema import models_json_schema
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from .telemetry import EXA_QUOTA_ERROR, MONTHLY_BUDGET_ERROR, OPENAI_QUOTA_ERROR, context, event, stage
from . import application_stats, guest_preview, index_text, resume, screening_runs, stops, web_bot_auth
from .api_responses import (AdminOverview, ApplicationSaved, CompanySettings, GuestPreviewClaim, GuestPreviewOptions,
                            GuestPreviewResult, GuestPreviewStatus, GuestResume, Invitation, InvitationCanceled,
                            InviteRequestDeclined, JobBrowse, JobDetail, JobMetadata, JobQueueCounts,
                            LocationCatalog, MatchingStatus, ParsedResume, ProductFeedbackCount, ProductFeedbackPage,
                            ResponseSchema, Restored, SavedProfile, ScreenOuts, ScreeningFeedback, SessionAccess,
                            SessionAdmission, Skipped)
from .auth import EXISTING_SESSION_PATH, authenticated_workspace, is_admin, local_workspace_id, workos_config
from .boards import CASE_INSENSITIVE_KINDS, watchable_board
from .config import (INDEX_WORKSPACE_ID, daily_ceilings, invite_only_enabled, model_configured, open_signup_cap,
                     pilot_enabled, validate_pilot_limits)
from .countries import COUNTRIES, EMPLOYER_REGIONS, EMPLOYER_SUBREGIONS
from .content_hash import digest
from .employer_names import employer_key
from .criteria import SearchCriteria, Term, search_setup_error
from .index_store import EMPLOYER_SOURCES, activate_board_facts_reader, index_summary, latest_crawl, watch_board
from .invitation_email import send_invitation_email
from .paid_usage import PaidUsageLimit, spend_today
from .queues import (APPLICATIONS, ASSESSED, CANONICAL_JOB, DECIDED,
                     CURRENT_PROFILE_QUESTION, INBOX_CANDIDATE, JOB_OPENINGS, JOBS, LOCATION_SCOPE, MATCH, NEEDS_REVIEW,
                     NOT_BLOCKED, ON_BOARD, POSTING_CLOSED, QUESTION_FACT_ID, RECOMMENDED_K, REVIEW_PENDING,
                     SCREENED_OUT, SKIPPED, TO_REVIEW, VISIBLE)
from .store import (ACTIVE_WORKSPACE, APPLICATION_STAGES, CLOSED_APPLICATION_STATUSES, JOB_TEXT, PENDING_INVITE_REQUEST, STATUSES,
                    UNDONE_DECISION_EVENTS, ProfileTooLarge, WorkspaceBlocked,
                    allow_workspace_email, bind_connection_pool, bind_workspace, cancel_workspace_invitation, connection_pool,
                    db, decline_invite_request, inbox_onboarding, employer_blocked, employer_keys, occupied_seats, profile_data,
                    record_invite_request, record_status, remove_watched_board, require_database_schema, save_profile,
                    saved_criteria,
                    SCHEMA_LOCK, USEFUL_FINISHED_SEARCH, _normalize_invite_email, _pilot_at_capacity)


@asynccontextmanager
async def lifespan(app):
    local = local_workspace_id()
    if local is None:
        validate_pilot_limits()
        workos_config()
    web_bot_auth.signing_key()
    require_database_schema(local=local is not None)
    activate_board_facts_reader()
    # Signed-out previews screen on a pool of their own, so a burst of guests can't hold signed-in requests.
    with (connection_pool() as pool, connection_pool(max_size=guest_preview.POOL_SIZE) as guests,
          stops.recording()):
        app.state.connection_pool, app.state.guest_pool = pool, guests
        try:
            yield
        finally:
            app.state.connection_pool = app.state.guest_pool = None


async def use_connection_pool(request: Request):
    with bind_connection_pool(getattr(request.app.state, "connection_pool", None)):
        yield


app = FastAPI(title="Rolewatch", lifespan=lifespan,
              dependencies=[Depends(use_connection_pool, scope="function"),
                            Depends(authenticated_workspace, scope="function")])


@app.middleware("http")
async def observe_request(request: Request, call_next):
    try:
        request_id = str(UUID(request.headers.get("x-request-id", "")))
    except ValueError:
        request_id = str(uuid4())
    started = time.monotonic()
    with context(request_id=request_id):
        try:
            response = await call_next(request)
        except Exception as exc:
            request.state.reason = "database_error" if isinstance(exc, DatabaseError) else "unhandled_error"
            # The SQLSTATE names a database failure, such as 53100 for a full disk, without the statement's data.
            request.state.cause = getattr(exc, "sqlstate", None) or type(exc).__name__
            response = JSONResponse({"detail": "Internal Server Error"}, status_code=500)
        status = response.status_code
        response.headers["x-request-id"] = request_id
        event("request_completed", level="error" if status >= 500 else "info",
              method=request.method if request.method in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"} else "OTHER",
              route=getattr(request.scope.get("route"), "path", "unmatched"), status=status,
              reason=getattr(request.state, "reason", None), cause=getattr(request.state, "cause", None),
              duration_ms=round((time.monotonic() - started) * 1000))
        return response


@app.exception_handler(PaidUsageLimit)
async def provider_budget_exhausted(request: Request, exc: PaidUsageLimit):
    request.state.reason = "rate_limited"
    return JSONResponse({"detail": str(exc)}, status_code=429)


@app.exception_handler(screening_runs.RunControlError)
async def run_control_error(_request: Request, exc: screening_runs.RunControlError):
    status = {"not_found": 404, "conflict": 409}[exc.reason]
    return JSONResponse(status_code=status, content={"detail": str(exc)})


@app.exception_handler(WorkspaceBlocked)
async def workspace_blocked(_request: Request, exc: WorkspaceBlocked):
    return JSONResponse({"detail": str(exc)}, status_code=423)


@app.exception_handler(ProfileTooLarge)
async def profile_too_large(request: Request, exc: ProfileTooLarge):
    request.state.reason = "profile_too_large"
    return JSONResponse({"detail": str(exc)}, status_code=413)


@app.exception_handler(RequestValidationError)
async def observe_validation(request: Request, exc: RequestValidationError):
    request.state.reason = "validation_error"
    detail = [
        {"type": error["type"],
         "loc": error["loc"][:-1] if error["type"] == "extra_forbidden" else error["loc"],
         "msg": error["msg"].removeprefix("Value error, ")}
        for error in exc.errors()
    ]
    return JSONResponse({"detail": detail}, status_code=422)


INBOX_VISIT_GAP = "interval '30 minutes'"


class ReviewRequest(BaseModel):
    decision: Literal["accept", "yes", "no"]
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str = Field(default="", max_length=650)


class DecisionRequest(BaseModel):
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    reason: str = Field(default="", max_length=650)
    expected_status: Literal[STATUSES] | None = None


class UndoRequest(BaseModel):
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision_id: int


class PostingClickRequest(BaseModel):
    action: Literal["open", "dismiss"]


class ApplicationRequest(BaseModel):
    status: Literal[STATUSES]
    closed_at_stage: Literal[APPLICATION_STAGES] | None = None
    expected_status: Literal[STATUSES] | None = None
    expected_event_id: int | None = Field(default=None, gt=0)


class Fact(BaseModel):
    id: str = Field(min_length=1, max_length=96)
    text: str = Field(min_length=5, max_length=2000)


class Profile(BaseModel):
    facts: list[Fact] = Field(max_length=400)
    revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    languages: list[str] = Field(max_length=20)
    missing_skills: list[Term] | None = Field(default=None, max_length=80)
    work_history: list[resume.WorkRole] | None = Field(default=None, max_length=40)
    education: list[resume.Credential] | None = Field(default=None, max_length=40)
    certifications: list[resume.Credential] | None = Field(default=None, max_length=40)

    @field_validator("facts")
    @classmethod
    def unique_ids(cls, facts):
        if len({fact.id for fact in facts}) != len(facts):
            raise ValueError("Profile fact IDs must be unique")
        return facts


class SearchTargetPrompt(BaseModel):
    prompt: str = Field(default="", max_length=2000)


class BlockCompanyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    blocked: bool


@app.get("/api/health")
def health():
    with db(control=True) as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


@app.get("/api/web-bot-auth/directory")
def web_bot_auth_directory():
    """The crawler's signed public key directory, which the web app serves at its Web Bot Auth path."""
    if (directory := web_bot_auth.key_directory()) is None:
        raise HTTPException(404)
    body, headers = directory
    return Response(body, headers=headers)


@app.get(EXISTING_SESSION_PATH, response_model=SessionAdmission)
@app.get("/api/session", response_model=SessionAdmission)
def session(request: Request):
    if not pilot_enabled():
        raise HTTPException(404)
    return {"ok": True, "open_signup_completed": request.state.workspace_created and not invite_only_enabled()}


@app.get("/api/session/access", response_model=SessionAccess)
def session_access(request: Request):
    if not pilot_enabled():
        raise HTTPException(404)
    return {"is_admin": is_admin(request)}


QUEUE_FILTERS = {"applications": APPLICATIONS, "screened_out": SCREENED_OUT, "skipped": SKIPPED, "all": VISIBLE}
JOB_SORT_ORDER = "newest_at DESC NULLS LAST, recommended DESC NULLS LAST"
JOB_TIE_BREAKERS = "queue_date DESC NULLS LAST, job_date DESC NULLS LAST, id"
JOB_ORDER = f"{JOB_SORT_ORDER}, {JOB_TIE_BREAKERS}"
STATUS_CHANGED = """(SELECT e.recorded_at FROM application_events e WHERE e.job_id=j.id AND e.status=j.status
                     ORDER BY e.id DESC LIMIT 1)"""
CLOSED_STAGE = """CASE WHEN j.status IN ('Rejected','Declined') THEN
    (SELECT e.closed_at_stage FROM application_events e WHERE e.job_id=j.id AND e.status=j.status
     ORDER BY e.id DESC LIMIT 1) END"""
POSTED = """CASE WHEN pg_input_is_valid(j.posting_published, 'timestamptz')
                 THEN j.posting_published::timestamptz END"""
FOUND = """(SELECT min((SELECT r.created_at FROM runs r WHERE r.id=seen.run_id))
            FROM assessments seen WHERE seen.job_id=j.id AND seen.run_id IS NOT NULL)"""
JOB_DATE = f"COALESCE({STATUS_CHANGED}, {POSTED}, {FOUND})"
JOB_DATES = f"""
       {STATUS_CHANGED} AS status_changed_at, {POSTED} AS posted_at, {FOUND} AS found_at
"""
SKIP_REASON = f"""(
    SELECT (SELECT NULLIF(btrim(f.reason), '') FROM decision_feedback f
            WHERE f.job_id=e.job_id AND f.event_id=e.id AND f.action='skip'
            ORDER BY f.id DESC LIMIT 1)
    FROM application_events e WHERE e.job_id=j.id AND e.id NOT IN (
        SELECT id FROM ({UNDONE_DECISION_EVENTS}) undone WHERE undone.job_id=j.id
    )
    ORDER BY e.id DESC LIMIT 1
)"""
BOARD_SALARY = """CASE WHEN lower(trim(j.posting->>'salary')) NOT IN ('', 'not disclosed', 'undisclosed')
              THEN j.posting->>'salary' END"""
SALARY = f"""COALESCE({BOARD_SALARY},
              -- A quote is the pay of the text its result read.
              CASE WHEN a.description_digest=j.description_digest
                   THEN NULLIF(a.result->>'published_pay_quote', '') END)"""
# The range screening read from the pay the card shows, for the list to show in short form. An earlier version's
# result can hold a range the board has since changed.
PAY_RANGE = f"""CASE WHEN {SALARY} IS NOT NULL AND (a.version=j.current_version OR ({BOARD_SALARY}) IS NULL)
                 THEN a.result->'published_pay' END"""
ASSESSED_RESULT = f"(CASE WHEN {ASSESSED} THEN a.result END)"
ROLE_FIT = f"COALESCE({ASSESSED_RESULT}->>'primary_work', 'unclear')"
REQUIREMENTS_FIT = f"COALESCE({ASSESSED_RESULT}->>'requirements_fit', 'unknown')"
# A location screening could not read shows as unknown; the card's reason says why it was held back.
LOCATION_FIT = f"CASE WHEN {LOCATION_SCOPE} IN ('eligible', 'excluded') THEN {LOCATION_SCOPE} ELSE 'unknown' END"
# Skipped jobs are never screened again, so some keep the name this verdict had before.
PAY_FIT = """CASE a.result->>'pay_fit'
    WHEN 'at_or_above_target' THEN 'preferred_currency'
    ELSE COALESCE(a.result->>'pay_fit', 'unknown') END"""
TARGET_LEVEL_MATCH = f"""(
    NULLIF((SELECT data#>'{{criteria,target_levels}}' FROM profile), '[]'::jsonb)
    ? ({ASSESSED_RESULT}#>>'{{role_level,level}}')
)"""
# Recommended order: the rank step's score of how much the person would want the opening, fused with how close its title
# is to the nearest target title. A job still waiting for its score is last by score and keeps its place by title.
# Screening's verdicts only decide what is shown.
PREFERENCE_SCORE = f"({ASSESSED_RESULT}->>'preference_score')::int"
TITLE_CLOSENESS = """(SELECT max(similarity(j.title, target)) FROM unnest(ARRAY(
    SELECT jsonb_path_query(data, '$.criteria.titles[*]')#>>'{}' FROM profile)) target)"""
RECOMMENDED = f"""1.0 / ({RECOMMENDED_K} + rank() OVER (ORDER BY {PREFERENCE_SCORE} DESC NULLS LAST))
    + 1.0 / ({RECOMMENDED_K} + rank() OVER (ORDER BY {TITLE_CLOSENESS} DESC NULLS LAST))"""

# A JSON null records that screening rejected the posting's options. A missing key still allows board labels.
# The card carries the arrangement and place names; the web words them. `posted` marks names taken from the board's
# own label where screening placed none. A place filter is `arrangement|place`, with `|` alone for an unknown location.
WORK_LOCATION_JOIN = """
    CROSS JOIN LATERAL (SELECT a.result->'work_location' AS finding) saved
    CROSS JOIN LATERAL (SELECT ARRAY(SELECT jsonb_array_elements_text(saved.finding->'places')) AS names,
        (SELECT mode FROM (SELECT CASE WHEN saved.finding IS NOT NULL THEN saved.finding->>'arrangement'
                                       ELSE j.posting->>'workplace' END AS mode) stated
         WHERE mode IN ('remote', 'hybrid', 'onsite')) AS mode) geo
    CROSS JOIN LATERAL (SELECT
        CASE WHEN saved.finding IS DISTINCT FROM 'null'::jsonb AND cardinality(geo.names)=0 THEN ARRAY(
            SELECT trim(place) FROM unnest(string_to_array(translate(j.posting->>'location', ';', '|'), '|')) AS place
            WHERE lower(trim(place)) NOT IN
                ('', 'not disclosed', 'undisclosed', 'unknown', 'location unclear', 'remote', 'hybrid', 'on-site', 'onsite')
        ) ELSE ARRAY[]::text[] END AS names) posted
    CROSS JOIN LATERAL (SELECT
        CASE WHEN cardinality(posted.names)>0 THEN jsonb_build_object(
                 'arrangement', CASE WHEN saved.finding IS NOT NULL THEN geo.mode END,
                 'places', posted.names, 'posted', true)
             ELSE jsonb_build_object('arrangement', geo.mode, 'places', geo.names, 'posted', false) END AS card,
        CASE WHEN cardinality(posted.names)>0 THEN ARRAY(SELECT '|' || place FROM unnest(posted.names) AS place)
             ELSE ARRAY(SELECT concat(geo.mode, '|', place)
                   FROM unnest(CASE WHEN cardinality(geo.names)=0 THEN ARRAY[''] ELSE geo.names END) AS place) END AS places,
        CASE WHEN cardinality(posted.names)>0 THEN j.url
             ELSE saved.finding#>>ARRAY['evidence','source_url'] END AS source_url,
        CASE WHEN saved.finding IS DISTINCT FROM 'null'::jsonb THEN
            COALESCE(CASE WHEN cardinality(posted.names)=0 THEN saved.finding#>>ARRAY['evidence','quote'] END,
                     j.posting->>'location_evidence', j.posting->>'location') END AS evidence
    ) work_location
"""
# The location quote a user sees on a screened job, and the one a skip or restore saves.
SCREENING_LOCATION = "COALESCE(a.result#>>'{remote_evidence,quote}', work_location.evidence)"
# Why a job was screened out, as the code the web words: the setting or profile rule that decided it, `unplaced` for a
# location no rule could read, and `location` for a location exclusion saved without a rule or reason. A card with no
# code keeps the reason its screening saved.
SCREENING_CRITERION = f"""CASE
    WHEN {ASSESSED_RESULT}->>'outcome'='excluded' AND {LOCATION_SCOPE}='unread' THEN 'unplaced'
    ELSE COALESCE({ASSESSED_RESULT}->>'screening_criterion', CASE
        WHEN {LOCATION_SCOPE}='excluded' AND COALESCE({ASSESSED_RESULT}->>'reason','')='' THEN 'location' END)
END"""
# The reason a skip or restore saves, so the feedback page can word it later.
def saved_reason(job):
    result = job["result"] or {}
    return {"reason": result.get("reason") or "", "screening_criterion": job["screening_criterion"],
            "avoided_duty": (result.get("preference_conflict") or {}).get("preference")}


# Keep inferred equivalents together only in review. A decision keeps its original job ID.
def review_ads(*, same_fingerprint=False):
    terms = "split_part(j.review_fingerprint,':',1)"
    candidates = f"AND {terms}=%(terms)s" if same_fingerprint else f"""
        AND {terms} IN (
            SELECT split_part(review_fingerprint,':',1) FROM jobs
            WHERE duplicate_of IS NULL AND review_fingerprint IS NOT NULL
            GROUP BY 1 HAVING count(*)>1
        )
    """
    return f"""
    SELECT *, bool_and(undecided) OVER (PARTITION BY group_key) AS in_review
    FROM (
        SELECT j.id, j.url, j.status='Not applied yet' AS undecided,
               CASE WHEN j.restore_override IS NULL AND j.review_fingerprint IS NOT NULL
                         AND geo.mode IS NOT NULL AND cardinality(geo.names)>0
                    THEN jsonb_build_array(split_part(j.review_fingerprint,':',1),
                        COALESCE(min(CASE WHEN a.result->>'compared_posting'=j.review_fingerprint
                                          THEN a.result->>'review_content' END)
                            OVER (PARTITION BY split_part(j.review_fingerprint,':',1),
                                               split_part(j.review_fingerprint,':',2)),
                            split_part(j.review_fingerprint,':',2)), geo.mode,
                        ARRAY(SELECT DISTINCT lower(name) FROM unnest(geo.names) AS name ORDER BY lower(name)),
                        CASE WHEN geo.mode<>'remote' THEN j.posting->>'location_evidence' END,
                        {LOCATION_SCOPE})::text
                    ELSE j.id END AS group_key
        {JOBS} {WORK_LOCATION_JOIN}
        WHERE {CANONICAL_JOB} AND j.review_fingerprint IS NOT NULL {candidates}
          AND (({TO_REVIEW}) OR ({DECIDED}))
    ) variants
"""
REVIEW_AD_JOIN = f"LEFT JOIN ({review_ads()}) review_ad ON review_ad.id=j.id"
REVIEW_GROUP_KEY = "COALESCE(review_ad.group_key,j.id)"
INBOX_FILTER = f"{TO_REVIEW} AND review_ad.in_review IS DISTINCT FROM false"

POSTING_STATUS = f"""CASE WHEN j.status=ANY({sql.Literal(list(APPLICATION_STAGES)).as_string()}) AND {POSTING_CLOSED}
    THEN CASE WHEN j.status='Submitted' THEN 'Closed' ELSE 'Posting closed' END
END"""

JOB_CARD_COLUMNS = f"""
       j.id,j.title,j.company,j.url,work_location.card AS work_location,
       {SALARY} AS salary, {PAY_RANGE} AS pay, j.status,j.next_action, {CLOSED_STAGE} AS closed_at_stage,
       {POSTING_STATUS} AS posting_status,
       j.posting->>'application_url' AS application_url,
       CASE WHEN a.version=j.current_version AND a.state IN ('queued','running','error') THEN a.state
            ELSE COALESCE(a.result->>'outcome', a.state, 'unassessed') END AS outcome,
       CASE WHEN {ASSESSED_RESULT} IS NOT NULL OR {LOCATION_SCOPE} IN ('eligible','excluded') THEN jsonb_build_object(
            'role', {ROLE_FIT}, 'requirements', {REQUIREMENTS_FIT}, 'location', {LOCATION_FIT},
            'pay', CASE WHEN {ASSESSED} THEN {PAY_FIT} ELSE 'unknown' END) END AS fit,
       {SCREENING_CRITERION} AS screening_criterion,
       {ASSESSED_RESULT}#>>'{{preference_conflict,preference}}' AS avoided_duty,
       COALESCE({ASSESSED_RESULT}->>'reason', '') AS reason,
       COALESCE({REVIEW_PENDING}, false) AS review_pending,
       COALESCE(({SCREENED_OUT}), false) AS screened_out,
       (j.restore_override IS NOT NULL) AS restored, j.current_version AS version,
       COALESCE(a.version<>j.current_version,false) AS previous_assessment,
       CASE WHEN {LOCATION_SCOPE}='excluded' THEN 'geography'
            ELSE a.result->>'screening_stage' END AS screening_stage
"""


def job_filters(status: list[str] = Query(default=[]),
                title: list[str] = Query(default=[]), place: list[str] = Query(default=[]),
                queue: Literal["review", "applications", "all", "screened_out", "skipped"] = "all",
                q: str = "", pay: Literal["published", "undisclosed"] | None = None,
                eligibility: Literal["eligible", "unknown", "excluded"] | None = None,
                days: Literal["7", "30"] | None = None):
    if any(value not in (*STATUSES, "Ready to review", "Needs review", "Restored", "Screened out",
                         "Closed") for value in status):
        raise HTTPException(422, "Unknown job status")
    return {"status": status, "title": title, "place": place,
            "days": days, "queue": queue, "q": q.strip(), "pay": pay, "eligibility": eligibility}


def job_choices(params, *, ordered: bool = False):
    entry_date = f", {JOB_DATE} AS job_date" if ordered or params["days"] else ""
    date_filter = "WHERE job_date >= now() - make_interval(days => %(days)s::int)" if params["days"] else ""
    order_columns = f""",
                CASE WHEN %(sort)s='newest' THEN COALESCE({POSTED}, {FOUND}) END AS newest_at,
                CASE %(queue)s WHEN 'applications' THEN {STATUS_CHANGED} WHEN 'review' THEN {FOUND} END AS queue_date,
                {RECOMMENDED if params["recommended"] else "NULL::numeric"} AS recommended
    """ if ordered else ""
    review = params["queue"] == "review"
    group_key = REVIEW_GROUP_KEY if review else "j.id"
    review_join = REVIEW_AD_JOIN if review else ""
    queue_filter = INBOX_FILTER if review else QUEUE_FILTERS[params["queue"]]
    return f"""
        entries AS (
            SELECT j.id, j.title, {group_key} AS group_key,
                j.posting->>'application_url' IS NOT NULL AS can_apply,
                CASE WHEN %(queue)s='review' AND j.restore_override IS NOT NULL THEN 'Restored'
                     WHEN %(queue)s='screened_out' THEN 'Screened out'
                     WHEN {NEEDS_REVIEW} THEN 'Needs review'
                     WHEN j.status='Submitted' THEN COALESCE(({POSTING_STATUS}), j.status)
                     WHEN %(queue)s='review' THEN 'Ready to review' ELSE j.status END AS display_status,
                work_location.places
                {entry_date}{order_columns}
            {JOBS} {review_join} {WORK_LOCATION_JOIN} WHERE {CANONICAL_JOB} AND ({queue_filter})
              AND (%(eligibility)s::text IS NULL OR %(eligibility)s =
                   CASE {LOCATION_SCOPE} WHEN 'eligible' THEN 'eligible' WHEN 'excluded' THEN 'excluded' ELSE 'unknown' END)
              AND strpos(lower(j.title || ' ' || j.company), lower(%(q)s)) > 0
              AND (%(pay)s::text IS NULL OR ({SALARY} IS NOT NULL) = (%(pay)s='published'))
        ), choices AS (
            SELECT *,
                (cardinality(%(title)s::text[]) = 0 OR title = ANY(%(title)s)) AS title_ok,
                (cardinality(%(place)s::text[]) = 0 OR places && %(place)s) AS place_ok,
                (cardinality(%(status)s::text[]) = 0 OR display_status = ANY(%(status)s)) AS status_ok
            FROM entries {date_filter}
        )
    """


@app.get("/api/jobs/browse", response_model=JobBrowse)
def browse_jobs(limit: int = Query(100, ge=1, le=250), offset: int = Query(0, ge=0),
                sort: Literal["recommended", "newest"] = "recommended",
                params: dict = Depends(job_filters)):
    recommended = params["queue"] == "review" and sort == "recommended"
    params.update(limit=limit + 1, offset=offset, sort=sort, recommended=recommended)
    skip_reason_column = f", COALESCE({SKIP_REASON}, '') AS skip_reason" if params["queue"] == "skipped" else ""
    group_selection = "DISTINCT ON (group_key)" if params["queue"] == "review" else ""
    group_order = f"ORDER BY group_key, {JOB_SORT_ORDER}, can_apply DESC, {JOB_TIE_BREAKERS}" if group_selection else ""
    with db() as conn:
        rows = conn.execute(f"""
        WITH {job_choices(params, ordered=True)}, matching AS (
            SELECT {group_selection} id, job_date, newest_at, queue_date, recommended
            FROM choices WHERE title_ok AND place_ok AND status_ok
            {group_order}
        ), page AS (
            SELECT * FROM matching ORDER BY {JOB_ORDER} LIMIT %(limit)s OFFSET %(offset)s
        ), cards AS (
            SELECT {JOB_CARD_COLUMNS}, {JOB_DATES}, newest_at, recommended, queue_date, job_date{skip_reason_column}
            {JOBS} JOIN page ON page.id=j.id {WORK_LOCATION_JOIN}
        )
        SELECT (SELECT revision::text FROM inbox_revision) AS inbox_revision,
               COALESCE(jsonb_agg(to_jsonb(cards) - ARRAY['newest_at','recommended','queue_date','job_date']
                   ORDER BY {JOB_ORDER}), '[]'::jsonb) AS jobs
        FROM cards
        """, params).fetchone()

    jobs = rows["jobs"]
    return {"jobs": jobs[:limit], "has_more": len(jobs) > limit, "inbox_revision": rows["inbox_revision"]}


JOB_QUEUE_COUNTS = f"""
    SELECT review, applications, screened_out, skipped
    FROM (
        SELECT count(DISTINCT {REVIEW_GROUP_KEY}) FILTER (WHERE {INBOX_FILTER}) AS review,
               count(*) FILTER (WHERE {SCREENED_OUT}) AS screened_out
        {JOBS} {REVIEW_AD_JOIN}
        WHERE {CANONICAL_JOB} AND {INBOX_CANDIDATE}
    ) inbox
    CROSS JOIN (
        SELECT count(*) FILTER (WHERE {APPLICATIONS}) AS applications,
               count(*) FILTER (WHERE {SKIPPED}) AS skipped
        FROM jobs j
        WHERE {CANONICAL_JOB} AND {DECIDED}
    ) decisions
"""


@app.get("/api/jobs/metadata", response_model=JobQueueCounts | JobMetadata)
def jobs_metadata(scope: Literal["filtered", "queues"],
                  params: dict = Depends(job_filters)):
    with db() as conn:
        if scope == "queues":
            return {"totals": conn.execute(JOB_QUEUE_COUNTS).fetchone()}

        rows = conn.execute(f"""
        WITH {job_choices(params)}, counts AS (
            -- Each facet counts the jobs that pass the other two filters.
            SELECT facet, value, count(DISTINCT group_key) FILTER (WHERE compatible) AS count
            FROM choices CROSS JOIN LATERAL (
                SELECT 'title' AS facet, title AS value, place_ok AND status_ok AS compatible
                UNION ALL SELECT 'place', unnest(places), title_ok AND status_ok
                UNION ALL SELECT 'status', display_status, title_ok AND place_ok
            ) options
            GROUP BY facet, value
        )
        SELECT (SELECT count(DISTINCT group_key) FROM choices WHERE title_ok AND place_ok AND status_ok) AS total,
               (SELECT COALESCE(jsonb_agg(counts ORDER BY count DESC, lower(value), value), '[]'::jsonb)
                FROM counts) AS facets
        """, params).fetchone()
    facets = {name: [] for name in ("title", "place", "status")}
    for option in rows.pop("facets"):
        facets[option.pop("facet")].append(option)
    return {**rows, "facets": facets}


def screening_evidence(result, location_scope, location_evidence):
    evidence = result.get("evidence") or []
    if not evidence and location_scope == "excluded" and location_evidence:
        return [{"quote": location_evidence, "fact_ids": []}]
    return evidence


@app.get("/api/jobs/{job_id}", response_model=JobDetail)
def detail(job_id: str):
    with db() as conn:
        job = job_detail(conn, job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return job


def job_detail(conn, job_id):
    job = conn.execute(
        f"""SELECT {JOB_CARD_COLUMNS}, {JOB_DATES},
                   {JOB_TEXT} AS description,
                   j.posting_clicked_at, j.application_prompt_dismissed,
                   (SELECT max(id) FROM application_events WHERE job_id=j.id) AS application_event_id,
                   CASE WHEN j.status='Not applied yet' AND j.review_fingerprint IS NOT NULL AND EXISTS (
                       SELECT 1 FROM jobs other WHERE other.id<>j.id AND other.duplicate_of IS NULL
                         AND other.review_fingerprint IS NOT NULL
                         AND split_part(other.review_fingerprint,':',1)=split_part(j.review_fingerprint,':',1)
                   ) THEN j.review_fingerprint END AS review_fingerprint,
                   CASE WHEN j.posting->>'tracker_import' IS DISTINCT FROM 'true'
                          OR j.url IS DISTINCT FROM j.posting->>'application_url' THEN NULLIF(j.url,'') END AS posting_url,
                   a.result#>>'{{employer_evidence,quote}}' AS hq_evidence,
                   a.result#>>'{{employer_evidence,source_url}}' AS hq_source, j.restore_override AS restored_screening,
                   {ON_BOARD} AS has_live_source,
                   EXISTS (SELECT FROM index_job_openings x
                           JOIN rolewatch_index.posting_presence p ON p.opening_id=x.opening_id AND p.present
                           WHERE x.job_id=j.id GROUP BY x.opening_id
                           -- The daily Workday dataset left out every live copy. It stays visible until a read of
                           -- our own checks it or the third file in a row leaves it out.
                           HAVING bool_and(p.feed_missing_since IS NOT NULL)) AS may_be_closed,
                   ({JOB_OPENINGS} SELECT max(closed_at) FROM lineage WHERE state='closed') AS posting_closed_at,
                   (current_assessment.version IS NOT NULL) AS has_current_assessment,
                   {LOCATION_SCOPE} AS location_scope, work_location.source_url AS location_source,
                   work_location.evidence AS location_evidence, {SCREENING_LOCATION} AS screening_location,
                   {TARGET_LEVEL_MATCH} AS matches_target_level,
                   CASE WHEN {REVIEW_PENDING} THEN current_assessment.result->>'review_question'
                        ELSE a.result->>'review_question' END AS review_question,
                   CASE WHEN {CURRENT_PROFILE_QUESTION} AND NOT EXISTS (
                       SELECT FROM profile WHERE data->'facts' @> jsonb_build_array(jsonb_build_object('id', {QUESTION_FACT_ID}))
                   ) THEN a.result->'profile_question' END AS profile_question,
                   COALESCE(a.result, '{{}}') AS result {JOBS} {WORK_LOCATION_JOIN} WHERE j.id=%(id)s AND {CANONICAL_JOB}""",
        {"id": job_id}).fetchone()
    if not job:
        return None
    result = job.pop("result")
    if job["description"] is not None:
        job["description"] = index_text.decode(conn, bytes(job["description"]))
    if not job["posting_status"]:
        job["posting_closed_at"] = None  # Only an application whose posting closed shows the date.
    fingerprint = job.pop("review_fingerprint")
    if fingerprint:
        ads = conn.execute(f"""WITH ads AS ({review_ads(same_fingerprint=True)})
                               SELECT ad.id, alternate.title, alternate.posting->>'location' AS location
                               FROM ads ad JOIN ads selected USING (group_key)
                               JOIN jobs alternate ON alternate.id=ad.id
                               WHERE selected.id=%(id)s AND ad.in_review AND ad.id<>%(id)s
                               ORDER BY ad.url, ad.id""",
                           {"terms": fingerprint.split(":", 1)[0], "id": job_id}).fetchall()
        job["alternate_postings"] = ads
    evidence = screening_evidence(result, job["location_scope"], job.pop("screening_location"))
    matches_target = job.pop("matches_target_level")
    role_level = {**result["role_level"], "matches_target": matches_target} if matches_target is not None else None
    return {**job, "evidence": evidence, "profile_facts": result.get("profile_facts", []),
            "uncertainties": result.get("uncertainties", []), "unknowns": result.get("unknowns", []),
            "role_level": role_level}


def record_decision(conn, job_id, version, action, source, reason, evidence):
    row = conn.execute("""
        INSERT INTO decision_feedback(job_id,version,action,source,reason,evidence,event_id)
        VALUES (%s,%s,%s,%s,%s,%s,(SELECT max(id) FROM application_events WHERE job_id=%s))
        RETURNING id""", (job_id, version, action, source, reason, Jsonb(evidence), job_id)).fetchone()
    return row["id"]


@app.post("/api/jobs/{job_id}/skip", response_model=Skipped)
def skip(job_id: str, request: DecisionRequest):
    with db() as conn:
        job = conn.execute(
            f"""SELECT j.current_version, j.status, a.result, {LOCATION_SCOPE} AS location_scope,
                       {SCREENING_CRITERION} AS screening_criterion, {SCREENING_LOCATION} AS location
                {JOBS} {WORK_LOCATION_JOIN} WHERE j.id=%(id)s AND {CANONICAL_JOB} FOR UPDATE OF j""",
            {"id": job_id}).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        if job["current_version"] != request.version or job["status"] != (request.expected_status or "Not applied yet") or job["status"] == "Decided not to apply":
            raise HTTPException(409, "This job has changed. Refresh and try again.")
        result = job["result"] or {}
        quotes = screening_evidence(result, job["location_scope"], job["location"])
        if request.reason == "target-level-mismatch" and (quote := (result.get("role_level") or {}).get("quote")):
            if not any(item["quote"] == quote for item in quotes):
                quotes = [*quotes, {"quote": quote, "fact_ids": []}]
        evidence = {**saved_reason(job), "evidence": quotes, "previous_status": job["status"]}
        record_status(conn, job_id, "Decided not to apply")
        decision_id = record_decision(conn, job_id, request.version, "skip", "review", request.reason, evidence)
    return {"skipped": True, "decision_id": decision_id}


@app.get("/api/screening-feedback", response_model=ScreeningFeedback)
def feedback():
    with db() as conn:
        entries = conn.execute(
            f"""SELECT f.id, f.action, f.source, f.reason, f.evidence, f.created_at, j.id AS job_id, j.title, j.company
                FROM (SELECT *, lead(action) OVER (PARTITION BY job_id ORDER BY id) AS next_action
                      FROM decision_feedback) f JOIN jobs j ON j.id=f.job_id
                WHERE {CANONICAL_JOB} AND f.next_action IS DISTINCT FROM 'undo' AND f.reason <> '' ORDER BY f.created_at DESC, f.id DESC""").fetchall()
    return {"entries": entries}


@app.post("/api/jobs/{job_id}/restore", response_model=Restored)
def restore(job_id: str, request: DecisionRequest):
    params = {"id": job_id}
    with db() as conn:
        job = conn.execute(
            f"""SELECT j.current_version, j.status, j.restore_override, ({SCREENED_OUT}) AS eligible,
                       ({NOT_BLOCKED}) AS employer_allowed,
                       {LOCATION_SCOPE} AS location_scope, {SCREENING_CRITERION} AS screening_criterion,
                       {SCREENING_LOCATION} AS location, a.result
                {JOBS} {WORK_LOCATION_JOIN} WHERE j.id=%(id)s AND {CANONICAL_JOB} FOR UPDATE OF j""", params).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        if job["current_version"] != request.version or (request.expected_status and job["status"] != request.expected_status):
            raise HTTPException(409, "This job has changed. Refresh and try again.")
        if not job["employer_allowed"]:
            raise HTTPException(409, "Unblock this employer in Search preferences before restoring the job.")

        result = job["result"] or {}
        geography = job["location_scope"] == "excluded"
        evidence = screening_evidence(result, job["location_scope"], job["location"])
        snapshot = {"version": request.version, "outcome": result.get("outcome") or "excluded", **saved_reason(job),
                    "evidence": evidence, "screening_stage": "geography" if geography else result.get("screening_stage")}
        previous = job["restore_override"]
        if job["status"] == "Decided not to apply":
            source = "skipped"
            original = previous or (snapshot if geography or result.get("outcome") == "excluded" else {})
            override = {**original, "restored_from": "skipped"}
            feedback = {"previous_override": previous, "reason": result.get("reason", ""), "evidence": evidence}
            record_status(conn, job_id, "Not applied yet")
        elif job["eligible"]:
            source = "screened"
            override = feedback = snapshot
        elif previous and previous.get("version") == request.version:
            return {"restored": True}
        else:
            raise HTTPException(409, "This job is no longer screened out. Refresh the job.")
        conn.execute("UPDATE jobs SET restore_override=%s WHERE id=%s", (Jsonb(override), job_id))
        decision_id = record_decision(conn, job_id, request.version, "restore", source, request.reason, feedback)
    return {"restored": True, "decision_id": decision_id}


@app.post("/api/jobs/{job_id}/undo")
def undo(job_id: str, request: UndoRequest):
    with db() as conn:
        job = conn.execute(f"SELECT j.current_version, j.status, j.restore_override FROM jobs j WHERE j.id=%(id)s AND {CANONICAL_JOB} FOR UPDATE", {"id": job_id}).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        decision = conn.execute("SELECT *, (SELECT max(id) FROM application_events WHERE job_id=%s) AS current_event FROM decision_feedback WHERE job_id=%s ORDER BY id DESC LIMIT 1", (job_id, job_id)).fetchone()
        stale = not decision or (
            decision["id"] != request.decision_id
            or job["current_version"] != request.version
            or decision["version"] != request.version
            or decision["event_id"] != decision["current_event"]
        )
        if stale:
            raise HTTPException(409, "This job has changed. Refresh and try again.")
        if decision["action"] == "skip" and job["status"] == "Decided not to apply":
            previous_status = decision["evidence"].get("previous_status", "Not applied yet")
            closed_at_stage = None
            if previous_status in CLOSED_APPLICATION_STATUSES:
                prior = conn.execute("""SELECT status, closed_at_stage FROM application_events
                    WHERE job_id=%s AND id<%s ORDER BY id DESC LIMIT 1""", (job_id, decision["event_id"])).fetchone()
                if prior and prior["status"] == previous_status:
                    closed_at_stage = prior["closed_at_stage"]
            record_status(conn, job_id, previous_status, closed_at_stage=closed_at_stage)
        elif decision["action"] == "restore" and job["status"] == "Not applied yet":
            if decision["source"] == "skipped":
                previous = decision["evidence"].get("previous_override")
                conn.execute("UPDATE jobs SET restore_override=%s WHERE id=%s", (Jsonb(previous) if previous is not None else None, job_id))
                record_status(conn, job_id, "Decided not to apply")
            elif decision["source"] == "screened" and job["restore_override"] == decision["evidence"]:
                conn.execute("UPDATE jobs SET restore_override=NULL WHERE id=%s", (job_id,))
            else:
                raise HTTPException(409, "This job has changed. Refresh and try again.")
        else:
            raise HTTPException(409, "This job has changed. Refresh and try again.")
        record_decision(conn, job_id, request.version, "undo", decision["source"], "", {})
    return {"undone": True}


@app.post("/api/jobs/{job_id}/review")
def review(job_id: str, request: ReviewRequest):
    with db() as conn:
        if request.decision == "accept":
            if screening_runs.accept_review(conn, job_id, request.version, request.note):
                return {"accepted": True}
        else:
            if screening_runs.answer_profile_question(conn, job_id, request.version, request.decision):
                return {"queued": True}
    raise HTTPException(409, "This version no longer needs a review. Refresh the job.")


@app.patch("/api/jobs/{job_id}/posting-click")
def update_posting_click(job_id: str, request: PostingClickRequest):
    with db() as conn:
        if request.action == "open":
            updated = conn.execute(f"""
                UPDATE jobs j SET posting_clicked_at=COALESCE(j.posting_clicked_at, now()),
                                  posting_first_opened_at=COALESCE(j.posting_first_opened_at, now())
                WHERE j.id=%s AND {CANONICAL_JOB} AND j.status='Not applied yet'
            """, (job_id,))
        else:
            updated = conn.execute(f"""
                UPDATE jobs j SET application_prompt_dismissed=true
                WHERE j.id=%s AND {CANONICAL_JOB} AND j.status='Not applied yet'
                  AND j.posting_clicked_at IS NOT NULL
            """, (job_id,))
        if not updated.rowcount:
            raise HTTPException(404, "Job not found")
    return {"saved": True}


@app.patch("/api/jobs/{job_id}/application", response_model=ApplicationSaved)
def application(job_id: str, request: ApplicationRequest):
    stage = request.model_dump(include={"closed_at_stage"}, exclude_unset=True)
    if stage and request.status not in CLOSED_APPLICATION_STATUSES:
        raise HTTPException(422, "A closing stage requires a rejected or declined application.")
    with db() as conn:
        found = conn.execute(f"SELECT j.status FROM jobs j WHERE j.id=%(id)s AND {CANONICAL_JOB} FOR UPDATE",
                             {"id": job_id}).fetchone()
        if not found:
            raise HTTPException(404, "Job not found")
        if request.expected_status is not None and found["status"] not in (request.expected_status, request.status):
            raise HTTPException(409, "Job status changed. Review the current status and try again.")
        if "expected_event_id" in request.model_fields_set:
            latest = conn.execute(
                "SELECT max(id) AS id FROM application_events WHERE job_id=%s", (job_id,),
            ).fetchone()["id"]
            if latest != request.expected_event_id:
                raise HTTPException(409, "Job status changed. Review the current status and try again.")
        event_id = record_status(conn, job_id, request.status, **stage)
    return {"status": request.status, "event_id": event_id}


@app.get("/api/stats/applications")
def application_report(days: application_stats.Days = "90"):
    with db() as conn:
        return application_stats.application_report(conn, days)


@app.get("/api/stats/skills")
def skill_report(days: application_stats.Days = "90"):
    with db() as conn:
        return application_stats.skill_report(conn, days)


@app.post("/api/stats/skills")
def analyze_application_skills(days: application_stats.Days = "90"):
    with application_stats.skill_analysis_lock() as acquired:
        if not acquired:
            raise HTTPException(409, "Skill analysis is already running. Try again when it finishes.")
        with db() as conn:
            facts, missing, fingerprint = application_stats.skill_profile(conn)
            pending = application_stats.pending_postings(conn, days, fingerprint)
        jobs = pending[:application_stats.BATCH_SIZE]
        if not jobs:
            return {"saved": 0, "more": False}
        if not facts:
            raise HTTPException(422, "Add saved experience in Profile before comparing skills.")
        if not model_configured():
            raise HTTPException(503, "Skill analysis is currently unavailable.")
        try:
            with stage("application_skills", provider="model"):
                findings = application_stats.analyze_postings(jobs, facts, missing)
        except (OpenAIError, ModelRefusalError, ValueError) as exc:
            raise HTTPException(502, "Could not analyze these postings. Try again to continue.") from exc
        with db() as conn:
            saved = application_stats.save_skill_results(conn, jobs, fingerprint, findings)
    if saved < len(findings):
        error = "Applications or profile evidence changed. Try again to continue."
    elif len(findings) < len(jobs):
        error = "Some posting evidence could not be verified. Try again to continue."
    else:
        return {"saved": saved, "more": len(pending) > len(jobs)}
    return {"saved": saved, "more": False, "analysis_error": error}


RUN_SOURCE_FAILURES = f"""(SELECT COALESCE(jsonb_agg(DISTINCT jsonb_build_object(
    'name', name, 'error', CASE WHEN category IS NULL OR category NOT IN ('rate_limited','{EXA_QUOTA_ERROR}','{OPENAI_QUOTA_ERROR}') THEN error END,
    'category', COALESCE(category, 'failed')) ||
    CASE WHEN stage IS NOT NULL THEN jsonb_build_object('stage', stage) ELSE '{{}}'::jsonb END), '[]') FROM (
    SELECT s.name,s.error,s.category,s.stage
    FROM run_steps s
    WHERE s.workspace_id=r.workspace_id AND s.run_id=r.id AND s.state IN ('error','partial')
) failures)"""


def require_admin(request: Request):
    if not is_admin(request):
        raise HTTPException(403, "This page is only available to the Rolewatch admin.")


class ProductFeedback(BaseModel):
    submission_id: UUID
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000,
                                               pattern=r"^[^\x00]+$")]


@app.post("/internal/product-feedback", status_code=201)
def submit_product_feedback(feedback: ProductFeedback):
    with db(control=True) as conn:
        # The seen marker relies on feedback IDs being committed in order.
        conn.execute("LOCK TABLE rolewatch_control.product_feedback IN SHARE ROW EXCLUSIVE MODE")
        conn.execute("""
            INSERT INTO rolewatch_control.product_feedback (submission_id, message) VALUES (%s, %s)
            ON CONFLICT (submission_id) DO NOTHING
        """, (feedback.submission_id, feedback.message))
    return {"ok": True}


@app.get("/api/admin/product-feedback", dependencies=[Depends(require_admin)], response_model=ProductFeedbackPage)
def admin_product_feedback(request: Request, before: int = Query(default=2**63 - 1, gt=0, le=2**63 - 1)):
    with db(control=True, read_snapshot=True) as conn:
        entries = conn.execute("""
            SELECT id, message, received_at FROM rolewatch_control.product_feedback
            WHERE id < %s ORDER BY id DESC LIMIT 26
        """, (before,)).fetchall()
        new_count = _new_feedback_count(conn, request.state.auth_subject)
    return {"entries": entries[:25], "next_before": entries[24]["id"] if len(entries) > 25 else None,
            "new_count": new_count}


def _new_feedback_count(conn, subject):
    return conn.execute("""
        SELECT count(*) AS total FROM rolewatch_control.product_feedback
        WHERE id > (SELECT product_feedback_seen_id FROM rolewatch_control.workspaces WHERE auth_subject = %s)
    """, (subject,)).fetchone()["total"]


class ProductFeedbackSeen(BaseModel):
    through_id: Annotated[int, Field(gt=0, le=2**63 - 1)]


@app.put("/api/admin/product-feedback/seen", dependencies=[Depends(require_admin)],
         response_model=ProductFeedbackCount)
def mark_product_feedback_seen(request: Request, seen: ProductFeedbackSeen):
    subject = request.state.auth_subject
    with db(control=True) as conn:
        updated = conn.execute("""
            UPDATE rolewatch_control.workspaces
            SET product_feedback_seen_id = GREATEST(product_feedback_seen_id, %(through_id)s)
            WHERE auth_subject = %(subject)s AND EXISTS (
                SELECT 1 FROM rolewatch_control.product_feedback WHERE id = %(through_id)s
            )
        """, {"through_id": seen.through_id, "subject": subject})
        if not updated.rowcount:
            raise HTTPException(404, "Feedback message not found.")
        return {"new_count": _new_feedback_count(conn, subject)}


class WorkspaceInvitationRequest(BaseModel):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=254)]


class PilotInviteRequest(WorkspaceInvitationRequest):
    source: str | None = None


@app.post("/internal/invite-requests", status_code=201)
def request_pilot_invitation(invitation: PilotInviteRequest):
    if not pilot_enabled() or not invite_only_enabled():
        raise HTTPException(404)
    try:
        record_invite_request(invitation.email, invitation.source)
    except ValueError:
        raise HTTPException(422, "Enter a valid email address.") from None
    return {"ok": True}


class WorkspaceInvitationApproval(WorkspaceInvitationRequest):
    send_email: bool = False


class PendingWorkspaceInvitation(WorkspaceInvitationRequest):
    approved_at: AwareDatetime | None


class WorkspaceInvitationEmail(PendingWorkspaceInvitation):
    resend_if_sent_at: AwareDatetime | None = None


PENDING_INVITATION_MISSING = "This invitation is no longer pending."


def _email_workspace_invitation(email, approved_at, resend_if_sent_at=None):
    with db(control=True) as conn:
        pending = conn.execute("""
            SELECT i.email_sent_at FROM rolewatch_control.invitations i
            WHERE i.email=%s AND i.accepted_by IS NULL AND i.approved_at IS NOT DISTINCT FROM %s
              AND NOT EXISTS (SELECT 1 FROM rolewatch_control.workspaces w WHERE w.email=i.email)
            FOR UPDATE
        """, (email, approved_at)).fetchone()
        if pending is None:
            raise HTTPException(404, PENDING_INVITATION_MISSING)
        if _pilot_at_capacity(conn, open_signup_cap()):
            return {"email": email, "status": "waiting_for_capacity"}
        sent_at = pending["email_sent_at"]
        if sent_at is None and resend_if_sent_at is not None:
            raise HTTPException(409, "Send the invitation before resending it.")
        if sent_at != resend_if_sent_at:
            return {"email": email, "status": "ready", "email_sent": True}
        sent = send_invitation_email(email, delivery_version=sent_at or approved_at)
        if sent:
            conn.execute("UPDATE rolewatch_control.invitations SET email_sent_at=clock_timestamp() WHERE email=%s", (email,))
    return {"email": email, "status": "ready", "email_sent": sent}


@app.post("/api/admin/invitations/approve", dependencies=[Depends(require_admin)], response_model=Invitation)
def invite_workspace_user(invitation: WorkspaceInvitationApproval):
    try:
        result = allow_workspace_email(invitation.email)
    except ValueError:
        raise HTTPException(422, "Enter a valid email address.") from None
    approved_at = result.pop("approved_at", None)
    if invitation.send_email and result["status"] == "ready":
        return _email_workspace_invitation(result["email"], approved_at)
    return result


@app.post("/api/admin/invitations/email", dependencies=[Depends(require_admin)], response_model=Invitation)
def email_pending_invitation(invitation: WorkspaceInvitationEmail):
    try:
        email = _normalize_invite_email(invitation.email)
    except ValueError:
        raise HTTPException(422, "Enter a valid email address.") from None
    return _email_workspace_invitation(email, invitation.approved_at, invitation.resend_if_sent_at)


@app.post("/api/admin/invitations/cancel", dependencies=[Depends(require_admin)], response_model=InvitationCanceled)
def cancel_invitation(invitation: PendingWorkspaceInvitation):
    try:
        canceled = cancel_workspace_invitation(invitation.email, invitation.approved_at)
    except ValueError:
        raise HTTPException(422, "Enter a valid email address.") from None
    if not canceled:
        raise HTTPException(404, PENDING_INVITATION_MISSING)
    return {"canceled": True}


@app.post("/api/admin/invite-requests/decline", dependencies=[Depends(require_admin)],
          response_model=InviteRequestDeclined)
def decline_workspace_invitation_request(invitation: WorkspaceInvitationRequest):
    try:
        declined = decline_invite_request(invitation.email)
    except ValueError:
        raise HTTPException(422, "Enter a valid email address.") from None
    if not declined:
        raise HTTPException(404, "There is no pending request for this email address.")
    return {"declined": True}


@app.get("/api/admin/workspaces", dependencies=[Depends(require_admin)], response_model=AdminOverview)
def admin_workspaces(request: Request):
    with db(control=True, read_snapshot=True) as conn:
        workspaces = conn.execute(f"""
            WITH usage AS (
                SELECT workspace_id,
                       sum(calls) FILTER (WHERE provider='openai')::bigint AS openai_calls,
                       sum(input_tokens)::bigint AS input_tokens,
                       sum(output_tokens)::bigint AS output_tokens,
                       sum(estimated_dollars) FILTER (WHERE provider='openai') AS openai_estimated_dollars,
                       sum(calls) FILTER (WHERE provider='exa')::bigint AS exa_calls,
                       sum(estimated_dollars) FILTER (WHERE provider='exa') AS exa_estimated_dollars
                FROM rolewatch_control.provider_usage
                GROUP BY workspace_id
            ), matches AS (
                SELECT a.workspace_id, count(*) AS total
                FROM assessments a JOIN runs r ON r.workspace_id=a.workspace_id AND r.id=a.run_id
                WHERE r.kind='search' AND {MATCH}
                GROUP BY a.workspace_id
            ), job_counts AS (
                SELECT j.workspace_id,
                       count(*) FILTER (WHERE j.posting_first_opened_at IS NOT NULL) AS opened_posts,
                       count(*) FILTER (WHERE {APPLICATIONS}) AS applications,
                       count(*) FILTER (WHERE {SKIPPED}) AS skipped
                FROM jobs j WHERE {CANONICAL_JOB} AND (j.posting_first_opened_at IS NOT NULL OR ({DECIDED}))
                GROUP BY j.workspace_id
            ), actions AS (
                SELECT DISTINCT ON (workspace_id) workspace_id,
                       jsonb_build_object('admin_subject', admin_subject, 'reason', reason,
                                          'recorded_at', recorded_at, 'blocked', blocked) AS latest
                FROM rolewatch_control.workspace_admin_actions
                ORDER BY workspace_id, id DESC
            )
            SELECT w.id, w.auth_subject, w.email, w.joined_at, w.last_activity_at, w.blocked_at, w.invite_source,
                   w.auth_subject=%s AS is_self,
                   COALESCE(u.openai_calls,0) AS openai_calls,
                   COALESCE(u.input_tokens,0) AS input_tokens,
                   COALESCE(u.output_tokens,0) AS output_tokens,
                   u.openai_estimated_dollars, COALESCE(u.exa_calls,0) AS exa_calls, u.exa_estimated_dollars,
                   COALESCE(m.total,0) AS matches, COALESCE(jc.opened_posts,0) AS opened_posts,
                   COALESCE(jc.applications,0) AS applications, COALESCE(jc.skipped,0) AS skipped,
                   actions.latest AS last_admin_action
            FROM rolewatch_control.workspaces w
            LEFT JOIN usage u ON u.workspace_id=w.id
            LEFT JOIN matches m ON m.workspace_id=w.id
            LEFT JOIN job_counts jc ON jc.workspace_id=w.id
            LEFT JOIN actions ON actions.workspace_id=w.id
            WHERE w.id<>%s
            ORDER BY w.joined_at DESC NULLS LAST, w.auth_subject
        """, (request.state.auth_subject, INDEX_WORKSPACE_ID)).fetchall()
        day = datetime.now(UTC).date()
        spent_today, background_today = spend_today(conn, day)
        ceiling, background_ceiling = daily_ceilings(day)
        pending_invitations = conn.execute("""
            SELECT i.email, i.approved_at, i.email_sent_at, r.source
            FROM rolewatch_control.invitations i
            LEFT JOIN rolewatch_control.invite_requests r USING (email)
            WHERE i.accepted_by IS NULL AND NOT EXISTS (
                SELECT 1 FROM rolewatch_control.workspaces w WHERE w.email=i.email
            ) ORDER BY i.email
        """).fetchall()
        invite_requests = conn.execute(f"""
            SELECT r.email, r.requested_at, r.source FROM rolewatch_control.invite_requests r
            WHERE {PENDING_INVITE_REQUEST}
            ORDER BY r.requested_at, r.email
        """).fetchall()
        seats = occupied_seats(conn)
    return {
        "workspaces": workspaces,
        "invite_requests": invite_requests,
        "invite_only": invite_only_enabled(),
        "occupied_seats": seats,
        "workspace_limit": open_signup_cap(),
        "invitations": pending_invitations,
        # Settled and in-flight dollars of the UTC day against the inference ceilings.
        "spend": {"today": float(spent_today), "ceiling": float(ceiling),
                  "background": float(background_today), "background_ceiling": float(background_ceiling)},
    }


# The newest index crawls, with what each read so far. A running crawl has no summary yet. The limit applies
# before the steps are added up, since a boards crawl has a step per source.
ADMIN_CRAWLS = """
    SELECT r.id, r.scope, r.state, r.slot, r.started_at, r.finished_at, r.source_ids IS NOT NULL AS subset,
           (r.summary->>'sources')::int AS sources, (r.summary->>'failed_sources')::int AS failed_sources,
           (r.summary->>'left_unread')::int AS left_unread,
           steps.read, steps.failed, steps.seen, steps.new_openings, steps.closed,
           (SELECT COALESCE(jsonb_agg(jsonb_build_object('error', error, 'sources', n) ORDER BY n DESC), '[]')
            FROM (SELECT left(split_part(COALESCE(s.error, s.state), E'\n', 1), 160) AS error, count(*) AS n
                  FROM rolewatch_index.crawl_steps s WHERE s.run_id=r.id AND s.state<>'complete'
                  GROUP BY 1 ORDER BY n DESC LIMIT 5) top) AS failures
    FROM (SELECT * FROM rolewatch_index.crawl_runs ORDER BY slot DESC, id DESC LIMIT %s) r
    CROSS JOIN LATERAL (
        SELECT count(*) AS read, count(*) FILTER (WHERE s.state<>'complete') AS failed,
               COALESCE(sum(s.seen),0)::bigint AS seen, COALESCE(sum(s.new_openings),0)::bigint AS new_openings,
               COALESCE(sum(s.closed),0)::bigint AS closed
        FROM rolewatch_index.crawl_steps s WHERE s.run_id=r.id
    ) steps
    ORDER BY r.slot DESC, r.id DESC
"""
# Each account's matching passes of the last two days and any still open, newest first.
ADMIN_MATCH_RUNS = f"""
    SELECT r.id, r.workspace_id, w.email, r.kind, r.state, r.error, r.created_at, r.finished_at,
           m.total, m.checked, m.matches, m.waiting, m.resumes_at,
           m.wait_reasons || CASE WHEN r.state IN ('queued','running','screening') AND NOT {ACTIVE_WORKSPACE}
                                  THEN ARRAY['account_inactive'] ELSE ARRAY[]::text[] END AS wait_reasons,
           {RUN_SOURCE_FAILURES} AS issues
    FROM runs r JOIN rolewatch_control.workspaces w ON w.id=r.workspace_id
    CROSS JOIN LATERAL (
        SELECT count(*) AS total,
               count(*) FILTER (WHERE a.state NOT IN ('queued','running','cancelled')) AS checked,
               count(*) FILTER (WHERE {MATCH}) AS matches,
               count(*) FILTER (WHERE a.state='queued' AND a.budget_deferred AND a.retry_at>now()) AS waiting,
               min(a.retry_at) FILTER (WHERE a.state='queued' AND a.budget_deferred AND a.retry_at>now()) AS resumes_at,
               COALESCE(array_agg(DISTINCT a.error) FILTER (WHERE a.state='queued' AND a.budget_deferred
                                                            AND a.retry_at>now() AND a.error IS NOT NULL),
                        ARRAY[]::text[]) AS wait_reasons
        FROM assessments a WHERE a.workspace_id=r.workspace_id AND a.run_id=r.id
    ) m
    WHERE (r.workspace_id, r.id) IN (
        -- Every open pass stays listed so it can be cancelled; finished ones are recent history.
        SELECT workspace_id, id FROM runs
        WHERE state IN ('queued','running','screening')
        UNION (SELECT workspace_id, id FROM runs
               WHERE created_at>now()-interval '2 days'
               ORDER BY created_at DESC, id DESC LIMIT %s)
    ) AND r.workspace_id<>%s
    ORDER BY r.created_at DESC, r.id DESC
"""
ADMIN_ROWS = 100
ADMIN_CRAWL_ROWS = 20


@app.get("/api/admin/crawls", dependencies=[Depends(require_admin)])
def admin_crawls():
    """The index's size and its latest crawls, so the admin sees how far each got and why sources failed."""
    with db(control=True) as conn:
        return {"index": index_summary(conn), "crawls": conn.execute(ADMIN_CRAWLS, (ADMIN_CRAWL_ROWS,)).fetchall()}


@app.get("/api/admin/match-passes", dependencies=[Depends(require_admin)])
def admin_match_passes():
    """Every account's matching passes, so the admin sees where each one stands and why."""
    with db(control=True) as conn:
        return {"match_runs": conn.execute(ADMIN_MATCH_RUNS, (ADMIN_ROWS, INDEX_WORKSPACE_ID)).fetchall()}


@app.post("/api/admin/workspaces/{workspace_id}/runs/{run_id}/cancel", dependencies=[Depends(require_admin)])
def admin_cancel_run(workspace_id: UUID, run_id: UUID):
    """Stop an account's matching pass, as when one is stuck. The next index refresh matches the account again."""
    with bind_workspace(workspace_id), db() as conn:
        screening_runs.cancel_run(conn, run_id)
    event("run_cancelled", run_id=str(run_id), workspace_id=str(workspace_id), outcome="admin")
    return {"cancelled": True}


class WorkspaceBlockRequest(BaseModel):
    blocked: bool
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=280)]


@app.patch("/api/admin/workspaces/{workspace_id}", dependencies=[Depends(require_admin)])
def update_workspace_access(workspace_id: UUID, change: WorkspaceBlockRequest, request: Request):
    with db(control=True) as conn:
        conn.execute(SCHEMA_LOCK)  # Signups take seats under the same lock.
        row = conn.execute("""SELECT auth_subject,blocked_at FROM rolewatch_control.workspaces
            WHERE id=%s FOR UPDATE""", (workspace_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Workspace not found.")
        if row["auth_subject"] == request.state.auth_subject:
            raise HTTPException(409, "You cannot block your own workspace.")
        if change.blocked != (row["blocked_at"] is not None):
            # A blocked workspace released its seat, so unblocking takes one back.
            if not change.blocked and _pilot_at_capacity(conn, open_signup_cap()):
                raise HTTPException(409, "The pilot is full. Free a seat or raise the signup limit to unblock this workspace.")
            conn.execute("""UPDATE rolewatch_control.workspaces SET blocked_at=CASE WHEN %s THEN now() END
                WHERE id=%s""", (change.blocked, workspace_id))
            conn.execute("""INSERT INTO rolewatch_control.workspace_admin_actions
                (workspace_id, admin_subject, blocked, reason, recorded_at) VALUES (%s,%s,%s,%s,now())""",
                         (workspace_id, request.state.auth_subject, change.blocked, change.reason))
    return {"blocked": change.blocked}


@app.post("/api/onboarding/dismiss")
def dismiss_onboarding():
    with db() as conn:
        conn.execute("""
            UPDATE profile SET data=data || '{"onboarding_hidden":true}'
            WHERE NOT data @> '{"onboarding_hidden":true}'
        """)
    return {"hidden": True}


# What the inbox shows about matching: the index's last refresh, the screening still to finish, and what is new.
MATCHING_STATUS = f"""
    WITH visit AS (
        SELECT previous_inbox_visit_at AS previous FROM rolewatch_control.workspaces
        WHERE id=current_setting('rolewatch.workspace_id')::uuid
    ), latest AS (
        -- A cancelled pass checked nothing, so the status follows the pass before it.
        SELECT id,created_at,finished_at FROM runs WHERE kind='search' AND state<>'cancelled'
        ORDER BY created_at DESC, id DESC LIMIT 1
    ), pending AS (
        SELECT count(*) AS total,
               min(retry_at) FILTER (WHERE budget_deferred AND retry_at>now()) AS resumes_at,
               min(retry_at) FILTER (WHERE budget_deferred AND retry_at>now()
                                           AND error='{MONTHLY_BUDGET_ERROR}') AS monthly_resumes_at,
               bool_or(budget_deferred AND retry_at>now() AND error='{OPENAI_QUOTA_ERROR}') AS billing_waits,
               count(*) FILTER (WHERE state='running' OR retry_at IS NULL OR retry_at<=now()) AS ready
        FROM assessments WHERE state IN ('queued','running') AND retry_at IS DISTINCT FROM 'infinity'::timestamptz
    )
    SELECT EXISTS (SELECT FROM runs WHERE kind='search' AND state IN ('queued','running')) AS matching,
           COALESCE(pending.billing_waits, false) AS billing_blocked,
           pending.total AS checking, pending.resumes_at, pending.monthly_resumes_at, pending.ready,
           (SELECT jsonb_build_object('started_at',latest.created_at,'finished_at',latest.finished_at,
                       'total',count(a.version),
                       'checked',count(a.version) FILTER (WHERE a.state NOT IN ('queued','running','cancelled')),
                       'matches',count(a.version) FILTER (WHERE {MATCH}))
            FROM latest LEFT JOIN assessments a ON a.run_id=latest.id
            GROUP BY latest.created_at,latest.finished_at) AS latest_pass,
           (SELECT max(r.finished_at) FROM runs r WHERE r.kind='search' AND {USEFUL_FINISHED_SEARCH})
               AS updated_at,
           (SELECT revision::text FROM inbox_revision) AS inbox_revision,
           inbox.*
    FROM pending CROSS JOIN (
        SELECT count(DISTINCT {REVIEW_GROUP_KEY}) AS new_since_visit
        {JOBS} {REVIEW_AD_JOIN} CROSS JOIN visit
        WHERE j.surfaced_at>visit.previous AND {CANONICAL_JOB} AND {INBOX_FILTER}
    ) inbox
"""


@app.get("/api/matching", response_model=MatchingStatus)
def matching_status():
    """The inbox's matching status. Board failures stay out of it: the index retries them at its next refresh."""
    with db() as conn:
        refresh = latest_crawl(conn)
        row = conn.execute(MATCHING_STATUS).fetchone()
        onboarding = inbox_onboarding(conn)
    # A billing pause or a limit delays matching only while no other check can run now; until then screening carries on.
    delay = None if row["ready"] else "billing" if row["billing_blocked"] else (
        "monthly" if row["monthly_resumes_at"] else "limit") if row["resumes_at"] else None
    return {
        "matching": row["matching"], "onboarding": onboarding,
        "index": refresh and {"refreshed_at": refresh["finished_at"], "next_refresh_after": refresh["finished_at"],
                              "open_jobs": refresh["open_openings"], "sources": refresh["sources"]},
        "checking": {"count": row["checking"], "delay": delay,
                     "resumes_at": {"limit": row["resumes_at"], "monthly": row["monthly_resumes_at"]}.get(delay)},
        "latest_pass": row["latest_pass"], "updated_at": row["updated_at"], "new_since_visit": row["new_since_visit"],
        "inbox_revision": row["inbox_revision"],
    }


# Why matching passed nothing: whether any job ever reached the inbox, the open jobs screening checked, and the setting
# that screened out the most of them.
SCREEN_OUTS = f"""
    WITH checked AS (
        SELECT CASE WHEN {SCREENED_OUT} THEN a.result->>'screening_criterion' END AS criterion
        {JOBS}
        WHERE {CANONICAL_JOB} AND {ON_BOARD} AND {NOT_BLOCKED} AND j.status='Not applied yet'
          AND (a.state='complete' OR {LOCATION_SCOPE}='excluded')
    )
    SELECT EXISTS (SELECT FROM jobs WHERE surfaced_at IS NOT NULL) AS ever_matched,
           (SELECT count(*) FROM checked) AS checked, top.criterion, COALESCE(top.jobs, 0) AS screened_out
    FROM (SELECT 1) one LEFT JOIN (
        SELECT criterion, count(*) AS jobs FROM checked WHERE criterion IS NOT NULL
        GROUP BY criterion ORDER BY jobs DESC, criterion LIMIT 1
    ) top ON true
"""


@app.get("/api/matching/screen-outs", response_model=ScreenOuts)
def screen_outs():
    """What an inbox that never had a match suggests changing: the setting behind most screen-outs, with its share."""
    with db() as conn:
        return conn.execute(SCREEN_OUTS).fetchone()


@app.post("/api/matching/visit")
def record_inbox_visit():
    """Start a visit after half an hour away, so the inbox counts what is new since the previous one."""
    with db() as conn:
        conn.execute(f"""UPDATE rolewatch_control.workspaces SET
            previous_inbox_visit_at=CASE WHEN inbox_visited_at<now()-{INBOX_VISIT_GAP}
                                         THEN inbox_visited_at ELSE previous_inbox_visit_at END,
            inbox_visited_at=now()
            WHERE id=current_setting('rolewatch.workspace_id')::uuid""")
    return {"visited": True}


# Each company to cover, with how far the index covers it. A company the workspace gave a job board for is covered by
# that board's index source; a named one by the sources index_store.EMPLOYER_SOURCES finds, which source discovery
# looks for while there are none. A board the index stopped reading, or a name discovery looked up without finding a
# source, asks the user for the careers page. Entries come keyed from Python, which owns the employer key; a board's
# inbox jobs also match the name its index source carries.
COVERED_COMPANIES = f"""
    WITH entries AS (
        SELECT * FROM jsonb_to_recordset(%(entries)s) AS e(key text, name text, url text, keys text[])
    ), companies AS (
        SELECT key, min(name) AS name, bool_or(url IS NOT NULL) AS board FROM entries GROUP BY key
    ), matching AS (
        SELECT DISTINCT key, unnest(keys) AS employer_key FROM entries
    ), covering AS (
        -- The index keeps one source per board, so a board is matched the way board_identity compares URLs.
        SELECT e.key, i.id, i.state FROM entries e JOIN rolewatch_index.sources i
            ON lower(i.url)=lower(e.url) AND (i.url=e.url OR i.kind=ANY(%(case_insensitive)s))
        UNION
        SELECT c.key, l.id, 'active' FROM companies c
        CROSS JOIN LATERAL ({EMPLOYER_SOURCES.format("c.key")}) l WHERE NOT c.board
    ), inbox AS (
        SELECT m.key, count(DISTINCT {REVIEW_GROUP_KEY}) AS jobs
        {JOBS} {REVIEW_AD_JOIN} JOIN matching m ON m.employer_key=j.employer_key
        WHERE {CANONICAL_JOB} AND {INBOX_CANDIDATE} AND {INBOX_FILTER}
        GROUP BY 1
    )
    SELECT c.key, c.name,
           CASE WHEN EXISTS (SELECT FROM covering x WHERE x.key=c.key AND x.state='active') THEN 'covered'
                WHEN c.board OR EXISTS (SELECT FROM rolewatch_index.discovery_employers d WHERE d.employer_key=c.key)
                THEN 'not_found' ELSE 'looking' END AS state,
           (SELECT count(DISTINCT p.opening_id) FROM rolewatch_index.posting_presence p
            JOIN rolewatch_index.openings o ON o.id=p.opening_id AND o.state='open' AND (c.board OR o.employer_key=c.key)
            WHERE p.present AND p.source_id IN (SELECT id FROM covering x WHERE x.key=c.key AND x.state='active'))
               AS open_jobs,
           COALESCE(inbox.jobs, 0) AS inbox_jobs
    FROM companies c LEFT JOIN inbox USING (key)
    ORDER BY lower(c.name), c.key
"""
# Discovery looks up each named company, so the list stays short.
MAX_NAMED_COMPANIES = 25


def watched_boards(conn, key: str | None = None):
    """The workspace's watched boards, each with the employer key of its name; only those of one key when given."""
    boards = [row | {"key": employer_key(row["name"])}
              for row in conn.execute("SELECT id,name,url FROM sources WHERE watched").fetchall()]
    return [board for board in boards if key is None or board["key"] == key]


@app.get("/api/companies", response_model=CompanySettings)
def companies():
    with db() as conn:
        boards = watched_boards(conn)
        listed = {row["url"]: employer_key(row["employer"]) for row in conn.execute(
            "SELECT lower(url) AS url,employer FROM rolewatch_index.sources WHERE lower(url)=ANY(%s)",
            ([board["url"].lower() for board in boards],))}
        entries = [{"key": board["key"], "name": board["name"], "url": board["url"],
                    "keys": [board["key"], listed.get(board["url"].lower(), board["key"])]} for board in boards]
        entries += conn.execute("SELECT key,name,NULL AS url,ARRAY[key] AS keys FROM covered_companies").fetchall()
        cover = conn.execute(COVERED_COMPANIES, {"entries": Jsonb(entries),
                                                 "case_insensitive": CASE_INSENSITIVE_KINDS}).fetchall()
        blocked = conn.execute("SELECT label FROM employer_exclusions GROUP BY label ORDER BY lower(label)").fetchall()
    return {"cover": cover, "blocked": [row["label"] for row in blocked]}


class CoverCompanyRequest(BaseModel):
    # A company covered from a job keeps the job's full name, so an entry the list shows may be longer than a typed one.
    name: str = Field(min_length=1, max_length=1000)
    # The key /api/companies gave an entry the list shows. A typed name has none, and derives one.
    key: str | None = Field(default=None, min_length=1, max_length=1000)
    covered: bool
    # A careers page or job link, when the index has no source for the company.
    url: str | None = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode="after")
    def typed_name_fits(self):
        if self.covered and not self.key and len(self.name) > 120:
            raise ValueError("Company names can be up to 120 characters.")
        return self


def cover_company(conn, name: str, url: str | None, key: str | None = None):
    """Add a company to cover. A supported job board is watched, and matching runs again so its jobs arrive now;
    a name alone waits for source discovery. The key is the entry's stored one, or a job's signed employer key, which
    names its company better than the display name does. Raises ValueError for a page Rolewatch cannot read."""
    if not (key := key or employer_key(name)):
        raise HTTPException(422, "Enter the company name.")
    if employer_blocked(conn, [*employer_keys(conn, name), key]):
        raise HTTPException(409, "Remove this company from Companies to avoid before covering it.")
    if url:
        kind, board = watchable_board(url)
        watch_board(conn, name, kind, board, url)
        conn.execute("DELETE FROM covered_companies WHERE key=%s", (key,))
        if run_id := screening_runs.queue_match(conn):
            event("run_queued", run_id=str(run_id), kind="search", outcome="company_covered")
        return
    if watched_boards(conn, key):
        return
    conn.execute("LOCK TABLE covered_companies IN SHARE ROW EXCLUSIVE MODE")
    if conn.execute("SELECT count(*) < %s AS room FROM covered_companies", (MAX_NAMED_COMPANIES,)).fetchone()["room"]:
        conn.execute("INSERT INTO covered_companies (key, name) VALUES (%s,%s) ON CONFLICT DO NOTHING", (key, name))
    elif not conn.execute("SELECT 1 FROM covered_companies WHERE key=%s", (key,)).fetchone():
        raise HTTPException(422, "You can name up to 25 companies without a careers page.")


@app.put("/api/companies/cover")
def update_covered_company(company: CoverCompanyRequest):
    if not (name := " ".join(company.name.split())):
        raise HTTPException(422, "Enter the company name.")
    with db() as conn:
        # A key names an entry the list shows, never a new one.
        if company.key and not (company.key in {board["key"] for board in watched_boards(conn)} or conn.execute(
                "SELECT 1 FROM covered_companies WHERE key=%s", (company.key,)).fetchone()):
            raise HTTPException(404, "This company is no longer in your list.")
        if company.covered:
            try:
                cover_company(conn, name, company.url and company.url.strip(), company.key)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        else:
            key = company.key or employer_key(name)
            conn.execute("DELETE FROM covered_companies WHERE key=%s", (key,))
            for board in watched_boards(conn, key):
                remove_watched_board(conn, board["id"])
    return {"name": name, "covered": company.covered}


@app.post("/api/jobs/{job_id}/cover-company")
def cover_job_company(job_id: str):
    """Cover the company of a job: its board when the job's link names a supported one, else its name."""
    with db() as conn:
        job = conn.execute(f"SELECT j.company, j.employer_key, j.url FROM jobs j WHERE j.id=%s AND {CANONICAL_JOB}",
                           (job_id,)).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        if not (name := " ".join(job["company"].split())):
            raise HTTPException(422, "This posting has no company name.")
        try:
            cover_company(conn, name, job["url"], job["employer_key"])
            # The board also stands for a company the workspace had typed by this name.
            conn.execute("DELETE FROM covered_companies WHERE key=%s", (employer_key(name),))
        except ValueError:
            cover_company(conn, name, None, job["employer_key"])
    return {"covered": True}


@app.put("/api/companies/block")
def block_company(company: BlockCompanyRequest):
    name = " ".join(company.name.split())
    if not name:
        raise HTTPException(422, "Enter the company name.")
    with db() as conn:
        keys = employer_keys(conn, name)
        if company.blocked:
            conn.execute("""INSERT INTO employer_exclusions(key,label) SELECT key,%s FROM unnest(%s::text[]) AS key
                            ON CONFLICT DO NOTHING""", (name, keys))
        else:
            # Only the block saved under this label or the typed name's own key: a key the registry names the same
            # today may belong to another block the workspace saved under another label.
            conn.execute("DELETE FROM employer_exclusions WHERE lower(label)=lower(%s) OR key=%s",
                         (name, employer_key(name)))
    return {"name": name, "blocked": company.blocked}


def update_skill_gaps(profile: dict, gaps: list[str] | None):
    known = {resume.skill_name(fact).casefold() for fact in profile["facts"] if fact["id"].startswith("skill-")}
    missing = {}
    for skill in gaps if gaps is not None else profile.get("missing_skills", []):
        key = skill.casefold()
        if key not in known:
            missing.setdefault(key, skill)
    if missing:
        profile["missing_skills"] = list(missing.values())
    else:
        profile.pop("missing_skills", None)


def experience_notes(facts):
    return {fact["id"]: fact["text"] for fact in facts if fact["id"].startswith(resume.EXPERIENCE_FACT_PREFIX)}


def public_profile(data):
    profile = {key: item for key, item in data.items() if key != "criteria"}
    if "resume" in profile:
        profile["resume"] = {key: value for key, value in profile["resume"].items() if key != "imported_work"}
    return {**profile, "revision": digest(profile)}


@app.get("/api/profile", response_model=SavedProfile)
def profile():
    with db() as conn:
        saved = profile_data(conn)
        return public_profile({**saved, "facts": resume.profile_facts(saved)})


@app.put("/api/profile", response_model=SavedProfile)
def update_profile(profile: Profile):
    languages = sorted({language.strip().casefold() for language in profile.languages if language.strip()})
    with db() as conn:
        old = profile_data(conn, lock=True)
        active_facts = resume.profile_facts(old)
        active_ids = {fact["id"] for fact in active_facts}
        retired = {(fact["id"], fact["text"]) for fact in old["facts"] if fact["id"] not in active_ids}
        facts = profile.model_dump()["facts"]
        current_notes = experience_notes(active_facts)
        submitted_notes = experience_notes(facts)
        current = public_profile({**old, "facts": active_facts})
        if profile.revision != current.pop("revision"):
            added = current_notes.keys() - submitted_notes.keys()
            current["facts"] = [fact for fact in active_facts if fact["id"] not in added]
            # Rebase drafts over newly captured answers when the rest of the profile agrees.
            if (not submitted_notes.items() <= current_notes.items()
                    or (profile.revision is not None and profile.revision != digest(current))):
                raise HTTPException(409, "Your profile changed. Reload Profile before saving these edits.")
            facts.extend(fact for fact in active_facts if fact["id"] in added)
        else:
            for fact in facts:
                if fact["id"] in submitted_notes and current_notes.get(fact["id"]) != fact["text"]:
                    fact["id"] = f"manual-{uuid4()}"
        saved = {**old, "facts": facts, "languages": languages}
        for key in ("work_history", "education", "certifications"):
            rows = getattr(profile, key)
            if rows is not None:
                saved[key] = [row.model_dump() for row in rows]
        saved["facts"] = resume.profile_facts(saved)
        # An older client can resubmit a duplicate after editing its structured source.
        if any((fact["id"], fact["text"]) in retired for fact in saved["facts"]):
            raise HTTPException(409, "Refresh Profile and apply your edits again to update older screening notes.")
        update_skill_gaps(saved, profile.missing_skills)
        save_profile(conn, saved)
    return public_profile(saved)


@app.get("/api/countries", response_model=LocationCatalog)
def countries():
    return {"countries": COUNTRIES["names"], "regions": EMPLOYER_REGIONS, "subregions": EMPLOYER_SUBREGIONS}


@app.get("/api/criteria", response_model=SearchCriteria)
def get_criteria():
    with db() as conn:
        return saved_criteria(conn)


@app.post("/api/profile/work-suggestions", response_model=resume.SearchTargetSuggestions)
def work_suggestions(request: SearchTargetPrompt, http_request: Request):
    if not model_configured():
        http_request.state.reason = "model_unconfigured"
        raise HTTPException(503, "AI suggestions are unavailable. You can enter your own titles and responsibilities below.")
    with db() as conn:
        data = profile_data(conn)
    if not any(data.get(key) for key in ("facts", "work_history", "education", "certifications")):
        http_request.state.reason = "profile_evidence_missing"
        raise HTTPException(422, "Import a résumé or add and save profile experience first.")
    try:
        with stage("search_suggestions", provider="model"):
            return resume.suggest_search_targets(data, request.prompt)
    except (OpenAIError, ModelRefusalError, ValueError) as exc:
        http_request.state.reason = "suggestions_failed"
        raise HTTPException(502, "Could not suggest search targets. Try again or enter your own titles and responsibilities.") from exc


class SearchCriteriaRequest(SearchCriteria):
    model_config = ConfigDict(extra="forbid")


@app.put("/api/criteria", response_model=SearchCriteria)
def update_criteria(criteria: SearchCriteriaRequest):
    settings = criteria.model_dump()
    if error := search_setup_error(settings):
        raise HTTPException(422, error)
    with db() as conn:
        screening_runs.save_criteria(conn, settings)
    return settings


def preview_resume(text: str, filename: str):
    with db() as conn:
        current = profile_data(conn)
    return resume.preview(current, text, filename)


async def _resume_text(request: Request):
    """The text and file name of the résumé in the request body."""
    content_type = request.headers.get("content-type", "").split(";")[0]
    docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if content_type not in ("application/pdf", docx, "text/plain"):
        request.state.reason = "unsupported_content_type"
        raise HTTPException(415, "Choose a PDF, DOCX, or TXT file.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > resume.MAX_RESUME_BYTES:
            request.state.reason = "resume_too_large"
            raise HTTPException(413, "Choose a résumé file that is 5 MB or smaller.")
        body.extend(chunk)
    try:
        if content_type == "application/pdf":
            text = await run_in_threadpool(resume.pdf_text, bytes(body))
            default = "Résumé.pdf"
        elif content_type == docx:
            text = await run_in_threadpool(resume.docx_text, bytes(body))
            default = "Résumé.docx"
        else:
            try:
                text = bytes(body).decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValueError("Save the TXT file with UTF-8 encoding and upload it again.") from exc
            default = "Résumé.txt"
    except ValueError as exc:
        request.state.reason = "resume_parse_invalid"
        raise HTTPException(422, str(exc)) from exc
    return text, unquote(request.headers.get("x-resume-name", default))


async def _read_resume(request: Request, read, *args):
    text, filename = await _resume_text(request)
    try:
        with stage("resume_preview"):
            return await run_in_threadpool(read, text, filename, *args)
    except resume.ExtractionFailed as exc:
        request.state.reason = "resume_dependency_unavailable"
        raise HTTPException(503, "Could not prepare a résumé draft. Try again or add your experience manually in Profile.") from exc
    except ValueError as exc:
        request.state.reason = "resume_invalid"
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/profile/resume/preview", response_model=ParsedResume)
async def create_resume_preview(request: Request):
    return await _read_resume(request, preview_resume)


@app.post("/internal/guest-preview/resume", response_model=GuestResume)
async def guest_resume(request: Request, x_preview_id: Annotated[UUID | None, Header()] = None):
    with bind_connection_pool(request.app.state.guest_pool):
        reservation = await run_in_threadpool(guest_preview.reserve_resume, x_preview_id) if x_preview_id else None
        preview_id, titles, skills, revision = await _read_resume(request, guest_preview.read_resume, reservation)
    return {"preview_id": preview_id, "titles": titles, "skills": skills, "resume_revision": revision}


class GuestPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_id: UUID | None = None
    answers: guest_preview.Answers
    revision: UUID | None = None
    resume_revision: UUID | None = None


@app.get("/internal/guest-preview", response_model=GuestPreviewOptions)
def guest_preview_options():
    return {"countries": COUNTRIES["names"], "title_limit": guest_preview.MAX_JOB_TITLES,
            "focus_limit": guest_preview.MAX_FOCUS_AREAS}


@app.get("/internal/guest-preview/status", response_model=GuestPreviewStatus)
def guest_preview_status(preview_id: UUID, http: Request):
    with bind_connection_pool(http.app.state.guest_pool):
        return {"revision": guest_preview.revision(preview_id)}


@app.post("/internal/guest-preview", response_model=GuestPreviewResult)
async def guest_matches(request: GuestPreviewRequest, http: Request):
    progress = guest_preview.PreviewProgress(request.preview_id, time.monotonic() + guest_preview.RESPONSE_SECONDS)
    progress.revision, progress.resume_revision = request.revision, request.resume_revision
    with bind_connection_pool(http.app.state.guest_pool):
        try:
            reservation = await run_in_threadpool(guest_preview.start_match, request.answers, progress)
        except guest_preview.PreviewInProgress:
            http.state.reason = "guest_preview_in_progress"
            return Response(status_code=409)
        except guest_preview.PreviewExpired:
            http.state.reason = "guest_preview_expired"
            return Response(status_code=410)
        except guest_preview.PreviewResumeChanged:
            return Response(status_code=412)
        # Work owns the lease once admitted, even when the browser leaves.
        task = asyncio.create_task(guest_match_result(reservation, http, progress))
        task.add_done_callback(lambda finished: finished.exception() if not finished.cancelled() else None)
    if http.headers.get("accept") == "application/x-ndjson" and request.preview_id:
        return StreamingResponse(guest_match_updates(task, progress), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"})
    status, result = await asyncio.shield(task)
    return JSONResponse(result, status_code=status)


async def guest_match_result(reservation, http, progress):
    with stage("guest_preview"):
        # Shield the lease owner from HTTP cancellation. It releases the lease after its current reads settle.
        task = asyncio.create_task(run_in_threadpool(guest_preview.preview, reservation, progress))
        task.add_done_callback(lambda finished: finished.exception() if not finished.cancelled() else None)
        try:
            matches = await asyncio.wait_for(asyncio.shield(task), progress.deadline - time.monotonic())
        except TimeoutError:
            progress.timed_out = True
            matches = progress.matches
    identity = {"preview_id": str(progress.preview_id), "revision": str(progress.revision)}
    if matches is None:
        return 429, {**identity, "detail": "Previews are full for today."}
    if progress.timed_out and not matches:
        http.state.reason = "timeout"
        return 504, identity
    # Both the plain and the streamed answer send this body, so it is shaped here and not by the route.
    return 200, GuestPreviewResult(**identity, matches=matches).model_dump(mode="json")


async def guest_match_updates(task, progress):
    started = time.monotonic()
    checked = None
    yield '{"type":"searching"}\n'
    while not task.done():
        done, _ = await asyncio.wait({task}, timeout=1)
        if not done and progress.checked != checked:
            checked = progress.checked
            yield json.dumps({"type": "checking", "checked": checked}) + "\n"
    status, result = task.result()
    event("guest_preview_response", status=status, duration_ms=round((time.monotonic() - started) * 1000))
    yield json.dumps({"type": "result", "status": status, "matches": result.get("matches"),
                      "revision": result.get("revision")}) + "\n"


class GuestPreviewClaimRequest(BaseModel):
    preview_id: UUID
    revision: UUID


@app.post("/api/guest-preview/claim-selected", response_model=GuestPreviewClaim)
def claim_guest_preview(request: GuestPreviewClaimRequest):
    status = guest_preview.claim(request.preview_id, request.revision)
    return {"claimed": status == "claimed", "status": status}


@app.put("/api/profile/resume", response_model=SavedProfile)
def save_resume(request: resume.ResumeImport):
    # Reject stale drafts before saving can silently discard their standalone experience.
    if request.candidates:
        raise HTTPException(422, "This résumé draft is from an older version. Refresh the page and autofill it again.")
    with db() as conn:
        old = profile_data(conn, lock=True)
        try:
            saved = resume.merge(old, request, datetime.now(UTC).isoformat())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        update_skill_gaps(saved, None)
        save_profile(conn, saved)
    return public_profile(saved)


def response_schema():
    """The declared responses as an OpenAPI document, which `npm run api-types` in web/ turns into the web's types."""
    models = {route.response_model for route in app.routes if getattr(route, "response_model", None)}
    flat = {model for declared in models for model in (get_args(declared) or (declared,))}
    _, schema = models_json_schema([(model, "serialization") for model in sorted(flat, key=lambda m: m.__name__)],
                                   ref_template="#/components/schemas/{model}", schema_generator=ResponseSchema)
    return {"openapi": "3.1.0", "info": {"title": "Rolewatch API responses", "version": "1"}, "paths": {},
            "components": {"schemas": schema["$defs"]}}


if __name__ == "__main__":
    print(json.dumps(response_schema(), indent=2, sort_keys=True))
