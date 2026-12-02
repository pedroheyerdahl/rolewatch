"""Local HTTP interface for Rolewatch."""
import os
import time
from uuid import UUID, uuid4
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import unquote

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import JSONResponse
from openai import OpenAIError
from psycopg import Error as DatabaseError
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from .telemetry import context, event, stage
from . import resume
from .auth import authenticated_workspace, pilot_enabled, workos_config
from .collector import SOURCE_KINDS, watchable_board
from .criteria import (
    EMPLOYER_REGIONS, EMPLOYER_SUBREGIONS, LEGACY_EMPLOYER_REGIONS, SearchCriteria, Term,
    has_retired_employer_exclusions, search_setup_error,
)
from .discovery import suggest_search_targets
from .queues import DEMO_JOB, LOCATION_SCOPE, MATCH, NEEDS_REVIEW, OPEN, REAL_JOB, SCREENED_OUT, TO_REVIEW, VISIBLE
from .schedule import SearchSchedule, public_schedule
from .store import (COMPANY_NAME_KEY_SQL, STATUSES, add_source, bind_connection_pool, connection_pool, db, enqueue_run, inbox_onboarding,
                    initialize, profile_data, record_presence, record_status, require_hosted_schema, save_profile, saved_criteria, search_rule)


@asynccontextmanager
async def lifespan(app):
    if pilot_enabled():
        workos_config()
        require_hosted_schema()
    else:
        initialize()
    with connection_pool() as pool:
        app.state.connection_pool = pool
        try:
            yield
        finally:
            app.state.connection_pool = None


async def use_connection_pool(request: Request):
    with bind_connection_pool(getattr(request.app.state, "connection_pool", None)):
        yield


app = FastAPI(title="Rolewatch", lifespan=lifespan,
              dependencies=[Depends(use_connection_pool), Depends(authenticated_workspace)])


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
            response = JSONResponse({"detail": "Internal Server Error"}, status_code=500)
        status = response.status_code
        response.headers["x-request-id"] = request_id
        event("request_completed", level="error" if status >= 500 else "info",
              method=request.method if request.method in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"} else "OTHER",
              route=getattr(request.scope.get("route"), "path", "unmatched"), status=status,
              reason=getattr(request.state, "reason", None),
              duration_ms=round((time.monotonic() - started) * 1000))
        return response


@app.exception_handler(RequestValidationError)
async def observe_validation(request: Request, exc: RequestValidationError):
    request.state.reason = "validation_error"
    return await request_validation_exception_handler(request, exc)


Workspace = Literal["real", "demo"]


class RunRequest(BaseModel):
    kind: Literal["demo", "search"]


class ReviewRequest(BaseModel):
    decision: Literal["accept"]
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str = Field(default="", max_length=650)


class DecisionRequest(BaseModel):
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    reason: str = Field(default="", max_length=650)
    expected_status: Literal[STATUSES] | None = None


class UndoRequest(BaseModel):
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision_id: int


class ApplicationRequest(BaseModel):
    status: Literal[STATUSES]
    expected_status: Literal[STATUSES] | None = None
    expected_event_id: int | None = Field(default=None, gt=0)


class Fact(BaseModel):
    id: str = Field(min_length=1, max_length=96)
    text: str = Field(min_length=5, max_length=2000)


class Profile(BaseModel):
    facts: list[Fact]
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


class SourceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal[SOURCE_KINDS]
    url: str = Field(min_length=1, max_length=1000)


class WatchCompanyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=1, max_length=1000)


class BlockCompanyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    blocked: bool


@app.get("/api/schedule")
def get_schedule():
    with db() as conn:
        if rule := search_rule(conn):
            return public_schedule(rule, now=datetime.now(timezone.utc))
        return {"times": [], "timezone": None}


@app.put("/api/schedule")
def set_schedule(schedule: SearchSchedule):
    with db() as conn:
        previous = search_rule(conn, lock=True)
        now = datetime.now(timezone.utc)
        try:
            rule = schedule.stored(now, previous=previous)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if previous != rule:
            conn.execute("UPDATE profile SET search_times=ARRAY[]::text[], data=jsonb_set(data, '{search_schedule}', %s)",
                         (Jsonb(rule),))
        return public_schedule(rule, now=now)


@app.get("/api/health")
def health():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


@app.get("/api/session")
def session():
    if not pilot_enabled():
        raise HTTPException(404)
    return {"ok": True}


# Which jobs the inbox shows. Demo postings live in their own workspace.
JOBS = "FROM jobs j LEFT JOIN assessments a ON a.version=j.current_version"
IN_WORKSPACE = f"j.duplicate_of IS NULL AND {DEMO_JOB}=%(demo)s"
APPLICATIONS = "j.status NOT IN ('Not applied yet','Decided not to apply')"
SKIPPED = "j.status='Decided not to apply'"
QUEUE_FILTERS = {"review": TO_REVIEW, "applications": APPLICATIONS, "screened_out": SCREENED_OUT,
                 "skipped": SKIPPED, "all": VISIBLE}
