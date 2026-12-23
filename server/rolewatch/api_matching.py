"""Matching status and company settings routes."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, model_validator

from .telemetry import MONTHLY_BUDGET_ERROR, OPENAI_QUOTA_ERROR, event
from . import screening_runs
from .api_responses import CompanySettings, MatchingStatus, ScreenOuts
from .boards import watchable_board
from .employer_names import employer_key
from .discovery_store import EMPLOYER_SOURCES
from .index_sources import latest_crawl, register_board
from .index_work import COMPANY_OPENINGS
from .queues import COVERS, INBOX_CANDIDATE, JOBS, LOCATION_SCOPE, MATCH, NOT_BLOCKED, ON_BOARD, SCREENED_OUT
from .store import db
from .workspace_store import inbox_onboarding, employer_blocked, employer_keys, USEFUL_FINISHED_SEARCH
from .api_jobs import INBOX_FILTER, REVIEW_AD_JOIN, REVIEW_GROUP_KEY

router = APIRouter()


INBOX_VISIT_GAP = "interval '30 minutes'"


class BlockCompanyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    blocked: bool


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
        WHERE j.surfaced_at>visit.previous AND {INBOX_FILTER}
    ) inbox
"""


@router.get("/api/matching", response_model=MatchingStatus)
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
        "index": refresh and {"refreshed_at": refresh["finished_at"], "open_jobs": refresh["open_openings"],
                              "sources": refresh["sources"]},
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
        WHERE {ON_BOARD} AND {NOT_BLOCKED} AND j.status='Not applied yet'
          AND (a.state='complete' OR {LOCATION_SCOPE}='excluded')
    )
    SELECT EXISTS (SELECT FROM jobs WHERE surfaced_at IS NOT NULL) AS ever_matched,
           (SELECT count(*) FROM checked) AS checked, top.criterion, COALESCE(top.jobs, 0) AS screened_out
    FROM (SELECT 1) one LEFT JOIN (
        SELECT criterion, count(*) AS jobs FROM checked WHERE criterion IS NOT NULL
        GROUP BY criterion ORDER BY jobs DESC, criterion LIMIT 1
    ) top ON true
"""


@router.get("/api/matching/screen-outs", response_model=ScreenOuts)
def screen_outs():
    """What an inbox that never had a match suggests changing: the setting behind most screen-outs, with its share."""
    with db() as conn:
        return conn.execute(SCREEN_OUTS).fetchone()


@router.post("/api/matching/visit")
def record_inbox_visit():
    """Start a visit after half an hour away, so the inbox counts what is new since the previous one."""
    with db() as conn:
        conn.execute(f"""UPDATE rolewatch_control.workspaces SET
            previous_inbox_visit_at=CASE WHEN inbox_visited_at<now()-{INBOX_VISIT_GAP}
                                         THEN inbox_visited_at ELSE previous_inbox_visit_at END,
            inbox_visited_at=now()
            WHERE id=current_setting('rolewatch.workspace_id')::uuid""")
    return {"visited": True}


# Each company to cover, with how far the index covers it: by the source of the board the workspace gave for it, or by
# those index_store.EMPLOYER_SOURCES finds, which source discovery looks for while there are none. A board the index
# stopped reading, or a name discovery looked up without finding a source, asks the user for the careers page.
COVERED_COMPANIES = f"""
    WITH inbox AS (
        SELECT c.key, count(DISTINCT {REVIEW_GROUP_KEY}) AS jobs
        {JOBS} {REVIEW_AD_JOIN} JOIN rolewatch_index.openings o ON o.id=j.opening_id
        JOIN covered_companies c ON {COVERS.format(employer_key="o.employer_key", opening_id="o.id")}
        WHERE {INBOX_CANDIDATE} AND {INBOX_FILTER}
        GROUP BY 1
    )
    SELECT c.key, c.name,
           CASE WHEN EXISTS (SELECT FROM rolewatch_index.sources i WHERE i.id=c.source_id AND i.state='active')
                  OR EXISTS ({EMPLOYER_SOURCES.format("c.key")}) THEN 'covered'
                WHEN c.source_id IS NOT NULL
                  OR EXISTS (SELECT FROM rolewatch_index.discovery_employers d WHERE d.employer_key=c.key)
                THEN 'not_found' ELSE 'looking' END AS state,
           (SELECT count(*) FROM ({COMPANY_OPENINGS}) o) AS open_jobs,
           COALESCE(inbox.jobs, 0) AS inbox_jobs
    FROM covered_companies c LEFT JOIN inbox USING (key)
    ORDER BY lower(c.name), c.key
