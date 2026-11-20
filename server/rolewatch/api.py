"""Local HTTP interface for collection, evidence and application state."""
import json
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from typing import Literal
from urllib.parse import unquote, urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from . import resume
from .criteria import SearchCriteria, criteria_from, set_criteria
from .retrieval import index_facts
from .store import (JOB_COLUMNS, JOB_JOIN, JOB_QUERY, STATUSES, db, digest, enqueue_run,
                    evidence_namespace, initialize, update_application)


@asynccontextmanager
async def lifespan(_app):
    initialize()
    yield


app = FastAPI(title="Rolewatch", lifespan=lifespan)


class RunRequest(BaseModel):
    kind: Literal["demo", "live", "discovery", "search"]


class ReviewRequest(BaseModel):
    decision: Literal["accept", "decline"]
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str = Field(default="", max_length=650)


class ApplicationRequest(BaseModel):
    status: str | None = None
    next_action: str | None = Field(default=None, max_length=120)
    follow_up_on: date | None = None

    @field_validator("status")
    @classmethod
    def known(cls, value):
        if value is not None and value not in STATUSES:
            raise ValueError("Unsupported application status")
        return value


class Fact(BaseModel):
    id: str = Field(min_length=1, max_length=96)
    text: str = Field(min_length=5, max_length=2000)


class Profile(BaseModel):
    facts: list[Fact] = Field(max_length=80)
    languages: list[str] = Field(max_length=20)
    country: str = Field(default="Brazil", max_length=64)
    salary_reference: int = Field(gt=0, le=10_000_000)
    salary_preferred: int = Field(gt=0, le=10_000_000)

    @field_validator("country")
    @classmethod
    def supported_country(cls, value):
        if value.casefold().strip() not in ("brazil", "brasil", "br"):
            raise ValueError("This release screens for work from Brazil.")
        return "Brazil"


class SourceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["ashby", "greenhouse", "lever"]
    url: str = Field(min_length=1, max_length=1000)


@app.get("/api/health")
def health():
    with db() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


ON_BOARD = "EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board)"
UNACTED = f"j.status='Not applied yet' AND j.posting->>'location_scope' IS DISTINCT FROM 'excluded' AND {ON_BOARD}"
MATCH_OUTCOME = "a.state='complete' AND a.result->>'outcome' IN ('strong','plausible')"
MATCHES = f"{UNACTED} AND {MATCH_OUTCOME}"
NEEDS_REVIEW = f"{UNACTED} AND a.state='review'"
APPLIED = "j.status NOT IN ('Not applied yet','Decided not to apply')"
SKIPPED = "j.status='Decided not to apply'"
HISTORY = "j.status <> 'Not applied yet'"
TRACKED = f"(({MATCHES}) OR ({HISTORY}))"
VISIBLE = f"({TRACKED} OR ({NEEDS_REVIEW}))"
JOB_DATE = "COALESCE(status_changed_at, posted_at, found_at)"
JOB_ORDER = f"{JOB_DATE} DESC NULLS LAST, id"


@app.get("/api/summary")
def summary(workspace: Literal["real", "demo"] = "real"):
    demo = workspace == "demo"
    with db() as conn:
        row = conn.execute(f"""
            SELECT count(*) AS jobs,
              count(*) FILTER (WHERE {MATCHES}) AS matches,
              count(*) FILTER (WHERE {NEEDS_REVIEW}) AS needs_review,
              count(*) FILTER (WHERE {APPLIED}) AS applications,
              count(*) FILTER (WHERE {SKIPPED}) AS skipped,
              (SELECT count(*) FROM sources WHERE enabled AND NOT %s) AS sources
            FROM jobs j LEFT JOIN assessments a ON a.version=j.current_version
            WHERE COALESCE((j.posting->'raw'->>'demo')::boolean,false)=%s
        """, (demo, demo)).fetchone()
    return {"mode": "demo" if demo else ("model" if os.getenv("ROLEWATCH_MODEL") else "manual"), **row}