JOB_ORDER = """
    newest_at DESC NULLS LAST, fit_rank DESC NULLS LAST,
    queue_date DESC NULLS LAST, job_date DESC NULLS LAST, id
"""
PUBLISHED = "COALESCE(j.posting#>>'{raw,publishedAt}',j.posting#>>'{raw,first_published}')"
STATUS_CHANGED = """(SELECT e.recorded_at FROM application_events e WHERE e.job_id=j.id AND e.status=j.status
                     ORDER BY e.id DESC LIMIT 1)"""
POSTED = f"CASE WHEN pg_input_is_valid({PUBLISHED}, 'timestamptz') THEN {PUBLISHED}::timestamptz END"
FOUND = """(SELECT min((SELECT r.created_at FROM runs r WHERE r.id=seen.run_id))
            FROM assessments seen WHERE seen.job_id=j.id AND seen.run_id IS NOT NULL)"""
JOB_DATE = f"COALESCE({STATUS_CHANGED}, {POSTED}, {FOUND})"
JOB_DATES = f"""
       {STATUS_CHANGED} AS status_changed_at, {POSTED} AS posted_at, {FOUND} AS found_at
"""
SALARY = "j.posting->>'salary'"
ASSESSED = "a.state IN ('complete','review')"
ROLE_FIT = "COALESCE(a.result->>'primary_work', 'unclear')"
REQUIREMENTS_FIT = "COALESCE(a.result->>'requirements_fit', 'unknown')"
LOCATION_FIT = f"COALESCE({LOCATION_SCOPE}, 'unknown')"
PAY_FIT = "COALESCE(a.result->>'pay_fit', 'unknown')"
FIT_RANK = f"""ARRAY[
    CASE a.result->>'outcome' WHEN 'strong' THEN 4 WHEN 'plausible' THEN 3 WHEN 'needs_review' THEN 2
         WHEN 'excluded' THEN 0 ELSE 1 END,
    CASE {ROLE_FIT} WHEN 'target' THEN 2 WHEN 'other' THEN 0 ELSE 1 END,
    CASE {REQUIREMENTS_FIT} WHEN 'met' THEN 3 WHEN 'gaps' THEN 2 WHEN 'conflict' THEN 0 ELSE 1 END,
    CASE {LOCATION_FIT} WHEN 'eligible' THEN 2 WHEN 'excluded' THEN 0 ELSE 1 END,
    CASE {PAY_FIT} WHEN 'at_or_above_minimum' THEN 2 WHEN 'below_minimum' THEN 0 ELSE 1 END
]"""

WORK_LOCATION_JOIN = f"""
    CROSS JOIN LATERAL (SELECT COALESCE(a.result->'work_location',
        CASE WHEN {DEMO_JOB} THEN j.posting->'work_location' END) AS finding) saved
    CROSS JOIN LATERAL (SELECT ARRAY(SELECT jsonb_array_elements_text(saved.finding->'places')) AS names,
        CASE COALESCE(saved.finding->>'arrangement',
            CASE WHEN {LOCATION_SCOPE}='eligible' AND a.result ? 'remote_evidence' THEN 'remote'
                 ELSE j.posting->>'workplace' END)
        WHEN 'remote' THEN 'Remote' WHEN 'hybrid' THEN 'Hybrid' WHEN 'onsite' THEN 'On-site' END AS mode) geo
    CROSS JOIN LATERAL (SELECT
        CASE WHEN geo.mode='Remote' AND geo.names=ARRAY['Anywhere'] THEN 'Remote anywhere'
             ELSE concat(geo.mode || ' · ', COALESCE(NULLIF(array_to_string(geo.names, ' / '),''),'Location unclear')) END AS location,
        CASE WHEN geo.mode='Remote' AND geo.names=ARRAY['Anywhere'] THEN ARRAY['Remote anywhere']
             ELSE ARRAY(SELECT concat(geo.mode || ' · ', place)
                   FROM unnest(CASE WHEN cardinality(geo.names)=0 THEN ARRAY['Location unclear'] ELSE geo.names END) AS place) END AS places,
        saved.finding#>>ARRAY['evidence','source_url'] AS source_url,
        saved.finding#>>ARRAY['evidence','quote'] AS evidence) work_location
"""
JOB_CARD_COLUMNS = f"""
       j.id,j.title,j.company,j.url,work_location.location,
       {SALARY} AS salary,j.status,j.next_action,
       j.posting->>'application_url' AS application_url,
       CASE WHEN a.state IN ('queued','running','error') THEN a.state
            ELSE COALESCE(a.result->>'outcome', a.state, 'unassessed') END AS outcome,
       CASE WHEN {ASSESSED} AND a.result IS NOT NULL THEN jsonb_build_object(
            'role', {ROLE_FIT}, 'requirements', {REQUIREMENTS_FIT}, 'location', {LOCATION_FIT}, 'pay', {PAY_FIT}) END AS fit,
       COALESCE(a.result->>'reason', a.error, CASE WHEN {LOCATION_SCOPE}='excluded' THEN 'Location did not match the search criteria.' END, '') AS reason,
       COALESCE(a.state='review', false) AS review_pending,
       COALESCE(({SCREENED_OUT}), false) AS screened_out,
       (j.restore_override IS NOT NULL) AS restored, j.current_version AS version,
       CASE WHEN {LOCATION_SCOPE}='excluded' THEN 'geography'
            ELSE a.result->>'screening_stage' END AS screening_stage
"""


