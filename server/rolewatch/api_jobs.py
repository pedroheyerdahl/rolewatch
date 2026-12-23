"""Job routes: the inbox, one job's detail, decisions, and application statistics."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from langchain_core.exceptions import ModelRefusalError
from openai import OpenAIError
from psycopg import sql
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from .telemetry import stage
from . import application_stats, index_text, screening_runs
from .api_responses import (ApplicationReport, ApplicationSaved, JobBrowse, JobDetail, JobMetadata, JobQueueCounts,
                            Restored, ScreeningFeedback, SkillAnalysis, SkillReport, Skipped)
from .config import model_configured
from .queues import (APPLICATIONS, DECIDED, CURRENT_PROFILE_QUESTION, INBOX_CANDIDATE, JOBS, LOCATION_SCOPE,
                     NOT_BLOCKED, ON_BOARD, POSTING_CLOSED, QUESTION_FACT_ID, RECOMMENDED_K, SCREENED_OUT, SKIPPED,
                     TO_REVIEW, VISIBLE)
from .job_store import (APPLICATION_STAGES, CLOSED_APPLICATION_STATUSES, JOB_TEXT, STATUSES, UNDONE_DECISION_EVENTS,
                        record_status)
from .store import db

router = APIRouter()


class ReviewRequest(BaseModel):
    decision: Literal["yes", "no"]
    version: str = Field(pattern=r"^[0-9a-f]{64}$")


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
ASSESSED_RESULT = "(CASE WHEN a.state='complete' THEN a.result END)"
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
            WHERE review_fingerprint IS NOT NULL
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
        WHERE j.review_fingerprint IS NOT NULL {candidates}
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
            'pay', CASE WHEN a.state='complete' THEN {PAY_FIT} ELSE 'unknown' END) END AS fit,
       {SCREENING_CRITERION} AS screening_criterion,
       {ASSESSED_RESULT}#>>'{{preference_conflict,preference}}' AS avoided_duty,
       COALESCE({ASSESSED_RESULT}->>'reason', '') AS reason,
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
    if any(value not in (*STATUSES, "Ready to review", "Restored", "Screened out",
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
                     WHEN j.status='Submitted' THEN COALESCE(({POSTING_STATUS}), j.status)
                     WHEN %(queue)s='review' THEN 'Ready to review' ELSE j.status END AS display_status,
                work_location.places
                {entry_date}{order_columns}
            {JOBS} {review_join} {WORK_LOCATION_JOIN} WHERE ({queue_filter})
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


@router.get("/api/jobs/browse", response_model=JobBrowse)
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
        WHERE {INBOX_CANDIDATE}
    ) inbox
    CROSS JOIN (
        SELECT count(*) FILTER (WHERE {APPLICATIONS}) AS applications,
               count(*) FILTER (WHERE {SKIPPED}) AS skipped
        FROM jobs j
        WHERE {DECIDED}
    ) decisions
"""


@router.get("/api/jobs/metadata", response_model=JobQueueCounts | JobMetadata)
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