@app.get("/api/jobs")
def jobs(view: Literal["inbox", "matches", "review", "applications", "applied", "skipped", "tracked", "visible", "all"] = "inbox",
         limit: int = Query(100, ge=1, le=250), offset: int = Query(0, ge=0),
         workspace: Literal["real", "demo"] = "real", status: list[str] = Query(default=[]),
         screening: Literal["any", "ready", "matches", "review"] = "any",
         q: str = Query(default="", max_length=200), location: str = Query(default="", max_length=200)):
    if any(value not in STATUSES for value in status):
        raise HTTPException(422, "Unknown job status")
    conditions = {
        "inbox": MATCHES,
        "matches": MATCHES,
        "review": NEEDS_REVIEW,
        "applications": HISTORY,
        "applied": APPLIED,
        "skipped": SKIPPED,
        "tracked": TRACKED,
        "visible": VISIBLE,
        "all": "true",
    }
    filters = {"any": "true", "ready": TRACKED, "matches": MATCH_OUTCOME, "review": NEEDS_REVIEW}
    with db() as conn:
        order = ("(SELECT max(e.recorded_at) FROM application_events e WHERE e.job_id=j.id) DESC NULLS LAST,j.id"
                 if view in ("applications", "applied", "skipped") else
                 "CASE a.result->>'outcome' WHEN 'strong' THEN 0 WHEN 'plausible' THEN 1 ELSE 2 END,j.updated_at DESC,j.id")
        return conn.execute(f"""{JOB_QUERY} WHERE COALESCE((j.posting->'raw'->>'demo')::boolean,false)=%s
            AND ({conditions[view]}) AND ({filters[screening]})
            AND (cardinality(%s::text[]) = 0 OR j.status = ANY(%s::text[]))
            AND (%s = '' OR strpos(lower(concat_ws(' ',j.title,j.company)),lower(%s)) > 0)
            AND (%s = '' OR strpos(lower(j.posting->>'location'),lower(%s)) > 0)
            ORDER BY {order} LIMIT %s OFFSET %s""",
            (workspace == "demo", status, status, q.strip(), q.strip(), location.strip(), location.strip(), limit, offset)).fetchall()


@app.get("/api/jobs/browse")
def browse_jobs(limit: int = Query(100, ge=1, le=250), offset: int = Query(0, ge=0),
                workspace: Literal["real", "demo"] = "real", status: list[str] = Query(default=[]),
                title: list[str] = Query(default=[]), place: list[str] = Query(default=[]),
                days: Literal["7", "30"] | None = None,
                q: str = Query(default="", max_length=200), location: str = Query(default="", max_length=200)):
    if any(value not in (*STATUSES, "Needs review") for value in status):
        raise HTTPException(422, "Unknown job status")
    params = {"demo": workspace == "demo", "status": status, "title": title, "place": place,
              "q": q.strip(), "location": location.strip(), "limit": limit, "offset": offset, "days": days}
    filters = f"""
        WITH entries AS (
            SELECT {JOB_COLUMNS},
                CASE WHEN {NEEDS_REVIEW} THEN 'Needs review' ELSE j.status END AS display_status,
                ARRAY(SELECT DISTINCT btrim(value) FROM regexp_split_to_table(
                    COALESCE(NULLIF(btrim(j.posting->>'location'), ''), 'Not disclosed'), '[|;]'
                ) AS value WHERE btrim(value) <> '') AS places
            {JOB_JOIN}
            WHERE COALESCE((j.posting->'raw'->>'demo')::boolean,false)=%(demo)s AND {VISIBLE}
              AND strpos(lower(concat_ws(' ',j.title,j.company)),lower(%(q)s)) > 0
              AND strpos(lower(COALESCE(j.posting->>'location','')),lower(%(location)s)) > 0
        ), choices AS (
            SELECT *,
                (cardinality(%(title)s::text[]) = 0 OR title = ANY(%(title)s)) AS title_ok,
                (cardinality(%(place)s::text[]) = 0 OR places && %(place)s) AS place_ok,
                (cardinality(%(status)s::text[]) = 0 OR display_status = ANY(%(status)s)) AS status_ok
            FROM entries
            WHERE %(days)s::int IS NULL OR {JOB_DATE} >= now() - make_interval(days => %(days)s::int)
        )
    """
    with db() as conn:
        rows = conn.execute(f"""{filters}, filtered AS (
            SELECT * FROM choices WHERE title_ok AND place_ok AND status_ok
        ), page AS (
            SELECT * FROM filtered
            ORDER BY {JOB_ORDER} LIMIT %(limit)s OFFSET %(offset)s
        ), counts AS (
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
                       'places','display_status','title_ok','place_ok','status_ok'
                   ] ORDER BY {JOB_ORDER}), '[]'::jsonb) FROM page) AS jobs,
               (SELECT COALESCE(jsonb_agg(counts ORDER BY count DESC, lower(value), value), '[]'::jsonb)
                FROM counts) AS facets
        """, params).fetchone()
    facets = {name: [] for name in ("title", "place", "status")}
    for option in rows["facets"]:
        facets[option.pop("facet")].append(option)
    return {"jobs": rows["jobs"], "total": rows["total"], "facets": facets}