def job_filters(workspace: Workspace = "real", status: list[str] = Query(default=[]),
                title: list[str] = Query(default=[]), place: list[str] = Query(default=[]),
                queue: Literal["review", "applications", "all", "screened_out", "skipped"] = "all",
                q: str = "", pay: Literal["published", "undisclosed"] | None = None,
                eligibility: Literal["eligible", "unknown", "excluded"] | None = None,
                days: Literal["7", "30"] | None = None):
    if any(value not in (*STATUSES, "Ready to review", "Needs review", "Restored", "Screened out") for value in status):
        raise HTTPException(422, "Unknown job status")
    return {"demo": workspace == "demo", "status": status, "title": title, "place": place,
            "days": days, "queue": queue, "q": q.strip(), "pay": pay, "eligibility": eligibility}


def job_choices(params):
    entry_date = f", {JOB_DATE} AS job_date" if params["days"] else ""
    date_filter = "WHERE job_date >= now() - make_interval(days => %(days)s::int)" if params["days"] else ""
    return f"""
        entries AS (
            SELECT j.id, j.title,
                CASE WHEN %(queue)s='review' AND j.restore_override IS NOT NULL THEN 'Restored'
                     WHEN %(queue)s='screened_out' THEN 'Screened out'
                     WHEN {NEEDS_REVIEW} THEN 'Needs review'
                     WHEN %(queue)s='review' THEN 'Ready to review' ELSE j.status END AS display_status,
                work_location.location, work_location.places
                {entry_date}
            {JOBS} {WORK_LOCATION_JOIN} WHERE {IN_WORKSPACE} AND ({QUEUE_FILTERS[params["queue"]]})
              AND (%(eligibility)s::text IS NULL OR %(eligibility)s =
                   CASE {LOCATION_SCOPE} WHEN 'eligible' THEN 'eligible' WHEN 'excluded' THEN 'excluded' ELSE 'unknown' END)
              AND strpos(lower(j.title || ' ' || j.company), lower(%(q)s)) > 0
              AND (%(pay)s::text IS NULL OR (lower(trim(coalesce({SALARY},''))) NOT IN ('','not disclosed','undisclosed')) = (%(pay)s='published'))
        ), choices AS (
            SELECT *,
                (cardinality(%(title)s::text[]) = 0 OR title = ANY(%(title)s)) AS title_ok,
                (cardinality(%(place)s::text[]) = 0 OR places && %(place)s) AS place_ok,
                (cardinality(%(status)s::text[]) = 0 OR display_status = ANY(%(status)s)) AS status_ok
            FROM entries {date_filter}
        )
    """


@app.get("/api/jobs/browse")
def browse_jobs(limit: int = Query(100, ge=1, le=250), offset: int = Query(0, ge=0),
                sort: Literal["recommended", "newest"] = "recommended", params: dict = Depends(job_filters)):
    recommended = not params["demo"] and params["queue"] == "review" and sort == "recommended"
    params.update(limit=limit, offset=offset, sort=sort, recommended=recommended)
    # Without a date filter, only the matching jobs need dates for their rank.
    filtered_date = ", job_date" if params["days"] else ""
    sort_date = "f.job_date" if params["days"] else JOB_DATE
    with db() as conn:
        return conn.execute(f"""
        WITH {job_choices(params)}, filtered AS (
            SELECT id, location{filtered_date} FROM choices WHERE title_ok AND place_ok AND status_ok
        ), ranked AS (
            SELECT j.id, f.location, {sort_date} AS job_date,
                CASE WHEN %(sort)s='newest' THEN COALESCE({POSTED}, {FOUND}) END AS newest_at,
                CASE %(queue)s WHEN 'applications' THEN {STATUS_CHANGED} WHEN 'review' THEN {FOUND} END AS queue_date,
                CASE WHEN %(recommended)s AND {ASSESSED} THEN {FIT_RANK} END AS fit_rank
            {JOBS} JOIN filtered f ON f.id=j.id
        ), page AS (
            SELECT * FROM ranked
            ORDER BY {JOB_ORDER} LIMIT %(limit)s OFFSET %(offset)s
        ), cards AS (
            SELECT {JOB_CARD_COLUMNS}, {JOB_DATES}, newest_at, fit_rank, queue_date, job_date
            {JOBS} JOIN page work_location ON work_location.id=j.id
        )
        SELECT (SELECT count(*) FROM filtered) AS total,
               (SELECT COALESCE(jsonb_agg(to_jsonb(cards) - ARRAY['newest_at','fit_rank','queue_date','job_date']
                   ORDER BY {JOB_ORDER}), '[]'::jsonb) FROM cards) AS jobs
        """, params).fetchone()


