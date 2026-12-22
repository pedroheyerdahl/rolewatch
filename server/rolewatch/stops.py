"""Record operational stops and notify the admin."""
import logging
from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

from . import closure_audit, index_retention, index_store, source_discovery
from .config import (INDEX_WORKSPACE_ID, backlog_allowance, source_discovery_daily_usd,
                     workday_feed_enabled)
from .invitation_email import send_stop_alert_email
from .store import PENDING_INVITE_REQUEST, database_url, db, refresh_due_workspaces
from .telemetry import EXA_QUOTA_ERROR, OPENAI_QUOTA_ERROR, context_fields

ZONE = ZoneInfo("America/Sao_Paulo")
DIGEST_HOUR = time(8)
WATCHDOG_SECONDS = 600
RETRY_SECONDS = 300  # After a failed send, as for the other emails.
MATCH_GRACE = timedelta(hours=1)

STOPS = {
    "provider_billing": "A provider refused paid calls for billing",
    "ai_route_gateway_fallback": "OpenAI has no credit, so calls run through the AI Gateway",
    "paid_limit_reached": "A spending or call limit was reached",
    "provider_usage_unpriced": "A paid call ended without usage, so it counts at its worst-case cost",
    "provider_failed": "A provider refused requests",
    "source_discovery_paused": "Source discovery paused",
    "source_discovery_failed": "Source discovery failed",
    "index_crawl_failed": "The index crawl failed",
    "index_harvest_failed": "Source harvesting failed",
    "index_facts_failed": "Index description reads failed",
    "index_location_keys_failed": "Location keys stopped updating, so matching ranks postings without the location filter",
    "index_match_cut": "A search's ranking reached its time limit and screened fewer candidates",
    "index_embedding_failed": "Index embedding failed",
    "index_dedup_failed": "Index deduplication failed on an opening or a pass, which a later pass retries",
    "index_dedup_stalled": "Index deduplication keeps failing",
    "index_coverage_failed": "The coverage scorecard failed",
    "closure_audit_failed": "The weekly closure audit failed",
    "index_retention_failed": "Index retention failed",
    "index_source_paused": "An index source was paused",
    "index_source_retired": "A board gone for over a week was retired and its postings closed",
    "workday_feed_failed": "The daily Workday dataset import failed",
    "workday_manifest_unavailable": "The hourly Workday dataset check could not read the manifest",
    "worker_pass_failed": "The worker stopped on an error",
    "background_job_failed": "A worker background job failed and runs again shortly",
    "worker_recovered": "Work was requeued after its worker lost it",
    "run_failed": "A search run failed",
    "assessment_failed": "A job gave up screening after its last attempt",
    "invitation_email_failed": "An invitation email failed",
    "invite_request_email_failed": "An invite request alert failed",
    "first_matches_email_failed": "A first-matches email failed",
    "location_unread": "Jobs were held out of inboxes because no reader could place their location",
    "location_unverified": "A job was held out of inboxes because its location reading quoted text the posting lacks",
    "rescreen_deferred": "Screening kept saved results for jobs whose index version and listing are both gone",
    "watchdog": "Expected work did not happen",
}
URGENT = {"provider_billing", "source_discovery_paused", "source_discovery_failed", "index_crawl_failed",
          "index_harvest_failed", "index_facts_failed", "index_location_keys_failed", "index_embedding_failed", "index_dedup_stalled",
          "index_coverage_failed", "closure_audit_failed", "index_retention_failed",
          "workday_feed_failed", "worker_pass_failed", "background_job_failed", "watchdog"}
BILLING = {OPENAI_QUOTA_ERROR, EXA_QUOTA_ERROR}

_seen = set()
_seen_lock = Lock()
_next_watch = 0.0
# Retry each email type separately, keeping its original batch for idempotency.
_retries = {}
_log = logging.getLogger(__name__)


