"""Local HTTP interface for Rolewatch."""
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import unquote

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from openai import OpenAIError
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from . import resume
from .auth import authenticated_workspace, pilot_enabled, workos_config
from .baseline import router as baseline_router
from .calibration import review_scores
from .collector import SOURCE_KINDS, watchable_board
from .criteria import (
    EMPLOYER_REGIONS, EMPLOYER_SUBREGIONS, LEGACY_EMPLOYER_REGIONS, SearchCriteria, Term,
    criteria_from, employer_location_rule,
)
from .discovery import suggest_search_targets
from .queues import DEMO_JOB, LOCATION_SCOPE, MATCH, NEEDS_REVIEW, OPEN, REAL_JOB, SCREENED_OUT, TO_REVIEW, VISIBLE
from .schedule import SEARCH_ZONE, SearchSchedule, public_schedule
from .store import (COMPANY_NAME_KEY_SQL, STATUSES, add_source, bind_connection_pool, connection_pool, db, enqueue_run, inbox_onboarding,
                    initialize, initialize_pilot, profile_data, record_status, save_profile, search_rule, search_times)


@asynccontextmanager
async def lifespan(app):
    if pilot_enabled():
        workos_config()
        initialize_pilot()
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
app.include_router(baseline_router)
Workspace = Literal["real", "demo"]


class RunRequest(BaseModel):
    kind: Literal["demo", "search"]


class ReviewRequest(BaseModel):
    decision: Literal["accept", "decline"]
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
            return public_schedule(rule, now=datetime.now(SEARCH_ZONE))
        return {"times": search_times(conn)}


@app.put("/api/schedule")
def set_schedule(schedule: SearchSchedule):
    with db() as conn:
        if schedule.mode == "daily":
            conn.execute("UPDATE profile SET search_times=%s, data=data - 'search_schedule'", (schedule.times,))
            return {"times": schedule.times}
        previous = search_rule(conn, lock=True)
        now = datetime.now(SEARCH_ZONE)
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
    newest_at DESC NULLS LAST, hq_preference DESC, preference DESC,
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

