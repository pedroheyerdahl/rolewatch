"""Local HTTP interface for the Jobs, Search criteria and Profile screens."""
import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from . import resume
from .baseline import router as baseline_router
from .calibration import review_scores
from .collector import SOURCE_KINDS
from .criteria import SearchCriteria, criteria_from
from .queues import MATCH, NEEDS_REVIEW, SCREENED_OUT, TO_REVIEW, VISIBLE
from .store import STATUSES, add_source, db, enqueue_run, initialize, profile_data, record_status, save_profile


@asynccontextmanager
async def lifespan(_app):
    initialize()
    yield


app = FastAPI(title="Rolewatch", lifespan=lifespan)
app.include_router(baseline_router)
Workspace = Literal["real", "demo"]


class RunRequest(BaseModel):
    kind: Literal["demo", "search"]


class ReviewRequest(BaseModel):
    decision: Literal["accept", "decline"]
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str = Field(default="", max_length=650)


class RestoreRequest(BaseModel):
    version: str = Field(pattern=r"^[0-9a-f]{64}$")


class ApplicationRequest(BaseModel):
    status: Literal[STATUSES]
    expected_status: Literal[STATUSES] | None = None


class Fact(BaseModel):
    id: str = Field(min_length=1, max_length=96)
    text: str = Field(min_length=5, max_length=2000)


class Profile(BaseModel):
    facts: list[Fact] = Field(max_length=80)
    languages: list[str] = Field(max_length=20)

    @field_validator("facts")
    @classmethod
    def unique_ids(cls, facts):
        if len({fact.id for fact in facts}) != len(facts):
            raise ValueError("Profile fact IDs must be unique")
        return facts


class SourceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal[SOURCE_KINDS]
    url: str = Field(min_length=1, max_length=1000)


@app.get("/api/health")
def health():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


# Which jobs the inbox shows. Demo postings live in their own workspace.
JOBS = "FROM jobs j LEFT JOIN assessments a ON a.version=j.current_version"
IN_WORKSPACE = "j.duplicate_of IS NULL AND COALESCE((j.posting->'raw'->>'demo')::boolean,false)=%(demo)s"
JOB_DATE = "COALESCE(status_changed_at, posted_at, found_at)"
JOB_ORDER = f"""
    preference DESC,
    CASE %(queue)s WHEN 'applications' THEN status_changed_at
                   WHEN 'review' THEN found_at END DESC NULLS LAST,
    {JOB_DATE} DESC NULLS LAST, id
"""
PUBLISHED = "COALESCE(j.posting#>>'{raw,publishedAt}',j.posting#>>'{raw,first_published}')"
JOB_COLUMNS = f"""
       j.id,j.title,j.company,j.url,j.posting->>'location' AS location,
       j.posting->>'salary' AS salary,j.status,j.next_action,
       j.posting->>'application_url' AS application_url,
       (SELECT e.recorded_at FROM application_events e WHERE e.job_id=j.id AND e.status=j.status
        ORDER BY e.id DESC LIMIT 1) AS status_changed_at,
       CASE WHEN pg_input_is_valid({PUBLISHED}, 'timestamptz') THEN {PUBLISHED}::timestamptz END AS posted_at,
       (SELECT min(r.created_at) FROM assessments seen JOIN runs r ON r.id=seen.run_id
        WHERE seen.job_id=j.id) AS found_at,
       CASE WHEN a.state IN ('queued','running','error') THEN a.state
            ELSE COALESCE(a.result->>'outcome', a.state, 'unassessed') END AS outcome,
       COALESCE(a.result->>'reason', a.error, CASE WHEN j.posting->>'location_scope'='excluded' THEN 'Location did not match the search criteria.' END, '') AS reason,
       COALESCE(a.state='review', false) AS review_pending,
       COALESCE(({SCREENED_OUT}), false) AS screened_out,
       (j.restore_override IS NOT NULL) AS restored, j.current_version AS version,
       CASE WHEN j.posting->>'location_scope'='excluded' THEN 'geography'
            ELSE a.result->>'screening_stage' END AS screening_stage
"""