def _stop(record):
    """The stop an event reports as (kind, reason, workspace id), or None."""
    fields = record.__dict__
    reason = " ".join(str(part) for part in (fields.get("provider"), fields.get("reason")) if part)
    if fields.get("reason") in BILLING:
        return "provider_billing", fields["reason"], None
    kind = record.getMessage()
    if kind not in STOPS:
        return None
    workspace = fields.get("workspace_id") or context_fields().get("workspace_id")
    # An unread location is the reader's gap, the same in every account that screens the job.
    if (workspace == str(INDEX_WORKSPACE_ID) or kind in ("location_unread", "location_unverified")
            or (kind == "paid_limit_reached" and reason.startswith("shared_"))):
        workspace = None
    return kind, reason, workspace


def _urgent(kind, reason, workspace):
    if workspace is not None or reason.endswith("rate_limited"):
        return False
    # A shared limit, such as the inference ceiling, holds every account's screening or the index's work.
    return kind in URGENT or (kind == "paid_limit_reached" and reason.startswith("shared_"))


def record(kind, reason="", workspace_id=None, *, day=None):
    """Save a stop once per UTC day, or once per `day` when the stop belongs to an earlier one. Repeats in this
    process skip the database."""
    today = datetime.now(UTC).date()
    key = (day or today, kind, reason, workspace_id and str(workspace_id))
    with _seen_lock:
        if key in _seen:
            return
        _seen.difference_update({seen for seen in _seen if seen[0] < today - timedelta(days=3)})
        _seen.add(key)
    try:
        # A connection of its own: the caller's transaction may roll back, and a full pool must not block the event.
        with psycopg.connect(database_url(), autocommit=True, connect_timeout=5) as conn:
            conn.execute("""INSERT INTO rolewatch_control.stops (day,kind,reason,workspace_id,urgent)
                            VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                         (*key, _urgent(kind, reason, key[3])))
    except psycopg.Error:
        with _seen_lock:
            _seen.discard(key)
        _log.warning("Could not record the stop %s %s", kind, reason)


class StopHandler(logging.Handler):
    """Record the stops among the events the process logs."""

    def emit(self, log_record):
        if (stop := _stop(log_record)) is not None:
            record(*stop)


@contextmanager
def recording():
    """Record the stops this process logs while inside."""
    logger, handler = logging.getLogger("rolewatch.events"), StopHandler()
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)


def watch():
    """Record a watchdog stop for each piece of expected work that did not happen."""
    now = datetime.now(UTC)
    checks = {
        "first_matches_email_overdue": ("""EXISTS (SELECT FROM rolewatch_control.workspaces
            WHERE first_matches_email_due_at<now()-interval '1 hour' AND first_matches_emailed_at IS NULL
              AND blocked_at IS NULL AND email IS NOT NULL)""", ()),
        "invite_request_alert_overdue": (f"""EXISTS (SELECT FROM rolewatch_control.invite_requests r
            WHERE r.notification_due_at<now()-interval '1 hour' AND {PENDING_INVITE_REQUEST})""", ()),
        "index_crawl_overdue": (f"""NOT EXISTS (SELECT FROM rolewatch_index.crawl_runs
            WHERE {index_store.FULL_BOARDS_CRAWL} AND finished_at>now()-interval '26 hours')""", ()),
        # The slow sites roll in their own run, whose end says nothing of how far it read, so a stall shows as a slow
        # site with no complete read for three days, more than enough slots to reach every one.
        "slow_sites_unread": ("""EXISTS (SELECT FROM rolewatch_index.sources WHERE kind=ANY(%s) AND state='active'
            AND coalesce(last_complete_read,created_at)<now()-interval '3 days')""", (list(index_store.SLOW_KINDS),)),
        # Workday runs read the sites the daily dataset leaves out, each at least daily, so one unread for three slots
        # since it was added or the dataset stopped covering it means the reads stalled. Cloudflare challenges most of
        # our Workday requests, so the name expects that block (docs/OPERATIONS.md says what else shows here).
        "workday_sites_blocked": ("""EXISTS (SELECT FROM rolewatch_index.sources WHERE kind='workday' AND state='active'
            AND NOT coalesce(feed_read_at>now()-%(covers)s,false)
            AND greatest(coalesce(last_complete_read,created_at),feed_read_at+%(covers)s)<now()-interval '36 hours')""",
                                 {"covers": index_store.feed_covers()}),
        # The closure audit is due weekly. One that keeps failing or keeps being cut short leaves the last scorecard
        # older than a week and a day.
        "closure_audit_overdue": ("""EXISTS (SELECT FROM rolewatch_index.coverage_scorecards WHERE sample=%(sample)s)
            AND NOT EXISTS (SELECT FROM rolewatch_index.coverage_scorecards
                WHERE sample=%(sample)s AND created_at>now()-interval '8 days')""", {"sample": closure_audit.SAMPLE}),
        # Retention is due daily, dry run or not, so a run that keeps failing or being cut short shows in two days.
        "index_retention_overdue": ("""EXISTS (SELECT FROM rolewatch_index.coverage_scorecards WHERE sample=%(sample)s)
            AND NOT EXISTS (SELECT FROM rolewatch_index.coverage_scorecards
                WHERE sample=%(sample)s AND created_at>now()-interval '2 days')""", {"sample": index_retention.SAMPLE}),
    }
    # Each hourly facts pass checks the unread locations with code and gives the latest full crawl its coverage report,
    # so a crawl hours old with no report means the pass keeps failing or being cut short.
    checks["index_facts_stalled"] = (f"""EXISTS (SELECT FROM (SELECT finished_at,summary FROM rolewatch_index.crawl_runs
                WHERE {index_store.FULL_BOARDS_CRAWL}
                ORDER BY finished_at DESC LIMIT 1) latest
            WHERE latest.finished_at<now()-interval '3 hours' AND NOT coalesce(latest.summary ? 'description_facts',false))""", ())
    if workday_feed_enabled():
        # The dataset publishes a file a day, and its closure candidates that a workspace needs must be checked within
        # two days, so neither the file nor the checks stall silently.
        checks["workday_feed_stale"] = ("""NOT EXISTS (SELECT FROM rolewatch_index.feed_files
            WHERE finished_at>now()-interval '48 hours')""", ())
        checks["workday_checks_overdue"] = ("""EXISTS (SELECT FROM rolewatch_index.posting_presence
            WHERE present AND feed_missing_since IS NOT NULL AND check_due_at<now()-interval '2 days')""", ())
    if source_discovery_daily_usd() and now.hour >= 6:
        checks["source_discovery_idle"] = ("NOT EXISTS (SELECT FROM rolewatch_index.harvests WHERE crawl=%s)",
                                           (f"{source_discovery.DAY_PREFIX}{now.date().isoformat()}",))
    with db(control=True) as conn:
        unmet = [name for name, (query, params) in checks.items()
                 if conn.execute(f"SELECT {query} AS unmet", params).fetchone()["unmet"]]
        unmatched = _unmatched_refresh(conn, now)
        spikes = _spend_spikes(conn)
        failing = _failing_platforms(conn)
    if (allowance := backlog_allowance()) and allowance[1] < now.date():
        unmet.append("inference_backlog_ended")  # Still set after its last day, so remove it.
    unmet += [f"spend_spike {budget}" for budget in spikes]
    unmet += [f"platform_failing {kind}: {error}" for kind, error in failing]
    for name in unmet:
        record("watchdog", name)
    for workspace_id in unmatched:
        record("watchdog", "refresh_not_matched", workspace_id)


def _spend_spikes(conn):
    """The index steps that spent or still hold over twice their median day of the week before yesterday, and at least
    a dollar, yesterday. Holds count, so a batch settling late still shows. No step has a cap of its own beyond the
    ceilings, so a runaway shows here first."""
    return [row["budget"] for row in conn.execute("""SELECT d.budget FROM rolewatch_control.daily_budgets d
        WHERE d.workspace_id=%s AND d.day=(now() AT TIME ZONE 'UTC')::date-1 AND d.spent_dollars+d.reserved_dollars>=1
          AND d.spent_dollars+d.reserved_dollars>2*(SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY p.spent_dollars)
              FROM rolewatch_control.daily_budgets p WHERE p.workspace_id=d.workspace_id AND p.budget=d.budget
                AND p.day BETWEEN (now() AT TIME ZONE 'UTC')::date-8 AND (now() AT TIME ZONE 'UTC')::date-2)
        ORDER BY d.budget""", (INDEX_WORKSPACE_ID,))]


def _failing_platforms(conn):
    """The (kind, error) of each platform where a tenth of its boards, and at least ten, last failed on one error within
    a day. One board failing is its own problem. Many at once mean the platform changed or refuses our reads. Jsonld and
    extracted boards are unrelated sites, so they share no platform. A read a newer one replaced did not fail."""
    return [(row["kind"], row["error"]) for row in conn.execute("""
        SELECT kind,left(error,80) AS error FROM (
            SELECT DISTINCT ON (c.source_id) s.kind,c.state,c.error FROM rolewatch_index.crawl_steps c
            JOIN rolewatch_index.sources s ON s.id=c.source_id
            WHERE c.finished_at>now()-interval '1 day' AND s.state<>'retired' AND s.kind NOT IN ('jsonld','extracted')
            ORDER BY c.source_id,c.finished_at DESC) latest
        WHERE state<>'complete' AND error IS NOT NULL GROUP BY 1,2
        HAVING count(*)>=10 AND count(*)*10>=(SELECT count(*) FROM rolewatch_index.sources b
                                              WHERE b.kind=latest.kind AND b.state<>'retired')
        ORDER BY 1,2""")]


def _unmatched_refresh(conn, now):
    """The accounts still waiting for a search an hour after the latest index refresh, which queues one at once."""
    refresh = index_store.latest_crawl(conn)
    if refresh is None or refresh["finished_at"] > now - MATCH_GRACE:
        return []
    return list(refresh_due_workspaces(conn, refresh["finished_at"]))


def record_ranking_failure(run, reason):
    # Write the refusal on the run that observed it, before fallback can change the matching result.
    with db(control=True) as conn:
        conn.execute("""UPDATE runs
            SET pending_ranking_stops=jsonb_build_object(
                %s || ':' || (now() AT TIME ZONE 'UTC')::date,
                jsonb_build_object('reason',%s::text,'at',now())) || pending_ranking_stops
            WHERE (workspace_id,id)=(%s,%s)""", (reason, reason, run["workspace_id"], run["id"]))


def publish_ranking_failures():
    # Write stops before touching the run rows. A failed transfer leaves the observations on the runs.
    with db(control=True) as conn:
        conn.execute("SET LOCAL statement_timeout = '1s'")
        rows = conn.execute("""WITH pending AS (
            SELECT r.workspace_id, r.id, e.key, e.value->>'reason' AS reason,
                   (e.value->>'at')::timestamptz AS observed_at
            FROM runs r CROSS JOIN LATERAL jsonb_each(r.pending_ranking_stops) e
            WHERE r.pending_ranking_stops<>'{}'
        ), scoped AS (
            SELECT *, (observed_at AT TIME ZONE 'UTC')::date AS day, reason=%s AS urgent,
                   CASE WHEN reason<>%s THEN workspace_id END AS alert_workspace_id
            FROM pending
        )
        SELECT day,reason,urgent,alert_workspace_id,min(observed_at) AS first_at,
               jsonb_agg(jsonb_build_object('workspace_id',workspace_id,'run_id',id,'key',key)) AS sources
        FROM scoped GROUP BY day,reason,urgent,alert_workspace_id
        ORDER BY urgent DESC, first_at,reason,alert_workspace_id LIMIT 250""",
                            (OPENAI_QUOTA_ERROR, OPENAI_QUOTA_ERROR)).fetchall()
        if not rows:
            return
        with conn.cursor() as cursor:
            cursor.executemany("""INSERT INTO rolewatch_control.stops(day,kind,reason,workspace_id,urgent,first_at)
                VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", [
                (row["day"], "provider_billing" if row["urgent"] else "provider_failed",
                 row["reason"] if row["urgent"] else f"openai {row['reason']}", row["alert_workspace_id"],
                 row["urgent"], row["first_at"]) for row in rows
            ])
        sources = Jsonb([source for row in rows for source in row["sources"]])
        conn.execute("""WITH published AS (
            SELECT workspace_id,run_id,array_agg(key) AS keys
            FROM jsonb_to_recordset(%s) AS s(workspace_id uuid,run_id uuid,key text)
            GROUP BY workspace_id,run_id
        )
        UPDATE runs r SET pending_ranking_stops=r.pending_ranking_stops-p.keys
        FROM published p WHERE (r.workspace_id,r.id)=(p.workspace_id,p.run_id)""", (sources,))