# Existing assessments have a quote instead of a structured location finding.
LEGACY_REGION = r"anywhere in the world|worldwide|global(?:ly)?|anywhere|latin[ -]america|latam|américa latina|brazil|brasil|mexico|united states|europe"
LEGACY_BODY_LOCATION = (
    r"(?:^|[.!?\n]\s*|\myou (?:can|may) )(?:location:[[:blank:]]*)?"
    r"((work remotely (?:from|across|in)|remote (?:work from|within|across)|work from(?= anywhere)|"
    r"this (?:remote )?(?:role|position) is open to candidates (?:based )?in|"
    rf"remote(?= (?:{LEGACY_REGION})(?:[.!?\n]|$))) (?:anywhere in (?!the world\M))?({LEGACY_REGION}))"
    r"(?![[:alnum:]_-]|\s+(?:in|within|except|excluding|and|or)\M|\s*[/,&])"
)
LEGACY_QUOTED_AREA = (
    r"(?:^|[|;]\s*)(?:(?:remote(?:\s*[-:,(·–—]\s*|\s+(?:(?:from|within|across|in)\s+)?)|"
    r"work remotely (?:from|in|across) |(?:.+, )?you can (?:work|do the job) from your home in )"
    r"(?:anywhere in (?!the world\M))?([^|;!?]+?)[.)\s]*|([^|;!?]+?)[\s,(·:–—-]+remote\)?)\s*(?=[|;]|$)"
)
WORK_LOCATION_JOIN = rf"""
    CROSS JOIN LATERAL (SELECT a.result->'work_location' AS finding,
        a.result#>>ARRAY['remote_evidence','quote'] AS quote, j.posting->>'workplace' AS workplace,
        j.posting->>'location_evidence' AS structured, j.posting->>'location' AS advertised) src
    LEFT JOIN LATERAL (SELECT regexp_match(j.posting->>'description', '{LEGACY_BODY_LOCATION}', 'i') AS scope
        WHERE src.finding IS NULL) body ON true
    CROSS JOIN LATERAL (SELECT COALESCE(src.finding->>'arrangement', CASE
        WHEN body.scope[2] ~* '\mremote(?:ly)?\M' OR body.scope[2] ILIKE 'work from'
             OR concat_ws('|',src.structured,src.advertised) ~* '[|;]\s*remote\s*[,:-]' THEN 'remote'
        WHEN src.workplace IN ('hybrid','onsite') THEN src.workplace
        WHEN src.workplace='remote' OR concat_ws('|',src.quote,src.structured,src.advertised) ~* '\mremote(?:ly)?\M'
             OR (a.result->>'location_scope'='brazil' AND src.quote IS NOT NULL) THEN 'remote'
    END) AS kind) arrangement
    LEFT JOIN LATERAL (
        SELECT area, COALESCE(value, area) AS evidence, source_url FROM (VALUES
            (0, body.scope[1], j.url, body.scope[3]),
            (1, src.quote, COALESCE(a.result#>>ARRAY['remote_evidence','source_url'], j.url), NULL),
            (2, src.structured, j.url, NULL), (3, src.advertised, j.url, NULL),
            (4, NULL, j.url, CASE WHEN arrangement.kind IS DISTINCT FROM 'remote'
                                 THEN COALESCE(src.structured,src.advertised)
                                 WHEN src.workplace='remote' THEN src.structured END)
        ) AS sources(priority, value, source_url, explicit_area)
        CROSS JOIN LATERAL (SELECT COALESCE(explicit_area, CASE WHEN arrangement.kind='remote'
          AND (priority=1 OR value ~* '\mremote\M' OR value=src.structured AND src.workplace='remote') THEN COALESCE(
            (regexp_match(value, '^(?:{LEGACY_REGION}|BR|US|USA|U\.S\.?)$', 'i'))[1],
            (SELECT string_agg(COALESCE(parts[1],parts[2]), '|' ORDER BY position)
             FROM regexp_matches(value, '{LEGACY_QUOTED_AREA}', 'gi') WITH ORDINALITY AS matches(parts, position))
        ) END) AS area) hint
        WHERE src.finding IS NULL AND lower(btrim(area)) NOT IN ('','not disclosed','work','role','job','only','fully','hybrid','optional')
        ORDER BY priority LIMIT 1
    ) legacy ON true
    CROSS JOIN LATERAL (SELECT ARRAY(SELECT CASE lower(btrim(place))
        WHEN 'global' THEN 'Anywhere' WHEN 'globally' THEN 'Anywhere' WHEN 'worldwide' THEN 'Anywhere'
        WHEN 'anywhere' THEN 'Anywhere' WHEN 'anywhere in the world' THEN 'Anywhere'
        WHEN 'latam' THEN 'Latin America' WHEN 'latin america' THEN 'Latin America' WHEN 'latin-america' THEN 'Latin America'
        WHEN 'américa latina' THEN 'Latin America'
        WHEN 'br' THEN 'Brazil' WHEN 'brasil' THEN 'Brazil' WHEN 'brazil' THEN 'Brazil'
        WHEN 'us' THEN 'United States' WHEN 'usa' THEN 'United States' WHEN 'u.s' THEN 'United States'
        ELSE btrim(place) END FROM unnest(CASE WHEN src.finding IS NOT NULL
            THEN ARRAY(SELECT jsonb_array_elements_text(src.finding->'places'))
            ELSE regexp_split_to_array(legacy.area, '[|;]|[[:blank:]]+(?:or|/)[[:blank:]]+', 'i') END) AS place
        WHERE lower(btrim(place)) NOT IN ('','not disclosed','remote','onsite','hybrid')) AS names,
        CASE arrangement.kind WHEN 'remote' THEN 'Remote' WHEN 'onsite' THEN 'On-site' WHEN 'hybrid' THEN 'Hybrid' END AS mode) geo
    CROSS JOIN LATERAL (SELECT
        CASE WHEN geo.mode='Remote' AND geo.names=ARRAY['Anywhere'] THEN 'Remote anywhere'
             ELSE concat(geo.mode || ' · ', COALESCE(NULLIF(array_to_string(geo.names, ' / '),''),'Location unclear')) END AS location,
        CASE WHEN geo.mode='Remote' AND geo.names=ARRAY['Anywhere'] THEN ARRAY['Remote anywhere']
             ELSE ARRAY(SELECT DISTINCT concat(geo.mode || ' · ', place)
                   FROM unnest(CASE WHEN cardinality(geo.names)=0 THEN ARRAY['Location unclear'] ELSE geo.names END) AS place) END AS places,
        COALESCE(src.finding#>>ARRAY['evidence','source_url'],legacy.source_url) AS source_url,
        COALESCE(src.finding#>>ARRAY['evidence','quote'],legacy.evidence) AS evidence) work_location
"""
JOB_CARD_COLUMNS = f"""
       j.id,j.title,j.company,j.url,work_location.location,
       {SALARY} AS salary,j.status,j.next_action,
       j.posting->>'application_url' AS application_url,
       CASE WHEN a.state IN ('queued','running','error') THEN a.state
            ELSE COALESCE(a.result->>'outcome', a.state, 'unassessed') END AS outcome,
       COALESCE(a.result->>'reason', a.error, CASE WHEN {LOCATION_SCOPE}='excluded' THEN 'Location did not match the search criteria.' END, '') AS reason,
       COALESCE(a.state='review', false) AS review_pending,
       COALESCE(({SCREENED_OUT}), false) AS screened_out,
       (j.restore_override IS NOT NULL) AS restored, j.current_version AS version,
       CASE WHEN {LOCATION_SCOPE}='excluded' THEN 'geography'
            ELSE a.result->>'screening_stage' END AS screening_stage
"""


