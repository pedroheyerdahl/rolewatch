"""Automatic stops: record every one in the stops table and email the admin about it.

A stop is a listed operational event, a provider billing failure, or an expectation the watchdog finds unmet. Stops of
Rolewatch-wide work are emailed right away. The daily summary at 08:00 São Paulo counts the other stops since the last one."""
import logging
from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

import psycopg

from . import index_facts_batch, index_store, source_discovery
from .config import INDEX_WORKSPACE_ID, index_facts_daily_usd, source_discovery_daily_usd, workday_feed_enabled
from .invitation_email import send_stop_alert_email
from .source_http import egress_lane
from .schedule import CATCH_UP, slots
from .store import PENDING_INVITE_REQUEST, database_url, db, scheduled_searches
from .telemetry import EXA_QUOTA_ERROR, OPENAI_QUOTA_ERROR, context_fields

ZONE = ZoneInfo("America/Sao_Paulo")
DIGEST_HOUR = time(8)
WATCHDOG_SECONDS = 600
RETRY_SECONDS = 300  # After a failed send, as for the other emails.

# What each stop event means. The ones in URGENT stop Rolewatch-wide work and are emailed right away.
STOPS = {
    "provider_billing": "A provider refused paid calls for billing",
    "paid_limit_reached": "A budget or daily call limit was reached",
    "provider_failed": "A provider refused requests",
    "source_discovery_paused": "Source discovery paused",
    "source_discovery_failed": "Source discovery failed",
    "index_crawl_failed": "The index crawl failed",
    "index_harvest_failed": "Source harvesting failed",
    "index_facts_failed": "Index description reads failed",
    "index_embedding_failed": "Index embedding failed",
    "index_dedup_failed": "Index deduplication failed",
    "index_coverage_failed": "The coverage scorecard failed",
    "index_source_paused": "An index source was paused",
    "index_shadow_failed": "An index matching shadow comparison failed",
    "workday_feed_failed": "The daily Workday dataset import failed",
    "index_shadow_queue_failed": "An index matching shadow comparison could not be queued",
    "index_shadow_persistence_failed": "Index matching shadow results could not be saved",
    "worker_pass_failed": "The worker stopped on an error",
    "worker_recovered": "Work was requeued after its worker lost it",
    "run_failed": "A search run failed",
    "assessment_failed": "A job gave up screening after its last attempt",
    "invitation_email_failed": "An invitation email failed",
    "invite_request_email_failed": "An invite request alert failed",
    "first_matches_email_failed": "A first-matches email failed",
    "watchdog": "Expected work did not happen",
}
URGENT = {"provider_billing", "source_discovery_paused", "source_discovery_failed", "index_crawl_failed",
          "index_harvest_failed", "index_facts_failed", "index_embedding_failed", "index_dedup_failed",
          "index_coverage_failed", "workday_feed_failed", "worker_pass_failed", "watchdog"}
BILLING = {OPENAI_QUOTA_ERROR, EXA_QUOTA_ERROR}

_seen = set()
_seen_lock = Lock()
_next_watch = _next_send = 0.0
# The stops of an email that failed to send, retried as they were so the retry keeps its idempotency key.
_unsent = {}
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
    if workspace == str(INDEX_WORKSPACE_ID) or (kind == "paid_limit_reached" and reason.startswith("shared_")):
        workspace = None
    return kind, reason, workspace


