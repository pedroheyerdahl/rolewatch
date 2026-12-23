"""Admin routes, and the product feedback they read."""
from uuid import UUID
from datetime import datetime, UTC
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, StringConstraints

from .telemetry import EXA_QUOTA_ERROR, OPENAI_QUOTA_ERROR, event
from . import screening_runs
from .api_responses import AdminOverview, CrawlHistory, MatchHistory, ProductFeedbackCount, ProductFeedbackPage
from .auth import is_admin
from .config import INDEX_WORKSPACE_ID, daily_ceilings, open_signup_cap
from .index_sources import index_summary
from .paid_usage import spend_today
from .queues import APPLICATIONS, DECIDED, MATCH, SKIPPED
from .store import bind_workspace, db, SCHEMA_LOCK
from .workspace_store import ACTIVE_WORKSPACE, occupied_seats, pilot_at_capacity

router = APIRouter()


RUN_SOURCE_FAILURES = f"""(SELECT COALESCE(jsonb_agg(DISTINCT jsonb_build_object(
    'name', name, 'error', CASE WHEN category IS NULL OR category NOT IN ('rate_limited','{EXA_QUOTA_ERROR}','{OPENAI_QUOTA_ERROR}') THEN error END,
    'category', COALESCE(category, 'failed'))), '[]') FROM (
    SELECT s.name,s.error,s.category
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


@router.post("/internal/product-feedback", status_code=201)
def submit_product_feedback(feedback: ProductFeedback):
    with db(control=True) as conn:
        # The seen marker relies on feedback IDs being committed in order.
        conn.execute("LOCK TABLE rolewatch_control.product_feedback IN SHARE ROW EXCLUSIVE MODE")
        conn.execute("""
            INSERT INTO rolewatch_control.product_feedback (submission_id, message) VALUES (%s, %s)
            ON CONFLICT (submission_id) DO NOTHING
        """, (feedback.submission_id, feedback.message))
    return {"ok": True}


@router.get("/api/admin/product-feedback", dependencies=[Depends(require_admin)], response_model=ProductFeedbackPage)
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


@router.put("/api/admin/product-feedback/seen", dependencies=[Depends(require_admin)],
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


@router.get("/api/admin/workspaces", dependencies=[Depends(require_admin)], response_model=AdminOverview)
def admin_workspaces(request: Request):
    with db(control=True) as conn:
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
                FROM jobs j WHERE (j.posting_first_opened_at IS NOT NULL OR ({DECIDED}))
                GROUP BY j.workspace_id
            ), actions AS (
                SELECT DISTINCT ON (workspace_id) workspace_id,
                       jsonb_build_object('admin_subject', admin_subject, 'reason', reason,
                                          'recorded_at', recorded_at, 'blocked', blocked) AS latest
                FROM rolewatch_control.workspace_admin_actions
                ORDER BY workspace_id, id DESC
            )
            SELECT w.id, w.auth_subject, w.email, w.joined_at, w.last_activity_at, w.blocked_at,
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
        seats = occupied_seats(conn)
    return {
        "workspaces": workspaces,
        "occupied_seats": seats,
        "workspace_limit": open_signup_cap(),
        # Settled and in-flight dollars of the UTC day against the inference ceilings.
        "spend": {"today": float(spent_today), "ceiling": float(ceiling),
                  "background": float(background_today), "background_ceiling": float(background_ceiling)},
    }


# The newest index crawls, with what each read so far. A running crawl has no summary yet. The limit applies
# before the steps are added up, since a boards crawl has a step per source.
ADMIN_CRAWLS = """
    SELECT r.id, r.scope, r.state, r.started_at, r.finished_at, r.source_ids IS NOT NULL AS subset,
           (r.summary->>'left_unread')::int AS left_unread,
           steps.read, steps.failed, steps.new_openings, steps.closed,
           (SELECT COALESCE(jsonb_agg(jsonb_build_object('error', error, 'sources', n) ORDER BY n DESC), '[]')
            FROM (SELECT left(split_part(COALESCE(s.error, s.state), E'\n', 1), 160) AS error, count(*) AS n
                  FROM rolewatch_index.crawl_steps s WHERE s.run_id=r.id AND s.state<>'complete'
                  GROUP BY 1 ORDER BY n DESC LIMIT 5) top) AS failures
    FROM (SELECT * FROM rolewatch_index.crawl_runs ORDER BY slot DESC, id DESC LIMIT %s) r
    CROSS JOIN LATERAL (
        SELECT count(*) AS read, count(*) FILTER (WHERE s.state<>'complete') AS failed,
               COALESCE(sum(s.new_openings),0)::bigint AS new_openings,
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


@router.get("/api/admin/crawls", dependencies=[Depends(require_admin)], response_model=CrawlHistory)
def admin_crawls():
    """The index's size and its latest crawls, so the admin sees how far each got and why sources failed."""
    with db(control=True) as conn:
        return {"index": index_summary(conn), "crawls": conn.execute(ADMIN_CRAWLS, (ADMIN_CRAWL_ROWS,)).fetchall()}


@router.get("/api/admin/match-passes", dependencies=[Depends(require_admin)], response_model=MatchHistory)
def admin_match_passes():
    """Every account's matching passes, so the admin sees where each one stands and why."""
    with db(control=True) as conn:
        return {"match_runs": conn.execute(ADMIN_MATCH_RUNS, (ADMIN_ROWS, INDEX_WORKSPACE_ID)).fetchall()}


@router.post("/api/admin/workspaces/{workspace_id}/runs/{run_id}/cancel", dependencies=[Depends(require_admin)])
def admin_cancel_run(workspace_id: UUID, run_id: UUID):
    """Stop an account's matching pass, as when one is stuck. The next index refresh matches the account again."""
    with bind_workspace(workspace_id), db() as conn:
        screening_runs.cancel_run(conn, run_id)
    event("run_cancelled", run_id=str(run_id), workspace_id=str(workspace_id), outcome="admin")
    return {"cancelled": True}


class WorkspaceBlockRequest(BaseModel):
    blocked: bool
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=280)]


@router.patch("/api/admin/workspaces/{workspace_id}", dependencies=[Depends(require_admin)])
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
            if not change.blocked and pilot_at_capacity(conn, open_signup_cap()):
                raise HTTPException(409, "The pilot is full. Free a seat or raise the signup limit to unblock this workspace.")
            conn.execute("""UPDATE rolewatch_control.workspaces SET blocked_at=CASE WHEN %s THEN now() END
                WHERE id=%s""", (change.blocked, workspace_id))
            conn.execute("""INSERT INTO rolewatch_control.workspace_admin_actions
                (workspace_id, admin_subject, blocked, reason, recorded_at) VALUES (%s,%s,%s,%s,now())""",
                         (workspace_id, request.state.auth_subject, change.blocked, change.reason))
    return {"blocked": change.blocked}