@app.get("/api/jobs/browse")
def browse_jobs(limit: int = Query(100, ge=1, le=250), offset: int = Query(0, ge=0),
                workspace: Workspace = "real", status: list[str] = Query(default=[]),
                title: list[str] = Query(default=[]), place: list[str] = Query(default=[]),
                queue: Literal["review", "applications", "all", "screened_out"] = "all",
                days: Literal["7", "30"] | None = None):
    if any(value not in (*STATUSES, "Needs review") for value in status):
        raise HTTPException(422, "Unknown job status")
    params = {"demo": workspace == "demo", "status": status, "title": title, "place": place,
              "limit": limit, "offset": offset, "days": days, "queue": queue}
    with db() as conn:
        scores = {}
        if workspace == "real" and queue == "review":
            titles = conn.execute(f"""SELECT DISTINCT j.title {JOBS}
                WHERE {IN_WORKSPACE} AND ({TO_REVIEW})""", params).fetchall()
            if titles:
                scores = review_scores(conn, [row["title"] for row in titles])
        params["preferences"] = Jsonb(scores)
        rows = conn.execute(f"""
        WITH entries AS (
            SELECT {JOB_COLUMNS},
                COALESCE((%(preferences)s::jsonb ->> j.title)::float, 0) AS preference,
                CASE WHEN {NEEDS_REVIEW} THEN 'Needs review' ELSE j.status END AS display_status,
                ARRAY(SELECT DISTINCT btrim(value) FROM regexp_split_to_table(
                    COALESCE(NULLIF(btrim(j.posting->>'location'), ''), 'Not disclosed'), '[|;]'
                ) AS value WHERE btrim(value) <> '') AS places
            {JOBS} WHERE {IN_WORKSPACE} AND (CASE WHEN %(queue)s='screened_out' THEN ({SCREENED_OUT}) ELSE ({VISIBLE}) END)
              AND CASE %(queue)s
                    WHEN 'review' THEN j.status='Not applied yet'
                    WHEN 'applications' THEN j.status NOT IN ('Not applied yet','Decided not to apply')
                    ELSE true
                  END
        ), choices AS (
            SELECT *,
                (cardinality(%(title)s::text[]) = 0 OR title = ANY(%(title)s)) AS title_ok,
                (cardinality(%(place)s::text[]) = 0 OR places && %(place)s) AS place_ok,
                (cardinality(%(status)s::text[]) = 0 OR display_status = ANY(%(status)s)) AS status_ok
            FROM entries
            WHERE %(days)s::int IS NULL OR {JOB_DATE} >= now() - make_interval(days => %(days)s::int)
        ), filtered AS (
            SELECT * FROM choices WHERE title_ok AND place_ok AND status_ok
        ), page AS (
            SELECT * FROM filtered
            ORDER BY {JOB_ORDER} LIMIT %(limit)s OFFSET %(offset)s
        ), counts AS (
            -- Each facet counts the jobs that pass the other two filters.
            SELECT facet, value, count(*) FILTER (WHERE compatible) AS count
            FROM choices CROSS JOIN LATERAL (
                SELECT 'title' AS facet, title AS value, place_ok AND status_ok AS compatible
                UNION ALL SELECT 'place', unnest(places), title_ok AND status_ok
                UNION ALL SELECT 'status', display_status, title_ok AND place_ok
            ) options
            GROUP BY facet, value
        )
        SELECT (SELECT count(*) FROM filtered) AS total,
               (SELECT COALESCE(jsonb_agg(to_jsonb(page) - ARRAY[
                       'places','display_status','title_ok','place_ok','status_ok','preference'
                   ] ORDER BY {JOB_ORDER}), '[]'::jsonb) FROM page) AS jobs,
               (SELECT COALESCE(jsonb_agg(counts ORDER BY count DESC, lower(value), value), '[]'::jsonb)
                FROM counts) AS facets
        """, params).fetchone()
    facets = {name: [] for name in ("title", "place", "status")}
    for option in rows["facets"]:
        facets[option.pop("facet")].append(option)
    return {"jobs": rows["jobs"], "total": rows["total"], "facets": facets}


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
        job = conn.execute(
            f"""SELECT {JOB_COLUMNS}, j.posting->>'description' AS description, j.restore_override AS restored_screening,
                       j.posting->>'location_scope' AS location_scope,
                       COALESCE(j.posting->>'location_evidence', j.posting->>'location') AS location_evidence,
                       COALESCE(a.result, '{{}}') AS result {JOBS} WHERE j.id=%(id)s AND {IN_WORKSPACE}""",
            {"id": job_id, "demo": workspace == "demo"}).fetchone()
    if not job:
        raise HTTPException(404, "Job not found")
    result = job.pop("result")
    evidence = screening_evidence(result, job.pop("location_scope"), job.pop("location_evidence"))
    return {**job, "evidence": evidence, "profile_facts": result.get("profile_facts", []),
            "uncertainties": result.get("uncertainties", []), "review_question": result.get("review_question")}