def deliver_alerts(admin_subject, *, now=None):
    """Send urgent alerts and summarize other stops at 08:00 São Paulo."""
    global _next_watch
    if monotonic() >= _next_watch:
        _next_watch = monotonic() + WATCHDOG_SECONDS
        watch()
    now = now or datetime.now(UTC)
    digest_after = datetime.combine(now.astimezone(ZONE).date(), DIGEST_HOUR, ZONE)
    with db(control=True) as conn:
        admin = conn.execute("""SELECT email FROM rolewatch_control.workspaces
            WHERE auth_subject=%s AND blocked_at IS NULL AND email IS NOT NULL""", (admin_subject,)).fetchone()
        if admin is None:
            return

        def due(condition, *params):
            return conn.execute(f"""SELECT s.id,s.kind,s.reason,s.first_at,w.email FROM rolewatch_control.stops s
                LEFT JOIN rolewatch_control.workspaces w ON w.id=s.workspace_id
                WHERE {condition} ORDER BY s.first_at,s.id""", params).fetchall()

        urgent = due("s.alerted_at IS NULL AND s.urgent")
        daily = due("s.digested_at IS NULL AND NOT s.urgent AND s.first_at<%s",
                    digest_after) if now >= digest_after else None
    for column, stops in (("alerted_at", urgent), ("digested_at", daily)):
        if stops is None:
            continue
        if retry := _retries.get(column):
            deadline, batch = retry
            if monotonic() < deadline:
                continue
            stops = [stop for stop in stops if stop["id"] in batch]
        if not stops:
            _retries.pop(column, None)
            continue
        ids = [stop["id"] for stop in stops]
        subject = (f"Rolewatch stopped: {_title(stops[0])}" if column == "alerted_at"
                   else f"Rolewatch stops summary: {len(stops)} since the last one")
        text = "\n".join(_line(stop) for stop in stops) if column == "alerted_at" else _summary(stops)
        if not send_stop_alert_email(admin["email"], f"{column}:{','.join(map(str, ids))}", subject, text):
            _retries[column] = monotonic() + RETRY_SECONDS, set(ids)
            return
        _retries.pop(column, None)
        with db(control=True) as conn:
            conn.execute(f"UPDATE rolewatch_control.stops SET {column}=now() WHERE id=ANY(%s)", (ids,))


