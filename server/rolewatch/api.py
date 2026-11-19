"""Local HTTP interface for collection, evidence and application state."""
import os
from contextlib import asynccontextmanager
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from .retrieval import local_embedding, vector
from .store import JOB_COLUMNS, JOB_JOIN, JOB_QUERY, STATUSES, db, digest, enqueue_run, initialize, record_status


@asynccontextmanager
async def lifespan(_app):
    initialize()
    yield


app = FastAPI(title="Rolewatch", lifespan=lifespan)


class RunRequest(BaseModel):
    kind: Literal["demo", "live"]


class ReviewRequest(BaseModel):
    decision: Literal["accept", "decline"]
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str = Field(default="", max_length=650)


class ApplicationRequest(BaseModel):
    status: str

    @field_validator("status")
    @classmethod
    def known(cls, value):
        if value not in STATUSES:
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


@app.get("/api/summary")
def summary():
    with db() as conn:
        row = conn.execute(f"""
            SELECT count(*) AS jobs,
              count(*) FILTER (WHERE j.status='Not applied yet' AND {ON_BOARD} AND a.state='complete'
                              AND a.result->>'outcome' IN ('strong','plausible')) AS matches,
              count(*) FILTER (WHERE j.status='Not applied yet' AND {ON_BOARD} AND a.state IN ('review','error')) AS needs_review,
              count(*) FILTER (WHERE j.status NOT IN ('Not applied yet','Decided not to apply')) AS applications,
              (SELECT count(*) FROM sources WHERE enabled) AS sources
            FROM jobs j LEFT JOIN assessments a ON a.version=j.current_version
        """).fetchone()
    return {"mode": "model" if os.getenv("ROLEWATCH_MODEL") else "demo", **row}


@app.get("/api/jobs")
def jobs(view: Literal["inbox", "applications", "all"] = "inbox",
         limit: int = Query(100, ge=1, le=250), offset: int = Query(0, ge=0)):
    conditions = {
        "inbox": f"""j.status='Not applied yet' AND {ON_BOARD} AND (a.state IN ('review','error')
                    OR (a.state='complete' AND a.result->>'outcome' IN ('strong','plausible')))""",
        "applications": "j.status NOT IN ('Not applied yet', 'Decided not to apply')",
        "all": "true",
    }
    with db() as conn:
        return conn.execute(f"""{JOB_QUERY} WHERE {conditions[view]}
            ORDER BY CASE a.result->>'outcome' WHEN 'strong' THEN 0 WHEN 'plausible' THEN 1 ELSE 2 END,
                     j.updated_at DESC,j.id LIMIT %s OFFSET %s""", (limit, offset)).fetchall()


@app.get("/api/jobs/{job_id}")
def detail(job_id: str):
    with db() as conn:
        select = f"SELECT {JOB_COLUMNS}, j.posting, j.current_version, a.result {JOB_JOIN}"
        job = conn.execute(select + " WHERE j.id=%s", (job_id,)).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
    result = job.pop("result") or {}
    version = job.pop("current_version")
    description = job.pop("posting")["description"]
    return {**job, "version": version, "description": description,
            "evidence": result.get("evidence", []), "profile_facts": result.get("profile_facts", []),
            "uncertainties": result.get("uncertainties", []), "review_question": result.get("review_question"),
            "verification": result.get("verification")}


@app.get("/api/jobs/{job_id}/similar")
def similar(job_id: str):
    with db() as conn:
        return conn.execute(JOB_QUERY + f"""
            JOIN posting_index pi ON pi.job_id=j.id
            JOIN posting_index target ON target.job_id=%s
            WHERE j.id<>target.job_id AND j.status='Not applied yet'
            AND {ON_BOARD}
            AND a.state='complete' AND a.result->>'outcome' IN ('strong','plausible')
            ORDER BY pi.embedding <=> target.embedding,j.id LIMIT 4
        """, (job_id,)).fetchall()


@app.post("/api/jobs/{job_id}/review")
def review(job_id: str, request: ReviewRequest):
    with db() as conn:
        queued = conn.execute(
            """UPDATE assessments a SET review=%s, state='queued'
               FROM jobs j WHERE j.id=%s AND a.version=j.current_version
               AND a.version=%s
               AND j.status='Not applied yet' AND a.state='review' RETURNING a.version""",
            (Jsonb(request.model_dump(exclude={"version"})), job_id, request.version),
        ).fetchone()
        if not queued:
            raise HTTPException(409, "This version no longer needs a review. Refresh the job.")
    return {"queued": True}


@app.post("/api/jobs/{job_id}/retry")
def retry(job_id: str):
    with db() as conn:
        row = conn.execute("""UPDATE assessments a SET state='queued',error=NULL
            FROM jobs j WHERE j.id=%s AND a.version=j.current_version
            AND j.status='Not applied yet' AND a.state='error' RETURNING a.version""", (job_id,)).fetchone()
        if not row:
            raise HTTPException(409, "There is no failed assessment to retry")
    return {"queued": True}


@app.put("/api/jobs/{job_id}/application")
def application(job_id: str, request: ApplicationRequest):
    with db() as conn:
        if not record_status(conn, job_id, request.status):
            raise HTTPException(404, "Job not found")
    return {"status": request.status}


@app.post("/api/runs", status_code=202)
def run(request: RunRequest):
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(111917)")
        existing = conn.execute(
            "SELECT id FROM runs WHERE kind=%s AND state IN ('running','queued') LIMIT 1", (request.kind,),
        ).fetchone()
        return {"id": existing["id"] if existing else enqueue_run(conn, request.kind)}


@app.get("/api/runs")
def runs():
    with db() as conn:
        return conn.execute("""
            SELECT r.id,r.kind,r.state,r.created_at,r.finished_at,r.seen,r.new_versions,r.error,r.sources,
                   COALESCE(m.model_calls,0) AS model_calls,COALESCE(m.input_tokens,0) AS input_tokens,
                   COALESCE(m.output_tokens,0) AS output_tokens,COALESCE(m.pending,0) AS pending_assessments,
                   COALESCE(m.review,0) AS waiting_for_review, COALESCE(m.errors,0) AS failed_assessments
            FROM (SELECT * FROM runs ORDER BY created_at DESC LIMIT 50) r
            LEFT JOIN LATERAL (
              SELECT sum((result->>'model_calls')::int) AS model_calls,
                     sum((result->>'input_tokens')::int) AS input_tokens,
                     sum((result->>'output_tokens')::int) AS output_tokens,
                     count(*) FILTER (WHERE state IN ('queued','running')) AS pending,
                     count(*) FILTER (WHERE state='review') AS review,
                     count(*) FILTER (WHERE state='error') AS errors
              FROM assessments WHERE run_id=r.id
            ) m ON true ORDER BY r.created_at DESC
        """).fetchall()


@app.get("/api/sources")
def sources():
    with db() as conn:
        return conn.execute("SELECT * FROM sources ORDER BY name").fetchall()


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
        return conn.execute("SELECT data FROM profile").fetchone()["data"]


@app.put("/api/profile")
def update_profile(profile: Profile):
    value = profile.model_dump()
    if len({fact.id for fact in profile.facts}) != len(profile.facts):
        raise HTTPException(422, "Profile fact IDs must be unique")
    if profile.salary_preferred < profile.salary_reference:
        raise HTTPException(422, "Preferred salary must be at least the reference")
    value["languages"] = sorted({language.strip().casefold() for language in profile.languages if language.strip()})
    with db() as conn:
        conn.execute("UPDATE profile SET data=%s", (Jsonb(value),))
    return value