@app.get("/api/jobs/metadata")
def jobs_metadata(params: dict = Depends(job_filters)):
    with db() as conn:
        rows = conn.execute(f"""
        WITH {job_choices(params)}, counts AS (
            -- Each facet counts the jobs that pass the other two filters.
            SELECT facet, value, count(*) FILTER (WHERE compatible) AS count
            FROM choices CROSS JOIN LATERAL (
                SELECT 'title' AS facet, title AS value, place_ok AND status_ok AS compatible
                UNION ALL SELECT 'place', unnest(places), title_ok AND status_ok
                UNION ALL SELECT 'status', display_status, title_ok AND place_ok
            ) options
            GROUP BY facet, value
        )
        SELECT (SELECT jsonb_build_object(
                   'review', count(*) FILTER (WHERE {TO_REVIEW}),
                   'applications', count(*) FILTER (WHERE {APPLICATIONS}),
                   'screened_out', count(*) FILTER (WHERE {SCREENED_OUT}),
                   'skipped', count(*) FILTER (WHERE {SKIPPED}))
                {JOBS} WHERE {IN_WORKSPACE}) AS totals,
               (SELECT COALESCE(jsonb_agg(counts ORDER BY count DESC, lower(value), value), '[]'::jsonb)
                FROM counts) AS facets
        """, params).fetchone()
    facets = {name: [] for name in ("title", "place", "status")}
    for option in rows.pop("facets"):
        facets[option.pop("facet")].append(option)
    return {**rows, "facets": facets}


def screening_evidence(result, location_scope, location_evidence):
    # Older verification disagreements stored the first, positive assessment's citations.
    if (result.get("outcome") == "deferred" and not result.get("screening_stage")
            and result.get("reason", "").startswith("Independent assessment did not establish a shared fit.")):
        return []
    evidence = result.get("evidence") or []
    if not evidence and location_scope == "excluded" and location_evidence:
        return [{"quote": location_evidence, "fact_ids": []}]
    return evidence


@app.get("/api/jobs/{job_id}")
def detail(job_id: str, workspace: Workspace = "real"):
    with db() as conn:
        job = job_detail(conn, job_id, workspace)
    if not job:
        raise HTTPException(404, "Job not found")
    return job


def job_detail(conn, job_id, workspace):
    job = conn.execute(
        f"""SELECT {JOB_CARD_COLUMNS}, {JOB_DATES}, j.posting->>'description' AS description,
                   CASE WHEN j.posting->>'tracker_import' IS DISTINCT FROM 'true'
                          OR j.url IS DISTINCT FROM j.posting->>'application_url' THEN NULLIF(j.url,'') END AS posting_url,
                   COALESCE(a.result#>>'{{employer_evidence,quote}}', j.posting->>'employer_hq_evidence') AS hq_evidence,
                   a.result#>>'{{employer_evidence,source_url}}' AS hq_source, j.restore_override AS restored_screening,
                   EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board) AS has_live_source,
                   (a.version IS NOT NULL) AS has_current_assessment,
                   {LOCATION_SCOPE} AS location_scope, work_location.source_url AS location_source,
                   COALESCE(work_location.evidence, j.posting->>'location_evidence', j.posting->>'location') AS location_evidence,
                   COALESCE(a.result, '{{}}') AS result {JOBS} {WORK_LOCATION_JOIN} WHERE j.id=%(id)s AND {IN_WORKSPACE}""",
        {"id": job_id, "demo": workspace == "demo"}).fetchone()
    if not job:
        return None
    result = job.pop("result")
    screening_location = (result.get("remote_evidence") or {}).get("quote") or job["location_evidence"]
    evidence = screening_evidence(result, job["location_scope"], screening_location)
    return {**job, "evidence": evidence, "profile_facts": result.get("profile_facts", []),
            "uncertainties": result.get("uncertainties", []), "review_question": result.get("review_question")}


def record_decision(conn, job_id, version, action, source, reason, evidence):
    row = conn.execute("""
        INSERT INTO decision_feedback(job_id,version,action,source,reason,evidence,event_id)
        VALUES (%s,%s,%s,%s,%s,%s,(SELECT max(id) FROM application_events WHERE job_id=%s))
        RETURNING id""", (job_id, version, action, source, reason, Jsonb(evidence), job_id)).fetchone()
    return row["id"]