@app.get("/api/jobs/{job_id}")
def detail(job_id: str, workspace: Literal["real", "demo"] = "real"):
    with db() as conn:
        select = f"SELECT {JOB_COLUMNS}, j.posting, j.current_version, a.result {JOB_JOIN}"
        job = conn.execute(select + " WHERE j.id=%s AND COALESCE((j.posting->'raw'->>'demo')::boolean,false)=%s", (job_id, workspace == "demo")).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
    result = job.pop("result") or {}
    version = job.pop("current_version")
    description = job.pop("posting")["description"]
    return {**job, "version": version, "description": description,
            "evidence": result.get("evidence", []), "profile_facts": result.get("profile_facts", []),
            "uncertainties": result.get("uncertainties", []), "review_question": result.get("review_question"),
            "verification": result.get("verification")}


@app.post("/api/jobs/{job_id}/review")
def review(job_id: str, request: ReviewRequest, workspace: Literal["real", "demo"] = "real"):
    with db() as conn:
        queued = conn.execute(
            """UPDATE assessments a SET review=%s, state='queued'
               FROM jobs j WHERE j.id=%s AND a.version=j.current_version
               AND a.version=%s
               AND j.status='Not applied yet' AND a.state='review'
               AND COALESCE((j.posting->'raw'->>'demo')::boolean,false)=%s RETURNING a.version""",
            (Jsonb(request.model_dump(exclude={"version"})), job_id, request.version, workspace == "demo"),
        ).fetchone()
        if not queued:
            raise HTTPException(409, "This version no longer needs a review. Refresh the job.")
    return {"queued": True}


@app.post("/api/jobs/{job_id}/retry")
def retry(job_id: str, workspace: Literal["real", "demo"] = "real"):
    with db() as conn:
        row = conn.execute("""UPDATE assessments a SET state='queued',error=NULL
            FROM jobs j WHERE j.id=%s AND a.version=j.current_version
            AND j.status='Not applied yet' AND a.state='error'
            AND COALESCE((j.posting->'raw'->>'demo')::boolean,false)=%s RETURNING a.version""", (job_id, workspace == "demo")).fetchone()
        if not row:
            raise HTTPException(409, "There is no failed assessment to retry")
    return {"queued": True}


@app.put("/api/jobs/{job_id}/application")
def application(job_id: str, request: ApplicationRequest, workspace: Literal["real", "demo"] = "real"):
    with db() as conn:
        status = update_application(conn, job_id, request, demo=workspace == "demo")
        if status is None:
            raise HTTPException(404, "Job not found")
    return {"status": status}


@app.post("/api/runs", status_code=202)
def run(request: RunRequest):
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(111917)")
        existing = conn.execute(
            "SELECT id FROM runs WHERE kind=%s AND state IN ('running','queued','screening') LIMIT 1", (request.kind,),
        ).fetchone()
        return {"id": existing["id"] if existing else enqueue_run(conn, request.kind)}


@app.get("/api/runs")
def runs(workspace: Literal["real", "demo"] = "real"):
    with db() as conn:
        return conn.execute("""
            SELECT r.id,r.kind,r.state,
                   CASE r.state WHEN 'complete' THEN 'ready' WHEN 'running' THEN 'collecting' ELSE r.state END AS phase,
                   r.created_at,r.finished_at,r.seen,r.new_versions,r.error,r.sources,
                   COALESCE(m.model_calls,0) AS model_calls,COALESCE(m.input_tokens,0) AS input_tokens,
                   COALESCE(m.output_tokens,0) AS output_tokens,COALESCE(m.pending,0) AS pending_assessments,
                   COALESCE(m.review,0) AS waiting_for_review, COALESCE(m.errors,0) AS failed_assessments,
                   COALESCE(m.matches,0) AS matches, COALESCE(m.deferred,0) AS deferred_assessments,
                   active.job AS current_assessment,
                   COALESCE(f.failures,'[]'::jsonb) || COALESCE(b.failures,'[]'::jsonb) AS source_failures
            FROM (SELECT * FROM runs WHERE (kind='demo')=%s ORDER BY created_at DESC LIMIT 50) r
            LEFT JOIN LATERAL (
              SELECT sum((result->>'model_calls')::int) AS model_calls,
                     sum((result->>'input_tokens')::int) AS input_tokens,
                     sum((result->>'output_tokens')::int) AS output_tokens,
                     count(*) FILTER (WHERE state IN ('queued','running')) AS pending,
                     count(*) FILTER (WHERE state='review') AS review,
                     count(*) FILTER (WHERE state='error') AS errors,
                     count(*) FILTER (WHERE state='complete' AND result->>'outcome'='deferred') AS deferred,
                     count(*) FILTER (WHERE state='complete' AND result->>'outcome' IN ('strong','plausible')) AS matches
              FROM assessments WHERE run_id=r.id
            ) m ON true LEFT JOIN LATERAL (
              SELECT jsonb_build_object('title',j.title,'company',j.company) AS job
              FROM assessments a JOIN jobs j ON j.id=a.job_id
              WHERE a.run_id=r.id AND a.state='running'
              ORDER BY a.lease_until,a.version LIMIT 1
            ) active ON true LEFT JOIN LATERAL (
              SELECT jsonb_agg(jsonb_build_object('name',x->>'name','error',x->>'error')) AS failures
              FROM jsonb_array_elements(r.sources) x WHERE x->>'state'='error'
            ) f ON true
            LEFT JOIN LATERAL (
              SELECT jsonb_agg(DISTINCT jsonb_build_object('name',board->>'name','error',error)) AS failures
              FROM discovery_leads WHERE run_id=r.id AND state='board_unavailable'
            ) b ON true
            ORDER BY r.created_at DESC
        """, (workspace == "demo",)).fetchall()