@app.post("/api/jobs/{job_id}/restore")
def restore(job_id: str, request: RestoreRequest, workspace: Workspace = "real"):
    params = {"id": job_id, "version": request.version, "demo": workspace == "demo"}
    with db() as conn:
        job = conn.execute(
            f"""SELECT j.current_version, j.restore_override, ({SCREENED_OUT}) AS eligible,
                       j.posting->>'location_scope' AS location_scope,
                       COALESCE(j.posting->>'location_evidence', j.posting->>'location') AS location, a.result
                {JOBS} WHERE j.id=%(id)s AND {IN_WORKSPACE} FOR UPDATE OF j""", params).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        if job["current_version"] != request.version:
            raise HTTPException(409, "This job has changed. Refresh and try again.")
        if job["restore_override"] is not None:
            if job["restore_override"].get("version") == request.version:
                return {"restored": True}
            raise HTTPException(409, "This job has already been restored. Refresh the job.")
        if not job["eligible"]:
            raise HTTPException(409, "This job is no longer screened out. Refresh the job.")
        result = job["result"] or {}
        geography = job["location_scope"] == "excluded"
        snapshot = {"version": request.version,
                    "outcome": result.get("outcome") or "excluded",
                    "reason": result.get("reason") or ("Location did not match the search criteria." if geography else ""),
                    "evidence": screening_evidence(result, job["location_scope"], job["location"]),
                    "screening_stage": "geography" if geography else result.get("screening_stage")}
        conn.execute("UPDATE jobs SET restore_override=%s WHERE id=%s", (Jsonb(snapshot), job_id))
    return {"restored": True}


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
        record_status(conn, job_id, request.status)
    return {"status": request.status}


@app.post("/api/runs", status_code=202)
def run(request: RunRequest):
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(111917)")
        existing = conn.execute(
            "SELECT id FROM runs WHERE kind=%s AND state IN ('running','queued','screening') LIMIT 1", (request.kind,),
        ).fetchone()
        return {"id": existing["id"] if existing else enqueue_run(conn, request.kind)}