def _urgent(kind, reason, workspace):
    if workspace is not None or reason.endswith("rate_limited"):
        return False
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
        "index_crawl_overdue": ("""NOT EXISTS (SELECT FROM rolewatch_index.crawl_runs
            WHERE source_ids IS NULL AND scope='boards' AND state='complete'
              AND finished_at>now()-interval '26 hours')""", ()),
        # The slow sites roll in their own run, whose end says nothing of how far it read, so a stall shows as a slow
        # site with no complete read for three days, more than enough slots to reach every one.
        "slow_sites_unread": ("""EXISTS (SELECT FROM rolewatch_index.sources WHERE kind=ANY(%s) AND state='active'
            AND coalesce(last_complete_read,created_at)<now()-interval '3 days')""", (list(index_store.SLOW_KINDS),)),
    }
    if index_facts_daily_usd() > 0:
        # Each full crawl's coverage report counts the unread openings. Reads stalled when the latest crawl, hours
        # old, has no report or left openings unread, and nothing was spent on reads for a day and no batch is out.
        checks["index_reads_idle"] = ("""EXISTS (SELECT FROM (SELECT finished_at,summary FROM rolewatch_index.crawl_runs
                    WHERE source_ids IS NULL AND scope='boards' AND state='complete'
                    ORDER BY finished_at DESC LIMIT 1) latest
                WHERE latest.finished_at<now()-interval '2 hours'
                  AND coalesce((latest.summary->'description_facts'->>'unread')::int,1)>0)
            AND NOT EXISTS (SELECT FROM rolewatch_index.description_batches)
            AND NOT EXISTS (SELECT FROM rolewatch_control.daily_budgets
                WHERE workspace_id=%s AND budget=%s AND day>=(now() AT TIME ZONE 'UTC')::date-1
                  AND spent_dollars+reserved_dollars>0)""", (INDEX_WORKSPACE_ID, index_facts_batch.BUDGET))
    if workday_feed_enabled():
        # The dataset publishes a file a day. Its closure candidates that a workspace needs must be checked within two
        # days, and a Workday site we used to read that it leaves out must be read within a week, so neither queue stalls silently.
        checks["workday_feed_stale"] = ("""NOT EXISTS (SELECT FROM rolewatch_index.feed_files
            WHERE finished_at>now()-interval '48 hours')""", ())
        checks["workday_checks_overdue"] = ("""EXISTS (SELECT FROM rolewatch_index.posting_presence
            WHERE present AND feed_missing_since IS NOT NULL AND check_due_at<now()-interval '2 days')""", ())
        # Sites never read in full are the coverage backlog the scorecard reports, not a stalled queue.
        checks["workday_sites_unread"] = ("""EXISTS (SELECT FROM rolewatch_index.sources
            WHERE kind='workday' AND state='active' AND last_complete_read<now()-interval '7 days'
              AND coalesce(feed_read_at<now()-interval '2 days',true))""", ())
    if source_discovery_daily_usd() and now.hour >= 6:
        checks["source_discovery_idle"] = ("NOT EXISTS (SELECT FROM rolewatch_index.harvests WHERE crawl=%s)",
                                           (f"{source_discovery.DAY_PREFIX}{now.date().isoformat()}",))
    with db(control=True) as conn:
        unmet = [name for name, (query, params) in checks.items()
                 if conn.execute(f"SELECT {query} AS unmet", params).fetchone()["unmet"]]
        unmet += [f"workday_reads_idle proxy {lane}" if lane is not None else "workday_reads_idle"
                  for lane in _idle_workday_lanes(conn)]
        dropped = _dropped_search_slots(conn, now)
    for name in unmet:
        record("watchdog", name)
    for workspace_id, slot in dropped:
        record("watchdog", f"search_slot_dropped {slot:%d %b %H:%M} UTC", workspace_id, day=slot.date())


def _dropped_search_slots(conn, now):
    """The scheduled searches (workspace, slot) that slipped past the catch-up window without a run of their own.

    Looks two days back, so a worker that restarts after a long outage still reports what it missed."""
    return [(schedule["workspace_id"], slot) for schedule in scheduled_searches(conn)
            for slot in slots(now - CATCH_UP, schedule["rule"], within=timedelta(days=2))
            if slot not in schedule["queued_slots"]]


def _idle_workday_lanes(conn):
    """The egress IPs (None: no proxy) none of whose active Workday sites completed a read in 14 hours.

    A Workday run ends at every slot even when its IPs rest the whole time, and each host keeps its IP, so one stalled
    IP strands its sites while the others keep reading. 14 hours leaves room for an IP that read all its sites early in
    one slot to start again in the next, 12 hours later."""
    read = {}
    for row in conn.execute("""SELECT url, coalesce(last_complete_read>now()-interval '14 hours',false) AS recent
                               FROM rolewatch_index.sources WHERE kind='workday' AND state='active'"""):
        lane = egress_lane(row["url"])
        read[lane] = read.get(lane, False) or row["recent"]
    return [lane for lane, recent in read.items() if not recent]


def deliver_alerts(admin_subject, *, now=None):
    """Email the admin new urgent stops, and once a day after 08:00 São Paulo, every stop since the last summary."""
    global _next_watch, _next_send
    if monotonic() < _next_send:
        return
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
        # Urgent stops go only by the urgent email, which retries them, so the summary never repeats one.
        daily = due("s.digested_at IS NULL AND NOT s.urgent AND s.first_at<%s",
                    digest_after) if now >= digest_after else []
    for column, stops in (("alerted_at", urgent), ("digested_at", daily)):
        if column in _unsent:
            stops = [stop for stop in stops if stop["id"] in _unsent[column]]
        if not stops:
            _unsent.pop(column, None)
            continue
        ids = [stop["id"] for stop in stops]
        subject = (f"Rolewatch stopped: {_title(stops[0])}" if column == "alerted_at"
                   else f"Rolewatch stops summary: {len(stops)} since the last one")
        text = "\n".join(_line(stop) for stop in stops) if column == "alerted_at" else _summary(stops)
        if not send_stop_alert_email(admin["email"], f"{column}:{','.join(map(str, ids))}", subject, text):
            _unsent[column] = set(ids)
            _next_send = monotonic() + RETRY_SECONDS
            return
        _unsent.pop(column, None)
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