@app.get("/api/jobs/browse")
def browse_jobs(limit: int = Query(100, ge=1, le=250), offset: int = Query(0, ge=0),
                workspace: Workspace = "real", status: list[str] = Query(default=[]),
                title: list[str] = Query(default=[]), place: list[str] = Query(default=[]),
                queue: Literal["review", "applications", "all", "screened_out", "skipped"] = "all",
                q: str = "", pay: Literal["published", "undisclosed"] | None = None,
                sort: Literal["recommended", "newest"] = "recommended",
                eligibility: Literal["eligible", "unknown", "excluded"] | None = None,
                days: Literal["7", "30"] | None = None, include_first_detail: bool = False):
    if any(value not in (*STATUSES, "Ready to review", "Needs review", "Restored", "Screened out", "Deferred") for value in status):
        raise HTTPException(422, "Unknown job status")
    params = {"demo": workspace == "demo", "status": status, "title": title, "place": place,
              "limit": limit, "offset": offset, "days": days, "queue": queue, "q": q.strip(), "pay": pay, "sort": sort, "eligibility": eligibility}
    # Date filtering changes the facet population. Otherwise dates are only needed to rank the filtered jobs.
    entry_date = f", {JOB_DATE} AS job_date" if days else ""
    date_filter = "WHERE job_date >= now() - make_interval(days => %(days)s::int)" if days else ""
    filtered_date = ", job_date" if days else ""
    sort_date = "f.job_date" if days else JOB_DATE
    with db() as conn:
        scores = {}
        recommended = workspace == "real" and queue == "review" and sort == "recommended"
        criteria = criteria_from(profile_data(conn)) if recommended else {}
        if recommended:
            titles = conn.execute(f"""SELECT DISTINCT j.title {JOBS}
                WHERE {IN_WORKSPACE} AND ({TO_REVIEW})""", params).fetchall()
            if titles:
                scores = review_scores(conn, [row["title"] for row in titles])
        params["preferences"] = Jsonb(scores)
        employer_mode, employer_countries = employer_location_rule(criteria)
        params["prefer_outside"] = employer_mode == "prefer-outside"
        params["employer_countries"] = sorted(employer_countries)
        rows = conn.execute(f"""
        WITH entries AS (
            SELECT j.id, j.title,
                CASE WHEN %(queue)s='review' AND j.restore_override IS NOT NULL THEN 'Restored'
                     WHEN %(queue)s='screened_out' THEN CASE WHEN a.result->>'outcome'='deferred' THEN 'Deferred' ELSE 'Screened out' END
                     WHEN {NEEDS_REVIEW} THEN 'Needs review'
                     WHEN %(queue)s='review' THEN 'Ready to review' ELSE j.status END AS display_status,
                work_location.location, work_location.places
                {entry_date}
            {JOBS} {WORK_LOCATION_JOIN} WHERE {IN_WORKSPACE} AND ({QUEUE_FILTERS[queue]})
              AND (%(eligibility)s::text IS NULL OR %(eligibility)s =
                   CASE {LOCATION_SCOPE} WHEN 'brazil' THEN 'eligible' WHEN 'excluded' THEN 'excluded' ELSE 'unknown' END)
              AND strpos(lower(j.title || ' ' || j.company), lower(%(q)s)) > 0
              AND (%(pay)s::text IS NULL OR (lower(trim(coalesce({SALARY},''))) NOT IN ('','not disclosed','undisclosed')) = (%(pay)s='published'))
        ), choices AS (
            SELECT *,
                (cardinality(%(title)s::text[]) = 0 OR title = ANY(%(title)s)) AS title_ok,
                (cardinality(%(place)s::text[]) = 0 OR places && %(place)s) AS place_ok,
                (cardinality(%(status)s::text[]) = 0 OR display_status = ANY(%(status)s)) AS status_ok
            FROM entries {date_filter}
        ), filtered AS (
            SELECT id, location{filtered_date} FROM choices WHERE title_ok AND place_ok AND status_ok
        ), ranked AS (
            SELECT j.id, f.location, {sort_date} AS job_date,
                CASE WHEN %(sort)s='newest' THEN COALESCE({POSTED}, {FOUND}) END AS newest_at,
                CASE %(queue)s WHEN 'applications' THEN {STATUS_CHANGED} WHEN 'review' THEN {FOUND} END AS queue_date,
                COALESCE(%(prefer_outside)s AND COALESCE(a.result->>'employer_hq_country', j.posting->>'employer_hq_country')
                    <> ALL(%(employer_countries)s::text[]), false) AS hq_preference,
                COALESCE((%(preferences)s::jsonb ->> j.title)::float, 0) AS preference
            {JOBS} JOIN filtered f ON f.id=j.id
        ), page AS (
            SELECT * FROM ranked
            ORDER BY {JOB_ORDER} LIMIT %(limit)s OFFSET %(offset)s
        ), cards AS (
            SELECT {JOB_CARD_COLUMNS}, {JOB_DATES}, newest_at, hq_preference, preference, queue_date, job_date
            {JOBS} JOIN page work_location ON work_location.id=j.id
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
        SELECT (SELECT jsonb_build_object(
                   'review', count(*) FILTER (WHERE {TO_REVIEW}),
                   'applications', count(*) FILTER (WHERE {APPLICATIONS}),
                   'screened_out', count(*) FILTER (WHERE {SCREENED_OUT}),
                   'skipped', count(*) FILTER (WHERE {SKIPPED}))
                {JOBS} WHERE {IN_WORKSPACE}) AS totals,
               (SELECT count(*) FROM filtered) AS total,
               (SELECT COALESCE(jsonb_agg(to_jsonb(cards) - ARRAY['newest_at','hq_preference','preference','queue_date','job_date']
                   ORDER BY {JOB_ORDER}), '[]'::jsonb) FROM cards) AS jobs,
               (SELECT COALESCE(jsonb_agg(counts ORDER BY count DESC, lower(value), value), '[]'::jsonb)
                FROM counts) AS facets
        """, params).fetchone()
        if include_first_detail:
            first = rows["jobs"][0]["id"] if rows["jobs"] else None
            rows["first_detail"] = job_detail(conn, first, workspace) if first else None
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
                   COALESCE(a.result#>>'{{employer_evidence,quote}}', j.posting->>'employer_hq_evidence') AS hq_evidence,
                   a.result#>>'{{employer_evidence,source_url}}' AS hq_source, j.restore_override AS restored_screening,
                   EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board) AS has_live_source,
                   (a.version IS NOT NULL) AS has_current_assessment,
                   {LOCATION_SCOPE} AS location_scope, work_location.source_url AS location_source,
                   work_location.evidence AS location_evidence,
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