@app.get("/api/sources")
def sources():
    with db() as conn:
        return conn.execute("SELECT * FROM sources ORDER BY name").fetchall()


@app.get("/api/discovery")
def discoveries():
    with db() as conn:
        return conn.execute("""
            SELECT d.url,d.title,d.highlight,d.query,d.board,d.state,d.job_id,d.error
            FROM discovery_leads d WHERE d.run_id=(
                SELECT r.id FROM runs r WHERE r.kind='discovery' OR (r.kind='search' AND r.search_plan IS NOT NULL)
                ORDER BY r.created_at DESC LIMIT 1
            ) AND d.state NOT IN ('excluded','known')
            ORDER BY CASE d.state WHEN 'verified' THEN 0 WHEN 'manual' THEN 1 ELSE 2 END,d.title,d.url
        """).fetchall()


def create_source(conn, source: SourceRequest):
    from .collector import validate_source

    try:
        url = validate_source(source.kind, source.url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    name = source.name.strip()
    if not name:
        raise HTTPException(422, "A source name is required")
    existing = conn.execute(
        """UPDATE sources SET name=%s WHERE split_part(url,'?',1)=%s
           RETURNING id,name,kind,url,enabled""", (name, url),
    ).fetchone()
    if existing:
        return existing
    return conn.execute(
        """INSERT INTO sources(id,name,kind,url) VALUES (%s,%s,%s,%s)
           ON CONFLICT (url) DO UPDATE SET name=excluded.name
           RETURNING id,name,kind,url,enabled""",
        (digest(url)[:20], name, source.kind, url),
    ).fetchone()


@app.post("/api/sources", status_code=201)
def add_source(source: SourceRequest):
    with db() as conn:
        return create_source(conn, source)


@app.patch("/api/sources/{source_id}")
def toggle_source(source_id: str, enabled: bool):
    with db() as conn:
        row = conn.execute("UPDATE sources SET enabled=%s WHERE id=%s RETURNING *", (enabled, source_id)).fetchone()
        if not row:
            raise HTTPException(404, "Source not found")
        return row


@app.get("/api/profile")
def profile():
    with db() as conn:
        return public_profile(conn.execute("SELECT data FROM profile").fetchone()["data"])


def public_profile(data):
    return {key: item for key, item in data.items() if key not in ("resume_evidence", "criteria")}


@app.put("/api/profile")
def update_profile(profile: Profile):
    value = profile.model_dump()
    if len({fact.id for fact in profile.facts}) != len(profile.facts):
        raise HTTPException(422, "Profile fact IDs must be unique")
    value["languages"] = sorted({language.strip().casefold() for language in profile.languages if language.strip()})
    with db() as conn:
        current = conn.execute("SELECT data FROM profile FOR UPDATE").fetchone()["data"]
        saved = {**current, "facts": value["facts"], "languages": value["languages"]}
        conn.execute("UPDATE profile SET data=%s", (Jsonb(saved),))
    return public_profile(saved)


@app.get("/api/criteria")
def get_criteria():
    with db() as conn:
        return criteria_from(conn.execute("SELECT data FROM profile").fetchone()["data"])


@app.put("/api/criteria")
def update_criteria(criteria: SearchCriteria):
    with db() as conn:
        current = conn.execute("SELECT data FROM profile FOR UPDATE").fetchone()["data"]
        saved = set_criteria(current, criteria)
        conn.execute("UPDATE profile SET data=%s", (Jsonb(saved),))
    return criteria_from(saved)


def preview_resume(text: str, filename: str):
    if not isinstance(text, str):
        raise ValueError("Paste plain résumé text.")
    with db() as conn:
        current = conn.execute("SELECT data FROM profile").fetchone()["data"]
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
        current = conn.execute("SELECT data FROM profile FOR UPDATE").fetchone()["data"]
        try:
            saved = resume.merge(current, request, datetime.now(timezone.utc).isoformat())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        index_facts(conn, evidence_namespace(saved["facts"], "manual"), saved["facts"], "manual")
        conn.execute("UPDATE profile SET data=%s", (Jsonb(saved),))
    return public_profile(saved)