"""
# Discovery looks up each named company, so the list stays short.
MAX_NAMED_COMPANIES = 25


@router.get("/api/companies", response_model=CompanySettings)
def companies():
    with db() as conn:
        cover = conn.execute(COVERED_COMPANIES).fetchall()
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
    """Add a company to cover and match again, so the jobs the index holds for it arrive now. A job board given for it
    joins the index, which reads it in its next crawl; source discovery looks for one given by name alone. The key is
    the entry's stored one, or a job's signed employer key, which names its company better than the display name does.
    Raises ValueError for a page Rolewatch cannot read."""
    if not (key := key or employer_key(name)):
        raise HTTPException(422, "Enter the company name.")
    if employer_blocked(conn, [*employer_keys(conn, name), key]):
        raise HTTPException(409, "Remove this company from Companies to avoid before covering it.")
    source_id = register_board(conn, *watchable_board(url), url) if url else None
    conn.execute("LOCK TABLE covered_companies IN SHARE ROW EXCLUSIVE MODE")
    if source_id is None:
        if conn.execute("SELECT 1 FROM covered_companies WHERE key=%s", (key,)).fetchone():
            return
        if conn.execute("SELECT count(*) AS named FROM covered_companies WHERE source_id IS NULL"
                        ).fetchone()["named"] >= MAX_NAMED_COMPANIES:
            raise HTTPException(422, "You can name up to 25 companies without a careers page.")
    conn.execute("""INSERT INTO covered_companies (key,name,source_id) VALUES (%s,%s,%s)
                    ON CONFLICT (workspace_id,key) DO UPDATE SET name=excluded.name,source_id=excluded.source_id""",
                 (key, name, source_id))
    if run_id := screening_runs.queue_match(conn):
        event("run_queued", run_id=str(run_id), kind="search", outcome="company_covered")


@router.put("/api/companies/cover")
def update_covered_company(company: CoverCompanyRequest):
    if not (name := " ".join(company.name.split())):
        raise HTTPException(422, "Enter the company name.")
    with db() as conn:
        # A key names an entry the list shows, never a new one.
        if company.key and not conn.execute("SELECT 1 FROM covered_companies WHERE key=%s", (company.key,)).fetchone():
            raise HTTPException(404, "This company is no longer in your list.")
        if company.covered:
            try:
                cover_company(conn, name, company.url and company.url.strip(), company.key)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        else:
            conn.execute("DELETE FROM covered_companies WHERE key=%s", (company.key or employer_key(name),))
    return {"name": name, "covered": company.covered}


@router.post("/api/jobs/{job_id}/cover-company")
def cover_job_company(job_id: str):
    """Cover the company of a job: its board when the job's link names a supported one, else its name."""
    with db() as conn:
        job = conn.execute("SELECT j.company, j.employer_key, j.url FROM jobs j WHERE j.id=%s",
                           (job_id,)).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        if not (name := " ".join(job["company"].split())):
            raise HTTPException(422, "This posting has no company name.")
        try:
            cover_company(conn, name, job["url"], job["employer_key"])
            # The board also stands for a company the workspace had typed by this name.
            conn.execute("DELETE FROM covered_companies WHERE key=%s AND key<>%s", (employer_key(name), job["employer_key"]))
        except ValueError:
            cover_company(conn, name, None, job["employer_key"])
    return {"covered": True}


@router.put("/api/companies/block")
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