@app.post("/api/jobs/{job_id}/skip")
def skip(job_id: str, request: DecisionRequest, workspace: Workspace = "real"):
    with db() as conn:
        job = conn.execute(
            f"""SELECT j.current_version, j.status, a.result, {LOCATION_SCOPE} AS location_scope,
                       COALESCE(a.result#>>'{{remote_evidence,quote}}', j.posting->>'location_evidence', j.posting->>'location') AS location
                {JOBS} WHERE j.id=%(id)s AND {IN_WORKSPACE} FOR UPDATE OF j""",
            {"id": job_id, "demo": workspace == "demo"}).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        if job["current_version"] != request.version or job["status"] != (request.expected_status or "Not applied yet") or job["status"] == "Decided not to apply":
            raise HTTPException(409, "This job has changed. Refresh and try again.")
        result = job["result"] or {}
        evidence = {"reason": result.get("reason", ""), "evidence": screening_evidence(result, job["location_scope"], job["location"]), "previous_status": job["status"]}
        record_status(conn, job_id, "Decided not to apply")
        decision_id = record_decision(conn, job_id, request.version, "skip", "review", request.reason, evidence)
    return {"skipped": True, "decision_id": decision_id}


@app.get("/api/screening-feedback")
def feedback(workspace: Workspace = "real"):
    with db() as conn:
        entries = conn.execute(
            f"""SELECT f.id, f.action, f.source, f.reason, f.evidence, f.created_at, j.id AS job_id, j.title, j.company
                FROM (SELECT *, lead(action) OVER (PARTITION BY job_id ORDER BY id) AS next_action
                      FROM decision_feedback) f JOIN jobs j ON j.id=f.job_id
                WHERE {IN_WORKSPACE} AND f.next_action IS DISTINCT FROM 'undo' AND f.reason <> '' ORDER BY f.created_at DESC, f.id DESC""",
            {"demo": workspace == "demo"}).fetchall()
    return {"entries": entries}


@app.post("/api/jobs/{job_id}/restore")
def restore(job_id: str, request: DecisionRequest, workspace: Workspace = "real"):
    params = {"id": job_id, "version": request.version, "demo": workspace == "demo"}
    with db() as conn:
        job = conn.execute(
            f"""SELECT j.current_version, j.status, j.restore_override, ({SCREENED_OUT}) AS eligible,
                       {LOCATION_SCOPE} AS location_scope,
                       COALESCE(a.result#>>'{{remote_evidence,quote}}', j.posting->>'location_evidence', j.posting->>'location') AS location, a.result
                {JOBS} WHERE j.id=%(id)s AND {IN_WORKSPACE} FOR UPDATE OF j""", params).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        if job["current_version"] != request.version or (request.expected_status and job["status"] != request.expected_status):
            raise HTTPException(409, "This job has changed. Refresh and try again.")

        result = job["result"] or {}
        geography = job["location_scope"] == "excluded"
        evidence = screening_evidence(result, job["location_scope"], job["location"])
        snapshot = {"version": request.version, "outcome": result.get("outcome") or "excluded",
                    "reason": result.get("reason") or ("Location did not match the search criteria." if geography else ""),
                    "evidence": evidence, "screening_stage": "geography" if geography else result.get("screening_stage")}
        previous = job["restore_override"]
        if job["status"] == "Decided not to apply":
            source = "skipped"
            original = previous or (snapshot if geography or result.get("outcome") in ("excluded", "deferred") else {})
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
def undo(job_id: str, request: UndoRequest, workspace: Workspace = "real"):
    with db() as conn:
        job = conn.execute(f"SELECT j.current_version, j.status, j.restore_override FROM jobs j WHERE j.id=%(id)s AND {IN_WORKSPACE} FOR UPDATE", {"id": job_id, "demo": workspace == "demo"}).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        decision = conn.execute("SELECT *, (SELECT max(id) FROM application_events WHERE job_id=%s) AS current_event FROM decision_feedback WHERE job_id=%s ORDER BY id DESC LIMIT 1", (job_id, job_id)).fetchone()
        if not decision or decision["id"] != request.decision_id or job["current_version"] != request.version or decision["version"] != request.version or decision["event_id"] != decision["current_event"]:
            raise HTTPException(409, "This job has changed. Refresh and try again.")
        if decision["action"] == "skip" and job["status"] == "Decided not to apply":
            record_status(conn, job_id, decision["evidence"].get("previous_status", "Not applied yet"))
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
def review(job_id: str, request: ReviewRequest, workspace: Workspace = "real"):
    with db() as conn:
        queued = conn.execute(
            f"""UPDATE assessments a SET review=%(review)s, state='queued'
                FROM jobs j WHERE j.id=%(id)s AND a.version=j.current_version AND a.version=%(version)s
                AND j.status='Not applied yet' AND a.state='review' AND {IN_WORKSPACE} RETURNING a.version""",
            {"review": Jsonb(request.model_dump(exclude={"version"})), "id": job_id,
             "version": request.version, "demo": workspace == "demo"},
        ).fetchone()
    if not queued:
        raise HTTPException(409, "This version no longer needs a review. Refresh the job.")
    return {"queued": True}