def _title(stop):
    return STOPS.get(stop["kind"], stop["kind"])


def _line(stop):
    when = stop["first_at"].astimezone(ZONE).strftime("%d %b %H:%M")
    detail = ", ".join(part for part in (stop["reason"], stop["email"] and f"account {stop['email']}") if part)
    return f"- {when} São Paulo time: {_title(stop)}" + (f" ({detail})" if detail else "")


def _summary(stops):
    """One line per kind and reason: how often it happened, since when, and for which accounts."""
    groups = {}
    for stop in stops:
        groups.setdefault((stop["kind"], stop["reason"]), []).append(stop)
    lines = []
    for (_kind, reason), group in groups.items():
        first, last = (group[0]["first_at"], group[-1]["first_at"])
        accounts = sorted({stop["email"] for stop in group if stop["email"]})
        detail = ", ".join(part for part in (reason, accounts and f"{len(accounts)} accounts: " + ", ".join(accounts[:3])
                                             + (" ..." if len(accounts) > 3 else "")) if part)
        span = first.astimezone(ZONE).strftime("%d %b %H:%M")
        if last != first:
            span += " to " + last.astimezone(ZONE).strftime("%d %b %H:%M")
        lines.append(f"- {_title(group[0])}" + (f" ({detail})" if detail else "")
                     + f": {len(group)}x, {span} São Paulo time")
    return "\n".join(lines)