@app.get("/api/runs")
def runs(workspace: Workspace = "real"):
    with db() as conn:
        return conn.execute(f"""
            SELECT r.id,r.kind,r.created_at,r.finished_at,r.seen,r.new_versions,r.error,
                   CASE r.state WHEN 'complete' THEN 'ready' WHEN 'running' THEN 'collecting' ELSE r.state END AS phase,
                   m.pending AS pending_assessments, m.review AS waiting_for_review,
                   m.errors AS failed_assessments, m.matches,
                   jsonb_array_length(r.sources) AS source_checks,
                   (SELECT jsonb_object_agg(disposition, n) FROM (
                        SELECT disposition, count(*) AS n FROM run_postings
                        WHERE run_id=r.id GROUP BY disposition
                    ) counts) AS postings,
                   (SELECT jsonb_build_object('title',j.title,'company',j.company)
                    FROM assessments a JOIN jobs j ON j.id=a.job_id
                    WHERE a.run_id=r.id AND a.state='running' LIMIT 1) AS current_assessment,
                   (SELECT COALESCE(jsonb_agg(failure), '[]') FROM (
                      SELECT jsonb_build_object('name',x->>'name','error',x->>'error') AS failure
                      FROM jsonb_array_elements(r.sources) x WHERE x->>'state'='error'
                      UNION SELECT jsonb_build_object('name',board->>'name','error',error)
                      FROM discovery_leads WHERE run_id=r.id AND state='board_unavailable'
                   ) failures) AS source_failures
            FROM (SELECT * FROM runs WHERE (kind='demo')=%s ORDER BY created_at DESC LIMIT 50) r
            CROSS JOIN LATERAL (
              SELECT count(*) FILTER (WHERE state IN ('queued','running')) AS pending,
                     count(*) FILTER (WHERE state='review') AS review,
                     count(*) FILTER (WHERE state='error') AS errors,
                     count(*) FILTER (WHERE {MATCH}) AS matches
              FROM assessments a WHERE a.run_id=r.id
            ) m
            ORDER BY r.created_at DESC
        """, (workspace == "demo",)).fetchall()


@app.post("/api/sources", status_code=201)
def create_source(source: SourceRequest):
    try:
        with db() as conn:
            return add_source(conn, source.name.strip() or source.url, source.kind, source.url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def public_profile(data):
    return {key: item for key, item in data.items() if key not in ("resume_evidence", "criteria")}


@app.get("/api/profile")
def profile():
    with db() as conn:
        return public_profile(profile_data(conn))


@app.put("/api/profile")
def update_profile(profile: Profile):
    languages = sorted({language.strip().casefold() for language in profile.languages if language.strip()})
    with db() as conn:
        saved = {**profile_data(conn, lock=True), "facts": profile.model_dump()["facts"], "languages": languages}
        save_profile(conn, saved)
    return public_profile(saved)


@app.get("/api/criteria")
def get_criteria():
    with db() as conn:
        return criteria_from(profile_data(conn))


@app.put("/api/criteria")
def update_criteria(criteria: SearchCriteria):
    # Titles only guide discovery. Screening matches a posting against the wanted work.
    # Checked on save only, so criteria saved before this rule still load.
    if not criteria.skills:
        raise HTTPException(422, "Add the work you want.")
    with db() as conn:
        save_profile(conn, {**profile_data(conn, lock=True), "criteria": criteria.model_dump()})
    return criteria.model_dump()


def preview_resume(text, filename: str):
    if not isinstance(text, str):
        raise ValueError("Paste plain résumé text.")
    with db() as conn:
        current = profile_data(conn)
    return resume.preview(current, text, filename)


@app.post("/api/profile/resume/preview")
async def create_resume_preview(request: Request):
    content_type = request.headers.get("content-type", "").split(";")[0]
    if content_type not in ("application/pdf", "application/json"):
        raise HTTPException(415, "Choose a PDF file or paste your résumé.")
    limit = resume.MAX_PDF_BYTES if content_type == "application/pdf" else resume.MAX_RESUME_TEXT * 6 + 1000
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "The résumé exceeds the import size limit.")
        body.extend(chunk)
    try:
        if content_type == "application/pdf":
            text = await run_in_threadpool(resume.pdf_text, bytes(body))
            filename = unquote(request.headers.get("x-resume-name", "Résumé.pdf"))
        else:
            data = json.loads(body)
            text = data.get("text") if isinstance(data, dict) else None
            filename = "Pasted résumé"
        return await run_in_threadpool(preview_resume, text, filename)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.put("/api/profile/resume")
def save_resume(request: resume.ResumeImport):
    with db() as conn:
        try:
            saved = resume.merge(profile_data(conn, lock=True), request, datetime.now(timezone.utc).isoformat())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        save_profile(conn, saved)
    return public_profile(saved)