@app.put("/api/jobs/{job_id}/application")
def application(job_id: str, request: ApplicationRequest, workspace: Workspace = "real"):
    with db() as conn:
        found = conn.execute(f"SELECT j.status FROM jobs j WHERE j.id=%(id)s AND {IN_WORKSPACE} FOR UPDATE",
                             {"id": job_id, "demo": workspace == "demo"}).fetchone()
        if not found:
            raise HTTPException(404, "Job not found")
        if request.expected_status is not None and found["status"] not in (request.expected_status, request.status):
            raise HTTPException(409, "Job status changed. Review the current status and try again.")
        if request.expected_event_id is not None:
            latest = conn.execute(
                "SELECT max(id) AS id FROM application_events WHERE job_id=%s", (job_id,),
            ).fetchone()["id"]
            if latest != request.expected_event_id:
                raise HTTPException(409, "Job status changed. Review the current status and try again.")
        event_id = record_status(conn, job_id, request.status)
    return {"status": request.status, "event_id": event_id}


@app.post("/api/runs", status_code=202)
def run(request: RunRequest):
    if request.kind == "demo" and (pilot_enabled() or os.getenv("ROLEWATCH_ENABLE_REPLAY") != "1"):
        raise HTTPException(403, "Synthetic runs are available in local replay environments.")
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(111917)")
        if request.kind == "search":
            if error := search_setup_error(saved_criteria(conn)):
                raise HTTPException(422, error)
        existing = conn.execute(
            "SELECT id FROM runs WHERE kind=%s AND state IN ('running','queued','screening') LIMIT 1", (request.kind,),
        ).fetchone()
        run_id = existing["id"] if existing else enqueue_run(conn, request.kind)
        event("run_queued", run_id=str(run_id), kind=request.kind, outcome="existing" if existing else "queued")
        return {"id": run_id}


RECENT_RUNS = "FROM runs WHERE (kind='demo')=%s ORDER BY created_at DESC, id DESC"
RUN_PHASE = "CASE r.state WHEN 'complete' THEN 'ready' WHEN 'running' THEN 'collecting' ELSE r.state END"
_LEGACY_WORKDAY_RATE_LIMIT = r"^((HTTPError: )?HTTP Error 429: Workday rate limited requests\.|(OSError: )?Workday rate limited requests \(HTTP 429\)\.)"


def _run_failure_category(category, error):
    return f"COALESCE({category}, CASE WHEN {error} ~ '{_LEGACY_WORKDAY_RATE_LIMIT}' THEN 'rate_limited' ELSE 'failed' END)"


RUN_SOURCE_FAILURES = f"""(SELECT COALESCE(jsonb_agg(DISTINCT jsonb_build_object(
    'name', name, 'error', CASE WHEN classified.category <> 'rate_limited' THEN error END,
    'category', classified.category)), '[]') FROM (
    SELECT x->>'name' AS name,x->>'error' AS error,x->>'category' AS category
    FROM jsonb_array_elements(r.sources) x WHERE x->>'state' IN ('error','partial')
    UNION ALL SELECT COALESCE(board->>'name','Exa page verification'),error,failure_category
    FROM discovery_leads WHERE run_id=r.id AND state='board_unavailable'
) failures CROSS JOIN LATERAL (
    SELECT {_run_failure_category('failures.category', 'error')} AS category
) classified)"""


@app.get("/api/runs/latest")
def latest_run(workspace: Workspace = "real", include_onboarding: bool = False):
    demo = workspace == "demo"
    with db() as conn:
        row = conn.execute(f"""
            SELECT r.created_at, r.finished_at, {RUN_PHASE} AS phase,
                   jsonb_array_length({RUN_SOURCE_FAILURES}) AS source_failure_count,
                   EXISTS (
                        SELECT FROM (SELECT id,state {RECENT_RUNS} LIMIT 50) recent
                        WHERE recent.state IN ('queued','running','screening') OR EXISTS (
                            SELECT FROM assessments a WHERE a.run_id=recent.id AND a.state IN ('queued','running')
                        )
                   ) AS watching
            FROM (SELECT id,created_at,finished_at,state,sources {RECENT_RUNS} LIMIT 1) r
        """, (demo, demo)).fetchone()
        summary = {"latest": row, "watching": row.pop("watching") if row else False}
        if include_onboarding and not demo:
            summary["latest_search"] = conn.execute(f"""
                SELECT r.created_at, r.finished_at, {RUN_PHASE} AS phase
                FROM runs r WHERE r.kind='search' ORDER BY r.created_at DESC, r.id DESC LIMIT 1
            """).fetchone()
            summary["onboarding"] = inbox_onboarding(conn)
        return summary