@router.get("/api/jobs/{job_id}", response_model=JobDetail)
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
                       SELECT 1 FROM jobs other WHERE other.id<>j.id AND other.review_fingerprint IS NOT NULL
                         AND split_part(other.review_fingerprint,':',1)=split_part(j.review_fingerprint,':',1)
                   ) THEN j.review_fingerprint END AS review_fingerprint,
                   CASE WHEN j.posting->>'tracker_import' IS DISTINCT FROM 'true'
                          OR j.url IS DISTINCT FROM j.posting->>'application_url' THEN NULLIF(j.url,'') END AS posting_url,
                   a.result#>>'{{employer_evidence,quote}}' AS hq_evidence,
                   a.result#>>'{{employer_evidence,source_url}}' AS hq_source, j.restore_override AS restored_screening,
                   {ON_BOARD} AS has_live_source,
                   -- The daily Workday dataset left out every live copy. It stays visible until a read of our own checks
                   -- it or the third file in a row leaves it out.
                   (SELECT bool_and(p.feed_missing_since IS NOT NULL) FROM rolewatch_index.posting_presence p
                    WHERE p.opening_id=j.opening_id AND p.present) IS TRUE AS may_be_closed,
                   (SELECT o.closed_at FROM rolewatch_index.openings o
                    WHERE o.id=j.opening_id AND o.state='closed') AS posting_closed_at,
                   (current_assessment.version IS NOT NULL) AS has_current_assessment,
                   {LOCATION_SCOPE} AS location_scope, work_location.source_url AS location_source,
                   work_location.evidence AS location_evidence, {SCREENING_LOCATION} AS screening_location,
                   {TARGET_LEVEL_MATCH} AS matches_target_level,
                   CASE WHEN {CURRENT_PROFILE_QUESTION} AND NOT EXISTS (
                       SELECT FROM profile WHERE data->'facts' @> jsonb_build_array(jsonb_build_object('id', {QUESTION_FACT_ID}))
                   ) THEN a.result->'profile_question' END AS profile_question,
                   COALESCE(a.result, '{{}}') AS result {JOBS} {WORK_LOCATION_JOIN} WHERE j.id=%(id)s""",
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


@router.post("/api/jobs/{job_id}/skip", response_model=Skipped)
def skip(job_id: str, request: DecisionRequest):
    with db() as conn:
        job = conn.execute(
            f"""SELECT j.current_version, j.status, a.result, {LOCATION_SCOPE} AS location_scope,
                       {SCREENING_CRITERION} AS screening_criterion, {SCREENING_LOCATION} AS location
                {JOBS} {WORK_LOCATION_JOIN} WHERE j.id=%(id)s FOR UPDATE OF j""",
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


@router.get("/api/screening-feedback", response_model=ScreeningFeedback)
def feedback():
    with db() as conn:
        entries = conn.execute(
            """SELECT f.id, f.action, f.source, f.reason, f.evidence, f.created_at, j.id AS job_id, j.title, j.company
                FROM (SELECT *, lead(action) OVER (PARTITION BY job_id ORDER BY id) AS next_action
                      FROM decision_feedback) f JOIN jobs j ON j.id=f.job_id
                WHERE f.next_action IS DISTINCT FROM 'undo' AND f.reason <> '' ORDER BY f.created_at DESC, f.id DESC""").fetchall()
    return {"entries": entries}


@router.post("/api/jobs/{job_id}/restore", response_model=Restored)
def restore(job_id: str, request: DecisionRequest):
    params = {"id": job_id}
    with db() as conn:
        job = conn.execute(
            f"""SELECT j.current_version, j.status, j.restore_override, ({SCREENED_OUT}) AS eligible,
                       ({NOT_BLOCKED}) AS employer_allowed,
                       {LOCATION_SCOPE} AS location_scope, {SCREENING_CRITERION} AS screening_criterion,
                       {SCREENING_LOCATION} AS location, a.result
                {JOBS} {WORK_LOCATION_JOIN} WHERE j.id=%(id)s FOR UPDATE OF j""", params).fetchone()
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


@router.post("/api/jobs/{job_id}/undo")
def undo(job_id: str, request: UndoRequest):
    with db() as conn:
        job = conn.execute("SELECT j.current_version, j.status, j.restore_override FROM jobs j WHERE j.id=%(id)s FOR UPDATE", {"id": job_id}).fetchone()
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


@router.post("/api/jobs/{job_id}/review")
def review(job_id: str, request: ReviewRequest):
    with db() as conn:
        if screening_runs.answer_profile_question(conn, job_id, request.version, request.decision):
            return {"queued": True}
    raise HTTPException(409, "This question no longer applies. Refresh the job.")


@router.patch("/api/jobs/{job_id}/posting-click")
def update_posting_click(job_id: str, request: PostingClickRequest):
    with db() as conn:
        if request.action == "open":
            updated = conn.execute("""
                UPDATE jobs j SET posting_clicked_at=COALESCE(j.posting_clicked_at, now()),
                                  posting_first_opened_at=COALESCE(j.posting_first_opened_at, now())
                WHERE j.id=%s AND j.status='Not applied yet'
            """, (job_id,))
        else:
            updated = conn.execute("""
                UPDATE jobs j SET application_prompt_dismissed=true
                WHERE j.id=%s AND j.status='Not applied yet'
                  AND j.posting_clicked_at IS NOT NULL
            """, (job_id,))
        if not updated.rowcount:
            raise HTTPException(404, "Job not found")
    return {"saved": True}


@router.patch("/api/jobs/{job_id}/application", response_model=ApplicationSaved)
def application(job_id: str, request: ApplicationRequest):
    stage = request.model_dump(include={"closed_at_stage"}, exclude_unset=True)
    if stage and request.status not in CLOSED_APPLICATION_STATUSES:
        raise HTTPException(422, "A closing stage requires a rejected or declined application.")
    with db() as conn:
        found = conn.execute("SELECT j.status FROM jobs j WHERE j.id=%(id)s FOR UPDATE",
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


@router.get("/api/stats/applications", response_model=ApplicationReport)
def application_report(days: application_stats.Days = "90"):
    with db() as conn:
        return application_stats.application_report(conn, days)


@router.get("/api/stats/skills", response_model=SkillReport)
def skill_report(days: application_stats.Days = "90"):
    with db() as conn:
        return application_stats.skill_report(conn, days)


@router.post("/api/stats/skills", response_model=SkillAnalysis)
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