RECENT_RUNS = "FROM runs WHERE (kind='demo')=%s ORDER BY created_at DESC, id DESC"
RUN_PHASE = "CASE r.state WHEN 'complete' THEN 'ready' WHEN 'running' THEN 'collecting' ELSE r.state END"
RUN_SOURCE_FAILURES = """(SELECT COALESCE(jsonb_agg(failure), '[]') FROM (
    SELECT jsonb_build_object('name',x->>'name','error',x->>'error') AS failure
    FROM jsonb_array_elements(r.sources) x WHERE x->>'state'='error'
    UNION SELECT jsonb_build_object('name',COALESCE(board->>'name','Exa page verification'),'error',error)
    FROM discovery_leads WHERE run_id=r.id AND state='board_unavailable'
) failures)"""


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
                       SELECT COALESCE(jsonb_agg(jsonb_build_object('url',d.url,'state',d.state,'error',d.error)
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
        watched = conn.execute("SELECT id,name,kind,url FROM sources ORDER BY lower(name), url").fetchall()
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
        conn.execute("DELETE FROM sources WHERE id=%s", (source_id,))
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
def countries(include_regions: bool = False):
    from .collector import _COUNTRIES
    if include_regions:
        return {"countries": _COUNTRIES["names"], "regions": EMPLOYER_REGIONS,
                "subregions": EMPLOYER_SUBREGIONS, "legacy_regions": LEGACY_EMPLOYER_REGIONS}
    return _COUNTRIES["names"]


@app.get("/api/criteria")
def get_criteria():
    with db() as conn:
        return criteria_from(profile_data(conn))


@app.post("/api/profile/work-suggestions")
def work_suggestions(request: SearchTargetPrompt):
    model = os.getenv("ROLEWATCH_MODEL", "").strip()
    if not model:
        raise HTTPException(503, "AI suggestions are unavailable until a search model is configured.")
    with db() as conn:
        data = profile_data(conn)
    if not any(data.get(key) for key in ("facts", "work_history", "education", "certifications")):
        raise HTTPException(422, "Import a résumé or add and save profile experience first.")
    try:
        return suggest_search_targets(model, data, request.prompt)
    except (OpenAIError, ValueError) as exc:
        raise HTTPException(502, "AI could not suggest search targets. Try again.") from exc


@app.put("/api/criteria")
def update_criteria(criteria: SearchCriteria):
    # Titles only guide discovery. Screening matches a posting against the wanted work.
    # Checked on save only, so criteria saved before this rule still load.
    if not criteria.skills:
        raise HTTPException(422, "Add the work you want.")
    with db() as conn:
        from .store import assessment_mode, queue_rescreen
        old = profile_data(conn, lock=True)
        updated = {**old, "criteria": criteria.model_dump()}
        save_profile(conn, updated)
        if criteria_from(old) != criteria.model_dump():
            jobs = conn.execute(f"SELECT j.posting FROM jobs j WHERE {REAL_JOB} AND ({OPEN})").fetchall()
            queue_rescreen(conn, jobs, updated, assessment_mode("live"), {"id": "criteria"})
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
    docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if content_type not in ("application/pdf", docx, "text/plain", "application/json"):
        raise HTTPException(415, "Choose a PDF, DOCX, or TXT file.")
    limit = resume.MAX_RESUME_TEXT * 6 + 1000 if content_type == "application/json" else resume.MAX_PDF_BYTES
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "The résumé exceeds the import size limit.")
        body.extend(chunk)
    try:
        if content_type == "application/pdf":
            text = await run_in_threadpool(resume.pdf_text, bytes(body))
            filename = unquote(request.headers.get("x-resume-name", "Résumé.pdf"))
        elif content_type == docx:
            text = await run_in_threadpool(resume.docx_text, bytes(body))
            filename = unquote(request.headers.get("x-resume-name", "Résumé.docx"))
        elif content_type == "text/plain":
            text = bytes(body).decode("utf-8-sig")
            filename = unquote(request.headers.get("x-resume-name", "Résumé.txt"))
        else:
            data = json.loads(body)
            text = data.get("text") if isinstance(data, dict) else None
            filename = "Pasted résumé"
        return await run_in_threadpool(preview_resume, text, filename)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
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