@app.post("/api/onboarding/dismiss")
def dismiss_onboarding():
    with db() as conn:
        conn.execute("""
            UPDATE profile SET data=data || '{"onboarding_hidden":true}'
            WHERE NOT data @> '{"onboarding_hidden":true}'
        """)
    return {"hidden": True}


@app.get("/api/runs")
def runs(workspace: Workspace = "real"):
    with db() as conn:
        return conn.execute(f"""
            SELECT r.id,r.kind,r.created_at,r.finished_at,r.seen,r.new_versions,r.error,
                   {RUN_PHASE} AS phase,
                   m.pending AS pending_assessments, m.review AS waiting_for_review,
                   m.errors AS failed_assessments, m.matches,
                   jsonb_array_length(r.sources) AS source_checks,
                   CASE WHEN r.kind='links' THEN (
                       SELECT COALESCE(jsonb_agg(jsonb_build_object('url',d.url,'state',d.state,
                           'error',CASE WHEN {_run_failure_category('d.failure_category', 'd.error')} <> 'rate_limited'
                                        THEN d.error END)
                           ORDER BY d.url), '[]')
                       FROM discovery_leads d WHERE d.run_id=r.id
                   ) END AS link_results,
                   (SELECT jsonb_object_agg(disposition, n) FROM (
                        SELECT disposition, count(*) AS n FROM run_postings
                        WHERE run_id=r.id GROUP BY disposition
                    ) counts) AS postings,
                   (SELECT jsonb_build_object('title',j.title,'company',j.company)
                    FROM assessments a JOIN jobs j ON j.id=a.job_id
                    WHERE a.run_id=r.id AND a.state='running' LIMIT 1) AS current_assessment,
                   {RUN_SOURCE_FAILURES} AS source_failures
            FROM (SELECT * {RECENT_RUNS} LIMIT 50) r
            CROSS JOIN LATERAL (
              SELECT count(*) FILTER (WHERE state IN ('queued','running')) AS pending,
                     count(*) FILTER (WHERE state='review') AS review,
                     count(*) FILTER (WHERE state='error') AS errors,
                     count(*) FILTER (WHERE {MATCH}) AS matches
              FROM assessments a WHERE a.run_id=r.id
            ) m
            ORDER BY r.created_at DESC, r.id DESC
        """, (workspace == "demo",)).fetchall()


@app.post("/api/sources", status_code=201)
def create_source(source: SourceRequest):
    try:
        with db() as conn:
            return add_source(conn, source.name.strip() or source.url, source.kind, source.url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/companies")
def companies():
    with db() as conn:
        watched = conn.execute("SELECT id,name,kind,url FROM sources WHERE watched ORDER BY lower(name), url").fetchall()
        blocked = conn.execute("SELECT name FROM employer_exclusions ORDER BY name").fetchall()
    return {"watched": watched, "blocked": [row["name"] for row in blocked]}


@app.post("/api/companies/watch", status_code=201)
def watch_company(company: WatchCompanyRequest):
    try:
        kind, url = watchable_board(company.url.strip())
        if not (name := " ".join(company.name.split())):
            raise ValueError("Enter the company name.")
        with db() as conn:
            return add_source(conn, name, kind, url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.delete("/api/sources/{source_id}")
def remove_source(source_id: str):
    with db() as conn:
        removed = conn.execute("UPDATE sources SET watched=false WHERE id=%s RETURNING id", (source_id,)).fetchone()
        if removed:
            record_presence(conn, source_id, [], complete=True)
    return {"removed": True}


@app.put("/api/companies/block")
def block_company(company: BlockCompanyRequest):
    name = " ".join(company.name.split())
    if not name:
        raise HTTPException(422, "Enter the company name.")
    with db() as conn:
        name = conn.execute(f"SELECT {COMPANY_NAME_KEY_SQL.format('%s')} AS name", (name,)).fetchone()["name"]
        if company.blocked:
            conn.execute("INSERT INTO employer_exclusions(name) VALUES (%s) ON CONFLICT DO NOTHING", (name,))
        else:
            conn.execute("DELETE FROM employer_exclusions WHERE name=%s", (name,))
    return {"name": name, "blocked": company.blocked}


def update_skill_gaps(profile: dict, gaps: list[str] | None):
    known = {fact["text"].removeprefix("Skill: ").casefold() for fact in profile["facts"]
             if fact["id"].startswith("skill-")}
    missing = {}
    for skill in gaps if gaps is not None else profile.get("missing_skills", []):
        key = skill.casefold()
        if key not in known:
            missing.setdefault(key, skill)
    if missing:
        profile["missing_skills"] = list(missing.values())
    else:
        profile.pop("missing_skills", None)


def public_profile(data):
    profile = {key: item for key, item in data.items() if key not in ("resume_evidence", "criteria")}
    if "resume" in profile:
        profile["resume"] = {key: value for key, value in profile["resume"].items() if key != "imported_work"}
    return profile


@app.get("/api/profile")
def profile():
    with db() as conn:
        return public_profile(profile_data(conn))


@app.put("/api/profile")
def update_profile(profile: Profile):
    languages = sorted({language.strip().casefold() for language in profile.languages if language.strip()})
    with db() as conn:
        saved = {**profile_data(conn, lock=True), "facts": profile.model_dump()["facts"], "languages": languages}
        for key in ("work_history", "education", "certifications"):
            rows = getattr(profile, key)
            if rows is not None:
                saved[key] = [row.model_dump() for row in rows]
        saved["facts"] = resume.profile_facts(saved)
        update_skill_gaps(saved, profile.missing_skills)
        save_profile(conn, saved)
    return public_profile(saved)


@app.get("/api/countries")
def countries():
    from .collector import _COUNTRIES
    return {"countries": _COUNTRIES["names"], "regions": EMPLOYER_REGIONS,
            "subregions": EMPLOYER_SUBREGIONS, "legacy_regions": LEGACY_EMPLOYER_REGIONS}


@app.get("/api/criteria")
def get_criteria():
    with db() as conn:
        return saved_criteria(conn)


@app.post("/api/profile/work-suggestions")
def work_suggestions(request: SearchTargetPrompt, http_request: Request):
    model = os.getenv("ROLEWATCH_MODEL", "").strip()
    if not model:
        http_request.state.reason = "model_unconfigured"
        raise HTTPException(503, "AI suggestions are unavailable. You can enter your own titles and responsibilities below.")
    with db() as conn:
        data = profile_data(conn)
    if not any(data.get(key) for key in ("facts", "work_history", "education", "certifications")):
        http_request.state.reason = "profile_evidence_missing"
        raise HTTPException(422, "Import a résumé or add and save profile experience first.")
    try:
        with stage("search_suggestions", provider="model"):
            return suggest_search_targets(model, data, request.prompt)
    except (OpenAIError, ValueError) as exc:
        http_request.state.reason = "suggestions_failed"
        raise HTTPException(502, "Could not suggest search targets. Try again or enter your own titles and responsibilities.") from exc


@app.put("/api/criteria")
def update_criteria(criteria: SearchCriteria):
    settings = criteria.model_dump()
    if error := search_setup_error(settings):
        raise HTTPException(422, error)
    with db() as conn:
        from .store import assessment_mode, screening_profile, settle_run, version_posting
        old = profile_data(conn, lock=True)
        updated = {**old, "criteria": settings}
        save_profile(conn, updated)
        if screening_profile(old) != screening_profile(updated) or has_retired_employer_exclusions(old.get("criteria", {})):
            jobs = conn.execute(f"SELECT j.posting FROM jobs j WHERE {REAL_JOB} AND ({OPEN})").fetchall()
            if jobs:
                run_id = enqueue_run(conn, "live")
                mode = assessment_mode("live")
                count = sum(version_posting(conn, job["posting"], updated, mode, run_id) for job in jobs)
                conn.execute("""UPDATE runs SET state='screening',collection_started_at=now(),sources=%s,
                                seen=%s,new_versions=%s WHERE id=%s""",
                             (Jsonb([{"id": "criteria", "state": "ok"}]), len(jobs), count, run_id))
                settle_run(conn, run_id, collected=True)
    return settings


def preview_resume(text: str, filename: str):
    with db() as conn:
        current = profile_data(conn)
    return resume.preview(current, text, filename)


@app.post("/api/profile/resume/preview")
async def create_resume_preview(request: Request):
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
    phase = "parse"
    try:
        if content_type == "application/pdf":
            text = await run_in_threadpool(resume.pdf_text, bytes(body))
            filename = unquote(request.headers.get("x-resume-name", "Résumé.pdf"))
        elif content_type == docx:
            text = await run_in_threadpool(resume.docx_text, bytes(body))
            filename = unquote(request.headers.get("x-resume-name", "Résumé.docx"))
        else:
            try:
                text = bytes(body).decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValueError("Save the TXT file with UTF-8 encoding and upload it again.") from exc
            filename = unquote(request.headers.get("x-resume-name", "Résumé.txt"))
        phase = "preview"
        with stage("resume_preview"):
            return await run_in_threadpool(preview_resume, text, filename)
    except RuntimeError as exc:
        request.state.reason = "resume_dependency_unavailable"
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        request.state.reason = "resume_parse_invalid" if phase == "parse" else "resume_invalid"
        raise HTTPException(422, str(exc)) from exc


@app.put("/api/profile/resume")
def save_resume(request: resume.ResumeImport):
    with db() as conn:
        try:
            saved = resume.merge(profile_data(conn, lock=True), request, datetime.now(timezone.utc).isoformat())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        update_skill_gaps(saved, None)
        save_profile(conn, saved)
    return public_profile(saved)
