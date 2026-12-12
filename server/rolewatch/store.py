"""Postgres persistence for sources, posting versions, and user actions."""
import json
import os
import re
from concurrent.futures import CancelledError
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import datetime
from threading import Event
from time import monotonic, sleep
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID, uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .boards import (FEEDS, ats_identity_key, ats_lead, posting_employment, posting_key, posting_location,
                     url_identity_key, validate_source, with_greenhouse_pay)
from .boards.facts import board_facts
from .boards.common import public_url, registrable_domain, url_parts
from .boards.feeds import workable_shortlink_path
from .config import INDEX_WORKSPACE_ID, LOCAL_SUBJECT, LOCAL_WORKSPACE_ID, RESULT_SALT, invite_only_enabled, open_signup_cap
from .criteria import criteria_from, search_setup_error
from . import content_hash, index_version
from .migrations import (consolidate, continuous_matching, coverage_bench, crawl_subsets, employer_pages,
                         employer_registry, enterprise_sites, extracted_sources, first_matches_email, guest_preview,
                         index_board_facts, index_cascade, index_dedup, index_facts, index_match,
                         job_index, jsonld_sites, posting_click,
                         product_feedback, registry_harvest, resume_import, run_steps, saved_facts, saved_replies,
                         screening_funnel,
                         slow_crawl, source_discovery, stops, work_leases, workday_feed, workday_queue)
from .posting_facts import PostingFacts
from .queues import PROFILE_DIGEST, SCREENING_INPUT
from .employers import employer_key
from .text import text_key

DEFAULT_DB_URL = "postgresql://rolewatch:rolewatch@127.0.0.1:55432/rolewatch"
# Bump when screening rules change.
POLICY = "2026-12-regular-attendance-and-place-lists"
MIGRATIONS = ((8, consolidate.migrate), (9, run_steps.migrate), (10, work_leases.migrate),
              (11, product_feedback.migrate), (12, first_matches_email.migrate), (13, job_index.migrate),
              (14, registry_harvest.migrate), (15, coverage_bench.migrate),
              (16, enterprise_sites.migrate), (17, posting_click.migrate),
              (18, posting_click.remember_first_open), (19, product_feedback.remember_last_seen),
              (20, jsonld_sites.migrate), (21, index_dedup.migrate),
              (22, saved_facts.migrate), (23, index_match.migrate), (24, crawl_subsets.migrate),
              (25, screening_funnel.migrate), (26, source_discovery.migrate), (27, index_facts.migrate),
              (28, employer_pages.migrate), (29, index_facts.read_on_schedule), (30, extracted_sources.migrate),
              (31, index_cascade.migrate), (32, stops.migrate), (33, workday_queue.migrate),
              (34, index_facts.batch_endpoint), (35, index_board_facts.migrate),
              (36, job_index.register_found_boards), (37, index_facts.read_digests),
              (38, workday_feed.migrate), (39, index_match.location_keys), (40, slow_crawl.migrate),
              (41, index_facts.parallel_batches), (42, workday_feed.resume), (43, resume_import.drop_evidence),
              (44, jsonld_sites.retry_pages), (45, saved_facts.keep_readings), (46, index_match.ranking_evidence),
              (47, continuous_matching.migrate), (48, saved_replies.migrate),
              (49, continuous_matching.drop_pause), (50, index_match.board_facts_at_read),
              (51, workday_feed.count_misses), (52, job_index.merge_case_twins),
              (53, employer_registry.migrate), (54, guest_preview.migrate))
SCHEMA_LOCK = "SELECT pg_advisory_xact_lock(111916)"
SCHEMA_POLL_SECONDS = 2
JOB_IDENTITY_LOCK = 111921
FACT_READ_LOCK = 111931
# One worker at a time holds this for its whole life. A deploy starts the new worker while the old one drains, and two
# pools of WORKER_POOL_SIZE do not fit the database's connection limit, so the new one waits here until the old exits.
WORKER_SLOT_LOCK = 111944
WORKER_SLOT_POLL_SECONDS = 2
API_POOL_SIZE = 8
# A database that is out of connections frees some within seconds, as a deploy's old containers finish. Starting
# processes wait for one this long instead of crashing, which a deploy would count as a failed release.
CONNECT_RETRY_SECONDS = 60
APPLICATION_STAGES = ("Submitted", "Recruiter screen", "Interviewing", "Technical interview", "Final interview", "Offer")
UNKNOWN_APPLICATION_STAGE = "Stage unknown"
CLOSED_APPLICATION_STATUSES = ("Rejected", "Declined")
APPLIED_STATUSES = (*APPLICATION_STAGES, *CLOSED_APPLICATION_STATUSES)
RETRYABLE_ASSESSMENT_STATES = ("error", "superseded", "cancelled")
STATUSES = (
    "Not applied yet", "Decided not to apply", *APPLIED_STATUSES, UNKNOWN_APPLICATION_STAGE,
)
# Bound what a single workspace can send the model: the profile travels with every
# assessment, and each re-screen replays it across the whole inbox. ~256 KB is roughly
# eight times a large résumé-derived profile. shortcut: generous char bound, tighten if
# legitimate profiles approach it.
MAX_PROFILE_BYTES = 256 * 1024
MAX_POSTING_DESCRIPTION_CHARS = 60_000  # Matches the live web page cap in exa_client.

# Undo follows the previous decision for the job. Remove both status transitions in each pair.
UNDONE_DECISION_EVENTS = """
    SELECT u.job_id, undone.id
    FROM decision_feedback u
    JOIN LATERAL (
        SELECT event_id FROM decision_feedback WHERE job_id=u.job_id AND id<u.id ORDER BY id DESC LIMIT 1
    ) target ON true
    CROSS JOIN LATERAL (VALUES (u.event_id), (target.event_id)) undone(id)
    WHERE u.action='undo' AND u.source IN ('review','skipped') AND undone.id IS NOT NULL
"""

_workspace = ContextVar[UUID | None]("rolewatch_workspace", default=None)
_pool = ContextVar[ConnectionPool | None]("rolewatch_pool", default=None)
_run_claim = ContextVar[UUID | None]("rolewatch_run_claim", default=None)
_worker_stopping = ContextVar[Event | None]("rolewatch_worker_stopping", default=None)


class ProfileTooLarge(ValueError):
    """The submitted profile exceeds the per-workspace storage and model-input bound."""


class WorkspaceNotFound(LookupError):
    """The authenticated account has no usable workspace."""


class WorkspaceBlocked(RuntimeError):
    """Pilot access was suspended by an admin."""

    work_deferred = True

    def __init__(self):
        super().__init__("This workspace is blocked.")


class SignupCapacityReached(RuntimeError):
    """The open pilot has reached its workspace cap."""


def database_url() -> str:
    url = os.environ.get("DATABASE_URL", DEFAULT_DB_URL)
    options = conninfo_to_dict(url).get("options", os.environ.get("PGOPTIONS", ""))
    # Compilation can dominate execution time for short queries with high estimated costs.
    # A process killed mid-transaction can leave its session open. The idle timeout releases an idle session's locks,
    # and the TCP timeout ends a session left writing results to a client that is gone. Parallel workers share
    # the host's small /dev/shm, and large index scans exhausted it ("could not resize shared memory segment").
    # Keepalives let the server drop an idle session whose container is gone: orphans filled all 100 slots at 18:15 UTC.
    # The connection check cancels a running query whose container is gone: eight orphaned scans ran for hours and
    # left 5 GB of temporary files on the database volume.
    return make_conninfo(url, options=f"{options} -c jit=off -c idle_in_transaction_session_timeout=10min "
                                      "-c tcp_user_timeout=60s -c client_connection_check_interval=10s "
                                      "-c max_parallel_workers_per_gather=0 "
                                      "-c tcp_keepalives_idle=60 -c tcp_keepalives_interval=10 -c tcp_keepalives_count=3".strip())


def current_conninfo() -> str:
    """The database the bound pool serves, else the configured one: for a session that cannot come from the pool."""
    pool = _pool.get()
    return pool.conninfo if pool is not None else database_url()


def connect(conninfo=None, **kwargs):
    """A session of its own, waiting up to CONNECT_RETRY_SECONDS while the database has no free connection."""
    deadline = monotonic() + CONNECT_RETRY_SECONDS
    while True:
        try:
            return psycopg.connect(database_url() if conninfo is None else conninfo, **kwargs)
        except psycopg.OperationalError as exc:
            # A refused connection carries no SQLSTATE, only the server's message. A role without the superuser
            # attribute is refused earlier, once only the reserved slots are left.
            if not any(full in str(exc) for full in ("too many clients", "remaining connection slots are reserved")) \
                    or monotonic() >= deadline:
                raise
            sleep(1)


@contextmanager
def worker_slot():
    """Hold the worker slot for the process's life, waiting while a worker that a deploy replaces drains. Returns
    False without it when this process is asked to stop first, as a newer deploy replaces it before it starts."""
    with connect(autocommit=True) as conn:
        while not conn.execute("SELECT pg_try_advisory_lock(%s)", (WORKER_SLOT_LOCK,)).fetchone()[0]:
            if worker_draining():
                yield False
                return
            sleep(WORKER_SLOT_POLL_SECONDS)
        yield True


def connection_pool(*, max_size=API_POOL_SIZE, conninfo=None):
    return ConnectionPool(conninfo if conninfo is not None else database_url(), kwargs={"row_factory": dict_row},
                          min_size=1, max_size=max_size, timeout=5, open=False)


@contextmanager
def bind_run_claim(claim_id: UUID):
    token = _run_claim.set(claim_id)
    try:
        yield
    finally:
        _run_claim.reset(token)


@contextmanager
def bind_connection_pool(pool: ConnectionPool | None):
    token = _pool.set(pool)
    try:
        yield
    finally:
        _pool.reset(token)


@contextmanager
def stop_worker_work_on_exit():
    stopping = Event()
    token = _worker_stopping.set(stopping)
    try:
        yield
    finally:
        stopping.set()
        _worker_stopping.reset(token)


# Set when the platform asks the worker process to stop, as a deploy replaces it. Work the worker can save is saved
# before the process exits, as crawls do with the reads in flight.
_worker_draining = Event()


def drain_worker(*_):
    _worker_draining.set()


def worker_draining():
    return _worker_draining.is_set()


def worker_stopping():
    return (stopping := _worker_stopping.get()) is not None and stopping.is_set()


def check_worker_stopping():
    if worker_stopping():
        raise CancelledError


@contextmanager
def db(*, control: bool = False, read_snapshot: bool = False):
    workspace_id = None if control else _workspace.get()
    if not control and workspace_id is None:
        raise WorkspaceNotFound("A workspace is required for this database transaction.")
    pool = _pool.get()
    connection = pool.connection() if pool is not None else connect(row_factory=dict_row)
    with connection as conn:
        if read_snapshot:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if workspace_id is not None:
            conn.execute("SET LOCAL ROLE rolewatch_workspace")
            conn.execute("SELECT set_config('rolewatch.workspace_id', %s, true)", (str(workspace_id),))
        yield conn


def workspace_id_for_subject(auth_subject: str) -> UUID | None:
    with db(control=True) as conn:
        row = conn.execute("SELECT id,blocked_at FROM rolewatch_control.workspaces WHERE auth_subject=%s",
                           (auth_subject,)).fetchone()
        if row is None:
            return None
        if row["blocked_at"] is not None:
            raise WorkspaceBlocked
        return row["id"]


def saved_posting_facts(step_digest: str, read_digest: str) -> PostingFacts | None:
    """The facts a step saved for what it read, or None when none match both digests or the saved JSON no longer fits."""
    with db(control=True) as conn:
        row = conn.execute("SELECT facts FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                           (step_digest, read_digest)).fetchone()
    return None if row is None else index_version.saved_facts(row["facts"])


@contextmanager
def claim_posting_facts(step_digest: str, read_digest: str):
    """Hold one fact read for its duration, so concurrent assessments of the same posting wait for it. The claim keeps
    a connection while the read takes others, so a pool that screens needs more than one connection per assessment."""
    with db(control=True) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, %s))", (f"{step_digest}:{read_digest}",
                                                                                 FACT_READ_LOCK))
        yield


ON_CONFLICT = {
    True: "UPDATE SET facts=EXCLUDED.facts, reading_digest=EXCLUDED.reading_digest, reading=EXCLUDED.reading, "
          "saved_at=now()",
    False: "NOTHING",
}


def save_posting_facts(step_digest: str, read_digest: str, facts: PostingFacts,
                       reading: tuple[str, dict] | None = None, *, conn=None, replace=True) -> None:
    """Save the facts under both digests, for every workspace and the job index, with the reading digest and model
    reading they were grounded from when the step keeps it. A later save replaces the earlier one, except a save that
    carries an earlier read, which passes `replace=False`."""
    reading_digest, reply = reading if reading and reading[1] is not None else (None, None)
    with (db(control=True) if conn is None else nullcontext(conn)) as conn:
        conn.execute(f"""INSERT INTO rolewatch_index.saved_facts (step_digest, read_digest, facts, reading_digest, reading)
                         VALUES (%s,%s,%s,%s,%s) ON CONFLICT (step_digest, read_digest) DO {ON_CONFLICT[replace]}""",
                     (step_digest, read_digest, Jsonb(facts.model_dump(mode="json")), reading_digest,
                      None if reply is None else Jsonb(reply)))


def saved_reply(step_digest: str, input_digest: str) -> dict | None:
    """The bound workspace's saved reply of a screening step to this exact input, marked used."""
    with db() as conn:
        row = conn.execute("""UPDATE screening_replies SET used_at=now() WHERE step_digest=%s AND input_digest=%s
                              RETURNING reply""", (step_digest, input_digest)).fetchone()
    return None if row is None else row["reply"]


def save_reply(step_digest: str, input_digest: str, reply: dict) -> None:
    with db() as conn:
        conn.execute("""INSERT INTO screening_replies (step_digest, input_digest, reply) VALUES (%s,%s,%s)
                        ON CONFLICT (workspace_id, step_digest, input_digest)
                        DO UPDATE SET reply=EXCLUDED.reply, used_at=now()""", (step_digest, input_digest, Jsonb(reply)))


def saved_employer_pages(page_key: str, days: int) -> tuple[dict, ...] | None:
    """The pages an employer search saved in the last `days` days, or None when there are none."""
    with db(control=True) as conn:
        row = conn.execute("""SELECT pages FROM rolewatch_index.employer_pages
                               WHERE page_key=%s AND saved_at > now() - make_interval(days => %s)""",
                           (page_key, days)).fetchone()
    return None if row is None else tuple(row["pages"])


def save_employer_pages(page_key: str, pages: tuple[dict, ...]) -> None:
    """Save the pages for every workspace. A later save replaces the earlier one."""
    with db(control=True) as conn:
        conn.execute("""INSERT INTO rolewatch_index.employer_pages (page_key, pages) VALUES (%s,%s)
                        ON CONFLICT (page_key) DO UPDATE SET pages=EXCLUDED.pages, saved_at=now()""",
                     (page_key, Jsonb(list(pages))))


@contextmanager
def bind_workspace(workspace_id: UUID):
    token = _workspace.set(workspace_id)
    try:
        yield
    finally:
        _workspace.reset(token)


def occupied_seats(conn) -> int:
    # Blocked workspaces release their seat so an admin can reclaim capacity from abuse.
    return conn.execute(
        "SELECT count(*) AS total FROM rolewatch_control.workspaces WHERE blocked_at IS NULL AND id<>%s",
        (INDEX_WORKSPACE_ID,),
    ).fetchone()["total"]


def _pilot_at_capacity(conn, cap: int | None) -> bool:
    return cap is not None and occupied_seats(conn) >= cap


PENDING_INVITE_REQUEST = """
    r.declined_at IS NULL
    AND NOT EXISTS (SELECT 1 FROM rolewatch_control.invitations i WHERE i.email=r.email)
    AND NOT EXISTS (SELECT 1 FROM rolewatch_control.workspaces w WHERE w.email=r.email)
"""


def _normalize_invite_email(email: str) -> str:
    email = email.strip().casefold()
    if (email.count("@") != 1 or not all(email.split("@")) or not email.isprintable()
            or any(char.isspace() for char in email)):
        raise ValueError("An email address is required")
    return email


def record_invite_request(email: str, source: str | None = None):
    email = _normalize_invite_email(email)
    if source not in {
        "bing", "chatgpt.com", "community", "google", "google_ads", "guide", "linkedin", "newsletter", "reddit",
    }:
        source = None
    with db(control=True) as conn:
        conn.execute("""
            INSERT INTO rolewatch_control.invite_requests AS saved (email, source, notification_due_at)
            SELECT %(email)s, %(source)s, CASE WHEN invitation.email IS NULL THEN now() END
            FROM (SELECT %(email)s AS email) AS request
            LEFT JOIN rolewatch_control.invitations AS invitation USING (email)
            WHERE invitation.accepted_by IS NULL AND NOT EXISTS (
                SELECT 1 FROM rolewatch_control.workspaces WHERE email=%(email)s
            )
            ON CONFLICT (email) DO UPDATE SET source=EXCLUDED.source
            WHERE saved.source IS NULL AND EXCLUDED.source IS NOT NULL
        """, {"email": email, "source": source})


def decline_invite_request(email: str) -> bool:
    email = _normalize_invite_email(email)
    with db(control=True) as conn:
        conn.execute(SCHEMA_LOCK)
        return bool(conn.execute("""
            UPDATE rolewatch_control.invite_requests r SET declined_at=COALESCE(r.declined_at, now())
            WHERE r.email=%s
              AND NOT EXISTS (SELECT 1 FROM rolewatch_control.invitations i WHERE i.email=r.email)
              AND NOT EXISTS (SELECT 1 FROM rolewatch_control.workspaces w WHERE w.email=r.email)
        """, (email,)).rowcount)


def cancel_workspace_invitation(email: str, approved_at: datetime | None) -> bool:
    email = _normalize_invite_email(email)
    with db(control=True) as conn:
        return bool(conn.execute("""
            DELETE FROM rolewatch_control.invitations
            WHERE email=%s AND accepted_by IS NULL AND approved_at IS NOT DISTINCT FROM %s
        """, (email, approved_at)).rowcount)


def allow_workspace_email(email: str) -> dict[str, str | UUID | datetime | None]:
    email = _normalize_invite_email(email)
    with db(control=True) as conn:
        conn.execute(SCHEMA_LOCK)
        if _schema_version(conn) != MIGRATIONS[-1][0]:
            raise RuntimeError("Rolewatch database needs an upgrade. Run python -m rolewatch.pilot migrate.")
        workspace = conn.execute("""SELECT id, blocked_at FROM rolewatch_control.workspaces
            WHERE email=%s ORDER BY joined_at DESC NULLS LAST, id LIMIT 1""", (email,)).fetchone()
        if workspace:
            if workspace["blocked_at"] is not None:
                return {"email": email, "status": "blocked", "workspace_id": workspace["id"]}
            return {"email": email, "status": "already_joined"}
        invitation = conn.execute("SELECT accepted_by, approved_at FROM rolewatch_control.invitations WHERE email=%s",
                                  (email,)).fetchone()
        if invitation is None:
            invitation = conn.execute("""
                INSERT INTO rolewatch_control.invitations(email, approved_at) VALUES (%s, clock_timestamp())
                RETURNING approved_at
            """, (email,)).fetchone()
        elif invitation["accepted_by"] is not None:
            return {"email": email, "status": "already_used"}
        status = "waiting_for_capacity" if _pilot_at_capacity(conn, open_signup_cap()) else "ready"
    return {"email": email, "status": status, "approved_at": invitation["approved_at"]}


def provision_workspace(auth_subject: str, email: str) -> tuple[UUID, bool]:
    """Create a pilot workspace for a verified account if admission is available."""
    if not auth_subject.strip():
        raise ValueError("An authenticated subject is required")
    with db(control=True) as conn:
        conn.execute(SCHEMA_LOCK)
        existing = conn.execute("SELECT id,blocked_at FROM rolewatch_control.workspaces WHERE auth_subject=%s",
                                (auth_subject,)).fetchone()
        if existing:
            if existing["blocked_at"] is not None:
                raise WorkspaceBlocked
            return existing["id"], False
        cap = open_signup_cap()
        if _pilot_at_capacity(conn, cap):
            raise SignupCapacityReached
        workspace_id = uuid4()
        conn.execute("""
            INSERT INTO rolewatch_control.workspaces (id, auth_subject, email, invite_source)
            VALUES (%(id)s, %(subject)s, %(email)s, (
                SELECT source FROM rolewatch_control.invite_requests WHERE email=%(email)s
            ))
        """, {"id": workspace_id, "subject": auth_subject, "email": email})
        invite = conn.execute("""UPDATE rolewatch_control.invitations SET accepted_by=%s
            WHERE email=%s AND accepted_by IS NULL RETURNING email""", (auth_subject, email)).fetchone()
        if invite_only_enabled() and not invite:
            raise WorkspaceNotFound("No invitation is available for this account")
        _initialize_workspace(conn, workspace_id)
        return workspace_id, True


def current_workspace_id() -> UUID | None:
    return _workspace.get()


def replay_workspace_id(workspace_id: UUID | None) -> UUID:
    with db(control=True) as conn:
        if workspace_id is not None:
            if conn.execute("SELECT 1 FROM rolewatch_control.workspaces WHERE id=%s", (workspace_id,)).fetchone():
                return workspace_id
            raise ValueError("Workspace not found")
        rows = conn.execute("SELECT id FROM rolewatch_control.workspaces WHERE id<>%s LIMIT 2",
                            (INDEX_WORKSPACE_ID,)).fetchall()
    if not rows:
        raise ValueError("No workspace exists")
    if len(rows) > 1:
        raise ValueError("Multiple workspaces exist. Select one with --workspace.")
    return rows[0]["id"]


def record_workspace_activity(workspace_id: UUID, email: str | None, locale: str | None = None):
    with db(control=True) as conn:
        conn.execute("""UPDATE rolewatch_control.workspaces
            SET last_activity_at=now(),email=COALESCE(%s,email),locale=COALESCE(%s,locale) WHERE id=%s""",
                     (email, locale, workspace_id))


def posting_id(posting: dict) -> str:
    return content_hash.digest(posting["key"])[:24]


def web_source_id(url):
    return "web:" + content_hash.digest(url)[:20]


def identity_keys(posting):
    """Strong opening aliases: the exact requisition and the normalized application link."""
    company = text_key(posting.get("company"))
    title = text_key(posting.get("title"))
    keys = set()
    kind = posting.get("key", "").partition(":")[0]
    for field in ("url", "application_url"):
        url = posting.get(field)
        # A feed ad's employer link can change to another requisition, so it joins the employer's posting only
        # through the publisher lookup (index_store._linked_opening), never as an alias that could merge two openings.
        if not url or field == "application_url" and kind in FEEDS:
            continue
        lead = ats_lead(url)
        try:
            parts = urlsplit(url)
            path = parts.path.rstrip("/")
            shortlink = workable_shortlink_path(parts)
            # Employer pages may link every opening to the same application form.
            if kind == "web" and field == "application_url" and not (lead or shortlink):
                continue
            uuid_path = path.removesuffix("/application").rstrip("/")
            uuid = re.search(r"/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", uuid_path, re.I)
            if uuid and company and title:
                keys.add("uuid:" + content_hash.digest([uuid.group(1).lower(), company, title]))
        except ValueError:
            continue
        if lead:
            keys.add(url_identity_key(url))
            continue
        try:
            host = parts.hostname or ""
            query = sorted((name, value) for name, value in parse_qsl(parts.query)
                           if not name.lower().startswith("utm_") and name.lower() not in ("ref", "source", "trk"))
        except ValueError:
            continue
        if parts.scheme == "https" and host and parts.path not in ("", "/"):
            # A prior sighting may retain either alias after the board stops returning the link.
            paths = (shortlink, shortlink + "/apply") if shortlink else (path,)
            keys.update("url:" + content_hash.digest([host, path, query, company, title]) for path in paths)
    return sorted(keys)



def review_fingerprint(posting):
    """Find equivalent ads for review while retaining each requisition."""
    lead = ats_lead(posting.get("url"))
    if not lead:
        return None
    board, _ = lead
    raw = posting["raw"] if isinstance(posting.get("raw"), dict) else {}
    description = " ".join((posting.get("description") or "").split())
    if len(description) < 180 or len(set(description.split())) < 25:
        return None
    body_key = content_hash.digest(description.casefold())
    title = re.findall(r"[\w+#]+", (posting.get("title") or "").casefold())
    company = text_key(posting.get("company"))
    if not company or not title:
        return None
    categories = raw["categories"] if isinstance(raw.get("categories"), dict) else {}
    options = board_facts(board["kind"], raw, posting).work_options.claims
    hiring_areas = sorted({content_hash.digest(claim.value.hiring_area) for claim in options if claim.value.hiring_area})
    terms_key = content_hash.digest([
        board["url"], company, title,
        raw.get("department") or categories.get("department"), raw.get("team") or categories.get("team"),
        (posting_employment(raw) or {}).get("types"), posting.get("salary"), posting.get("salary_cap"),
        hiring_areas,
    ])
    return f"{terms_key}:{body_key}"


def matching_repost(conn, posting, listed_urls):
    """Replace a missing exact ad only after a complete read of its board."""
    if listed_urls is None or not (fingerprint := review_fingerprint(posting)):
        return None
    board, _ = ats_lead(posting["url"])

    def location_terms(ad):
        _, workplace, evidence = posting_location(board["kind"], ad.get("raw") or {})
        location = ad.get("location") if evidence == "Not disclosed" else evidence
        return workplace, {place.strip() for place in (location or "").split("|")}

    location = location_terms(posting)
    rows = conn.execute("""SELECT id,status,url,posting->>'key' AS key,posting FROM jobs
        WHERE duplicate_of IS NULL AND lower(company)=lower(%s) AND lower(title)=lower(%s)
          AND md5(posting->>'description')=md5(%s)
        ORDER BY (status='Not applied yet'), (status <> ALL(%s)), id""",
        (posting["company"], posting["title"], posting["description"], list(APPLIED_STATUSES)))
    replacement = None
    for row in rows:
        ad = row["posting"]
        if (ad["description"] != posting["description"] or review_fingerprint(ad) != fingerprint
                or location_terms(ad) != location):
            continue
        if row["url"] in listed_urls:
            return None
        if replacement is None:
            replacement = row
    return replacement


def _publisher_domain(publisher, url):
    return registrable_domain(public_url((publisher or {}).get("homepage")) or public_url(url))


# A confirmed current posting or open link owns a workspace job after an index split.
INDEX_IDENTITY_CONFLICT = """
    EXISTS (
        SELECT FROM index_job_openings x JOIN rolewatch_index.openings o ON o.id=x.opening_id
        WHERE x.job_id=j.id AND o.state='open' AND o.id<>%(opening)s
    ) OR EXISTS (
        SELECT FROM rolewatch_index.posting_presence p JOIN rolewatch_index.openings o ON o.id=p.opening_id
        WHERE p.posting_key=j.posting->>'key' AND o.state='open' AND o.id<>%(opening)s
    )
"""


def resolve_job_identity(conn, keys, *, posting, web_id, redirect_sources, opening_id=None):
    rows = conn.execute(
        f"""SELECT id, status, url, posting->>'key' AS key, posting #> '{{raw,publisher}}' AS publisher
            FROM jobs j WHERE j.duplicate_of IS NULL AND (j.identity_keys && %(keys)s OR j.id=%(native)s)
              AND (%(opening)s::bigint IS NULL OR NOT ({INDEX_IDENTITY_CONFLICT}))""",
        {"keys": keys, "native": web_id, "opening": opening_id},
    ).fetchall() if keys or web_id else []
    if redirect_sources:
        rows.extend(conn.execute("""SELECT j.id, j.status, j.url, j.posting->>'key' AS key,
                   j.posting #> '{raw,publisher}' AS publisher
            FROM jobs j JOIN job_sources s ON s.job_id=j.id
            WHERE j.duplicate_of IS NULL AND s.source_id=ANY(%s)
              AND j.employer_key=%s""",
            (redirect_sources, posting_employer_key(posting))).fetchall())
    blocked_web_id = False
    if web_id and rows:
        publisher = (posting.get("raw") or {}).get("publisher")
        domain = _publisher_domain(publisher, posting["url"])
        shortlink = (workable_shortlink_path(url_parts(posting["url"]))
                     or workable_shortlink_path(url_parts(posting.get("application_url"))))
        eligible = []
        for row in rows:
            custom_web = row["publisher"] or (row["key"] or "").startswith("web:")
            if (row["url"] == posting["url"] or not custom_web or ats_lead(row["url"])
                    or (shortlink and shortlink == workable_shortlink_path(url_parts(row["url"])))
                    or (domain and domain == _publisher_domain(row["publisher"], row["url"]))
                    or web_source_id(row["url"]) in redirect_sources):
                eligible.append(row)
            elif row["id"] == web_id:
                blocked_web_id = True
        rows = eligible
    match = min(rows, key=lambda row: (row["status"] not in APPLIED_STATUSES,
                                      row["status"] == "Not applied yet", row["id"]), default=None)
    if match and match["status"] in APPLIED_STATUSES:
        copies = sorted({row["id"] for row in rows if row["status"] == "Not applied yet"})
        if copies:
            reconcile_inbox_copies(conn, match["id"], copies)
    return match, blocked_web_id


def remember_identities(conn, job_id, keys):
    conn.execute("""UPDATE jobs SET identity_keys=ARRAY(
        SELECT DISTINCT unnest(COALESCE(identity_keys,'{}') || %s::text[]))
        WHERE id=%s AND (identity_keys IS NULL OR NOT identity_keys @> %s::text[])""", (keys, job_id, keys))


def reconcile_inbox_copies(conn, applied_id, copy_ids):
    # Lock the jobs before checking for decisions that a concurrent request could have saved.
    statuses = {row["id"]: row["status"] for row in conn.execute(
        "SELECT id,status FROM jobs WHERE id=ANY(%s) ORDER BY id FOR UPDATE", ([applied_id, *copy_ids],),
    )}
    if statuses.get(applied_id) not in APPLIED_STATUSES:
        return
    copies = conn.execute("""UPDATE jobs j SET duplicate_of=%s
        WHERE j.id=ANY(%s) AND j.duplicate_of IS NULL AND j.status='Not applied yet'
          AND j.next_action IS NULL AND j.restore_override IS NULL
          AND NOT EXISTS (SELECT FROM application_events e WHERE e.job_id=j.id)
          AND NOT EXISTS (SELECT FROM decision_feedback d WHERE d.job_id=j.id)
          AND NOT EXISTS (SELECT FROM assessments a WHERE a.job_id=j.id AND a.review IS NOT NULL)
        RETURNING j.id,j.identity_keys""", (applied_id, copy_ids)).fetchall()
    if not copies:
        return
    ids = [row["id"] for row in copies]
    remember_identities(conn, applied_id, sorted({key for row in copies for key in row["identity_keys"] or ()}))
    conn.execute("""INSERT INTO job_sources (job_id,source_id,last_seen_at,on_board,last_check_present)
        SELECT %s, source_id, max(last_seen_at), bool_or(on_board), bool_or(last_check_present)
        FROM job_sources WHERE job_id=ANY(%s) GROUP BY source_id
        ON CONFLICT (workspace_id,job_id,source_id) DO UPDATE SET
            last_seen_at=GREATEST(job_sources.last_seen_at, excluded.last_seen_at),
            on_board=job_sources.on_board OR excluded.on_board,
            last_check_present=job_sources.last_check_present OR excluded.last_check_present""", (applied_id, ids))


# An account the person has not used for this long is matched again only once they come back. The local workspace
# records no activity and is always matched.
MATCH_ACTIVE_DAYS = 14


def refresh_due_workspaces(conn, refreshed_at):
    """The accounts no search covers since the index refresh at `refreshed_at`: active, with a search
    brief, and without a search queued or started since. Needs control access."""
    rows = conn.execute("""
        SELECT p.workspace_id,p.data->'criteria' AS criteria
        FROM profile p JOIN rolewatch_control.workspaces w ON w.id=p.workspace_id
        WHERE w.blocked_at IS NULL AND w.id<>%(index)s
          AND (w.last_activity_at IS NULL OR w.last_activity_at>now()-make_interval(days=>%(active)s))
          AND NOT EXISTS (SELECT FROM runs r WHERE r.workspace_id=p.workspace_id AND r.kind='search'
                          AND (COALESCE(r.scheduled_for,r.created_at)>=%(refreshed)s
                               OR (r.state='queued' AND r.collection_started_at IS NULL)))
        ORDER BY p.workspace_id
    """, {"index": INDEX_WORKSPACE_ID, "active": MATCH_ACTIVE_DAYS, "refreshed": refreshed_at}).fetchall()
    return [row["workspace_id"] for row in rows
            if not search_setup_error(criteria_from({"criteria": row["criteria"] or {}}))]


def saved_criteria(conn):
    saved = conn.execute("SELECT data->'criteria' AS criteria FROM profile").fetchone()["criteria"]
    return criteria_from({"criteria": saved or {}})


# The saved profile without the keys that only the app uses.
PROFILE_DATA = "SELECT data - 'onboarding_hidden' AS data FROM profile"


def profile_data(conn, *, lock=False) -> dict:
    return conn.execute(PROFILE_DATA + (" FOR UPDATE" if lock else "")).fetchone()["data"]


USEFUL_FINISHED_SEARCH = """r.finished_at IS NOT NULL
    AND (r.state='complete' OR (r.state='partial' AND EXISTS (
        SELECT FROM run_steps s WHERE (s.workspace_id,s.run_id)=(r.workspace_id,r.id) AND s.state IN ('ok','partial')
            -- Runs from before the index kept planner steps that may never have searched.
            AND (NOT starts_with(s.step_id, 'agent:') OR (starts_with(s.step_id, 'agent:step:') AND s.search_count>0))
    )))"""
COMPLETED_SEARCH = f"EXISTS (SELECT FROM runs r WHERE r.kind='search' AND {USEFUL_FINISHED_SEARCH})"


def inbox_onboarding(conn):
    status = conn.execute(f"""
        SELECT COALESCE(data->'criteria', '{{}}') AS criteria,
               COALESCE(jsonb_array_length(data->'facts') > 0, false) AS has_evidence,
               {COMPLETED_SEARCH} AS search_completed, data @> '{{"onboarding_hidden":true}}' AS hidden
        FROM profile
    """).fetchone()
    status["brief_saved"] = search_setup_error(criteria_from({"criteria": status.pop("criteria")})) is None
    if status["brief_saved"] and status["has_evidence"] and status["search_completed"]:
        status["hidden"] = True
    return status


def profile_within_limit(data: dict) -> bool:
    return len(json.dumps(data, ensure_ascii=False).encode()) <= MAX_PROFILE_BYTES


def save_profile(conn, data: dict):
    if not profile_within_limit(data):
        raise ProfileTooLarge("Your profile is too large to save. Remove some experience or skill entries and try again.")
    # Keep dismissal, and remember completion if the user later removes their last profile fact.
    conn.execute(f"""
        UPDATE profile SET data=%s || CASE
            WHEN data @> '{{"onboarding_hidden":true}}'
              OR (NOT %s AND data ? 'criteria' AND jsonb_array_length(data->'facts') > 0 AND {COMPLETED_SEARCH})
            THEN '{{"onboarding_hidden":true}}'::jsonb
            ELSE '{{}}'::jsonb
        END
    """, (Jsonb(data), bool(data.get("facts"))))


def add_source(conn, name: str, kind: str, url: str) -> dict:
    """Watch a board. Adding its canonical URL again can rename or reactivate it."""
    url = validate_source(kind, url)
    return conn.execute(
        """INSERT INTO sources(id,name,kind,url) VALUES (%s,%s,%s,%s)
           ON CONFLICT (workspace_id,url) DO UPDATE SET name=excluded.name,watched=true RETURNING id,name,kind,url""",
        (content_hash.digest(url)[:20], name, kind, url),
    ).fetchone()


def remove_watched_board(conn, board_id):
    removed = conn.execute("UPDATE sources SET watched=false WHERE id=%s RETURNING id", (board_id,)).fetchone()
    if removed:
        conn.execute("""UPDATE job_sources SET on_board=false,last_check_present=true
                        WHERE source_id=%s AND on_board""", (board_id,))


def employer_suppression(conn, posting: dict) -> str | None:
    job_id = posting_id(posting)
    existing = conn.execute("SELECT status FROM jobs WHERE id=%s", (job_id,)).fetchone()
    # Refresh native applications without rescreening. History imports keep their original data.
    if existing and existing["status"] != "Not applied yet":
        return "tracked"
    return "excluded" if employer_blocked(conn, [posting_employer_key(posting)]) else None


def posting_employer_key(posting: dict) -> str:
    """The registry key of a posting's employer: the one an index posting carries, whatever name it shows."""
    return posting.get("employer_key") or employer_key(posting.get("company"))


def employer_keys(conn, name: str) -> list[str]:
    """The registry keys a typed or shown employer name stands for: its own key, and the key of each employer the
    registry shows by that name, such as a board's own name for its employer."""
    return sorted({employer_key(name), *(row["key"] for row in conn.execute(
        "SELECT key FROM rolewatch_index.employers WHERE lower(name)=lower(%s)", (name,)))} - {""})


def employer_blocked(conn, keys: list[str]) -> bool:
    return bool(conn.execute("SELECT 1 FROM employer_exclusions WHERE key=ANY(%s)", (keys,)).fetchone())


def _schema_version(conn) -> int:
    if not conn.execute(
        "SELECT to_regclass('rolewatch_control.schema_migrations') AS ledger"
    ).fetchone()["ledger"]:
        return 0
    return conn.execute(
        "SELECT COALESCE(max(version), 0) AS version FROM rolewatch_control.schema_migrations"
    ).fetchone()["version"]


def _check_workspace_mode(conn, *, local: bool) -> bool:
    row = conn.execute("""
        SELECT EXISTS (SELECT FROM rolewatch_control.workspaces WHERE id=%(local_id)s) AS has_local,
               EXISTS (SELECT FROM rolewatch_control.workspaces WHERE id NOT IN (%(local_id)s,%(index_id)s)) AS has_hosted
    """, {"local_id": LOCAL_WORKSPACE_ID, "index_id": INDEX_WORKSPACE_ID}).fetchone()
    if local and row["has_hosted"]:
        raise RuntimeError("Use a separate database for local Rolewatch. This database contains WorkOS workspaces.")
    if not local and row["has_local"]:
        raise RuntimeError("Use a separate database for WorkOS. This database contains the local workspace.")
    return row["has_local"]


def require_database_schema(*, local: bool, wait_seconds: float = 0):
    """Refuse to start on a different schema. With wait_seconds, a database that is only behind (the release's
    migration is still running as the API's pre-deploy command) is polled until it catches up."""
    deadline = monotonic() + wait_seconds
    while True:
        with db(control=True) as conn:
            version = _schema_version(conn)
            if version == MIGRATIONS[-1][0]:
                has_local = _check_workspace_mode(conn, local=local)
                if local and not has_local:
                    raise RuntimeError("Local workspace is missing. Run python -m rolewatch.pilot migrate.")
                return
        if version > MIGRATIONS[-1][0] or monotonic() >= deadline:
            raise RuntimeError("Rolewatch database needs an upgrade. Run python -m rolewatch.pilot migrate.")
        sleep(SCHEMA_POLL_SECONDS)


def migrate(*, provision_local: bool = False) -> int:
    with db(control=True) as conn:
        conn.execute("SET LOCAL lock_timeout = '5s'")
        conn.execute("SET LOCAL statement_timeout = '60s'")
        conn.execute(SCHEMA_LOCK)
        version = _schema_version(conn)
        if version > MIGRATIONS[-1][0]:
            raise RuntimeError("Rolewatch database schema requires a newer Rolewatch release.")
        applied = 0
        for number, migration in MIGRATIONS:
            if number > version:
                migration(conn, version)
                conn.execute("INSERT INTO rolewatch_control.schema_migrations (version) VALUES (%s)", (number,))
                applied += 1
                version = number
        has_local = _check_workspace_mode(conn, local=provision_local)
        if provision_local and not has_local:
            conn.execute("INSERT INTO rolewatch_control.workspaces (id, auth_subject) VALUES (%s, %s)",
                         (LOCAL_WORKSPACE_ID, LOCAL_SUBJECT))
            _initialize_workspace(conn, LOCAL_WORKSPACE_ID)
        return applied


def _initialize_workspace(conn, workspace_id: UUID):
    conn.execute("INSERT INTO profile(workspace_id,data) VALUES (%s,%s)",
                 (workspace_id, Jsonb({"facts": [], "languages": []})))
    conn.execute("INSERT INTO inbox_revision(workspace_id) VALUES (%s)", (workspace_id,))


def enqueue_run(conn, kind: str, *, created_at: datetime | None = None):
    run_id = uuid4()
    conn.execute("""INSERT INTO runs(id,kind,created_at) VALUES (%s,%s,COALESCE(%s,now()))""",
                 (run_id, kind, created_at))
    return run_id


def workspace_blocked(conn, *, lock=False) -> bool:
    return conn.execute("SELECT blocked_at FROM rolewatch_control.workspaces WHERE id=%s" +
                        (" FOR KEY SHARE" if lock else ""), (current_workspace_id(),)).fetchone()["blocked_at"] is not None


def check_run_cancelled(conn, run_id, *, lock=False):
    check_worker_stopping()
    claim_id = _run_claim.get()
    if claim_id is not None and workspace_blocked(conn, lock=lock):
        raise WorkspaceBlocked
    # A key share lock makes cancellation and recovery, which lock the row for update, wait for this transaction,
    # while the heartbeat can still renew the lease of a run whose batch outlasts it.
    row = "SELECT state,claim_id,lease_expires_at FROM runs WHERE id=%s" + (" FOR KEY SHARE" if lock else "")
    run = conn.execute(f"""SELECT state,claim_id,lease_expires_at>clock_timestamp() AS lease_valid
                          FROM ({row}) r""", (run_id,)).fetchone()
    if claim_id is not None:
        if not run or run["state"] != "running" or run["claim_id"] != claim_id or not run["lease_valid"]:
            raise CancelledError
    elif run and run["state"] == "cancelled":
        raise CancelledError


ASSESSMENT_POSTING_METADATA = {index_version.INDEX_BOARD_VERSION}


def screening_content(posting: dict, employer: str | None = None) -> dict:
    """The posting content a saved assessment answered. The employer counts by its registry key, which an assessment
    saves beside its input: the registry's better name for an employer, as `LinkedIn Job Wrapping` for
    `artefactlinkedin`, is no new content. Inputs saved before the key fall back to their company's key."""
    content = {key: value for key, value in posting.items()
               if key not in ASSESSMENT_POSTING_METADATA | {"countries", "url", "application_url"}}
    if "company" in content:
        content["company"] = employer or employer_key(content["company"])
    for key in ("location", "location_evidence"):
        if key in content:
            content[key] = sorted({text.strip() for text in content[key].split("|") if text.strip()})
    return content


def screening_profile(profile: dict) -> dict:
    criteria = criteria_from(profile)
    # Retain the null slot in the hash material used by existing assessments.
    criteria["salary_target"] = None
    # Keep code-only screening settings in the snapshot and assessment version.
    for field in ("pay_period", "preferred_employers", "target_levels"):
        del criteria[field]
    for field in ("titles", "skills", "avoid", "avoid_required_duties", "authorized", "employer_locations", "excluded_posting_languages", "employment_types",
                  "work_arrangements"):
        criteria[field] = sorted(criteria[field], key=str.casefold)
    saved = {key: value for key, value in profile.items() if key != "resume"}
    return {**saved, "criteria": criteria}


def normalize_saved_assessment_pay(profile):
    criteria = profile.get("criteria")
    if criteria is None or ("salary_target" in criteria and criteria["salary_target"] is None):
        return profile
    return {**profile, "criteria": {**criteria, "salary_target": None}}


def record_run_posting(conn, run_id, job_id: str, disposition: str):
    # A second sighting on another source must not overwrite an assessment queued by this run.
    # Rediscovering an assessment still queued in an earlier run is not a reused result.
    conn.execute(
        """INSERT INTO run_postings (run_id, job_id, disposition)
           SELECT %(run_id)s, %(job_id)s, %(disposition)s
           WHERE %(disposition)s <> 'reused' OR EXISTS (
               SELECT FROM jobs j
               JOIN assessments a ON a.version = j.current_version
               WHERE j.id = %(job_id)s AND a.state IN ('complete', 'review')
           )
           ON CONFLICT (workspace_id,run_id, job_id) DO UPDATE SET disposition = excluded.disposition
           WHERE run_postings.disposition = 'reused' AND excluded.disposition <> 'reused'""",
        {"run_id": run_id, "job_id": job_id, "disposition": disposition},
    )


def assessment_version(posting, profile, policy):
    material = {key: value for key, value in posting.items() if key not in ASSESSMENT_POSTING_METADATA}
    return content_hash.digest([material, profile, policy, "model", RESULT_SALT])


def queue_assessment(conn, version, job_id, run_id, envelope):
    """Queue the assessment with references to the saved profile and any index board facts."""
    posting = envelope["posting"]
    if index_version.INDEX_BOARD_VERSION in posting:
        envelope = {**envelope, "posting": {key: value for key, value in posting.items() if key != "board_facts"}}
    profile_digest = PROFILE_DIGEST.format("%(profile)s::jsonb")
    return conn.execute(
        f"""WITH profile AS (
               INSERT INTO screening_profiles(digest,profile) VALUES ({profile_digest},%(profile)s) ON CONFLICT DO NOTHING
           )
           INSERT INTO assessments(version,job_id,run_id,input)
           VALUES (%(version)s,%(job_id)s,%(run_id)s,%(envelope)s::jsonb || jsonb_build_object('profile_digest',{profile_digest}))
           ON CONFLICT (workspace_id,version) DO UPDATE SET state='queued',attempts=0,error=NULL,retry_at=NULL,run_id=excluded.run_id,
               input=COALESCE(assessments.input,excluded.input)
           WHERE assessments.state=ANY(%(retryable)s) RETURNING version""",
        {"version": version, "job_id": job_id, "run_id": run_id, "profile": Jsonb(envelope["profile"]),
         "envelope": Jsonb({key: value for key, value in envelope.items() if key != "profile"}),
         "retryable": list(RETRYABLE_ASSESSMENT_STATES)},
    ).fetchone() is not None


def profile_independent_exclusion(result):
    if not result or result.get("outcome") != "excluded" or result.get("reviewed_by_user"):
        return False
    if "exclusion_basis" in result:
        return result["exclusion_basis"] == "criteria"
    # Older results can still establish the basis from their evidence.
    evidence = result.get("evidence") or []
    return bool(evidence) and (
        (result.get("primary_work") == "other" and not any(item.get("fact_ids") for item in evidence))
        or result.get("screening_stage") == "eligibility"
        or result.get("pay_fit") == "below_minimum"
        or (result.get("location_scope") == "excluded" and evidence == [result.get("remote_evidence")])
        or evidence == [result.get("employer_evidence")]
    )


def board_kind(posting, lead):
    return lead[0]["kind"] if lead else posting["key"].split(":", 1)[0]


def posting_board_facts(kind, raw, posting):
    """The facts the board's own fields state, read once when the posting is versioned."""
    return board_facts(kind, raw, posting).model_dump(mode="json")


def with_board_facts(posting, job=None, reread=False, *, conn=None):
    """Load an index posting's facts or read the board payload for a workspace posting."""
    if index_version.INDEX_BOARD_VERSION in posting:
        board = posting.get("board_facts")
        if board is None or reread:
            # The posting's key finds the version's row by primary key, and a version moved to another opening by a
            # merge is found by its current reader's facts. A snapshot queued without a version, or whose version is
            # gone, reads the version the key now shows. A key that finds nothing retries until the refresh reaches it.
            row = conn.execute(f"""
                SELECT * FROM (
                    SELECT {index_version.BOARD_FACTS_COLUMNS}, 0 AS rank FROM rolewatch_index.posting_presence p
                    JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,%(version)s)
                    WHERE p.posting_key=%(key)s
                    UNION ALL
                    SELECT {index_version.BOARD_FACTS_COLUMNS}, 1 FROM rolewatch_index.posting_versions v
                    WHERE v.board_facts_revision=%(board_revision)s AND v.version=%(version)s
                    UNION ALL
                    SELECT {index_version.BOARD_FACTS_COLUMNS}, 2 FROM rolewatch_index.posting_presence p
                    JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
                    WHERE p.posting_key=%(key)s) found
                ORDER BY rank LIMIT 1""", {"version": posting[index_version.INDEX_BOARD_VERSION], "key": posting["key"],
                                           "board_revision": index_version.BOARD_FACTS_REVISION}).fetchone()
            if row is None:
                raise LookupError(f"Index version {posting[index_version.INDEX_BOARD_VERSION]} of {posting['key']} not found")
            board = index_version.board_facts_of(row)
        return {**posting, "board_facts": PostingFacts.model_validate(board).model_dump(mode="json")}
    if job is None or ("board_facts" in posting and not (reread and job.get("raw"))):
        return posting
    kind = board_kind(job, ats_lead(job.get("url", "")))
    return {**posting, "board_facts": posting_board_facts(kind, job.get("raw") or {}, posting)}


def normalize_screening_posting(posting):
    kind = board_kind(posting, ats_lead(posting.get("url", "")))
    _, workplace, evidence = posting_location(kind, posting.get("raw") or {})
    return {**posting, "workplace": workplace or posting.get("workplace"),
            "description": (posting.get("description") or "")[:MAX_POSTING_DESCRIPTION_CHARS],
            "location_evidence": evidence if evidence != "Not disclosed" else
            (posting.get("location_evidence") or posting.get("location") or evidence)}


def screening_posting(posting, *, conn=None):
    # Raw ATS representations include display markup and volatile fetch metadata. The employer key only finds the job's
    # employer, which its company already names.
    material = {key: value for key, value in posting.items() if key not in ("raw", "employer_key")}
    return with_board_facts(material, posting, conn=conn)


def screening_envelope(posting, profile, *, conn=None):
    return {"posting": screening_posting(posting, conn=conn), "profile": screening_profile(profile), "policy": POLICY}


def returning_assessment_version(conn, job_id, current_version, previous_version, posting, profile):
    # A restored result can predate the retirement of the pay target, including work an older worker
    # carried forward to the current policy. Reuse it under its original version when the posting returns.
    candidates = conn.execute("""SELECT a.version,a.input->'posting' AS posting,p.profile FROM assessments a
                                 JOIN screening_profiles p
                                   ON (p.workspace_id,p.digest)=(a.workspace_id,a.input->>'profile_digest')
                                 WHERE a.job_id=%s AND a.version IS DISTINCT FROM %s AND a.state='complete'
                                   AND a.input->>'policy'=%s AND a.input->'posting'=%s
                                   AND p.profile#>>'{criteria,salary_target}' IS NOT NULL
                                   AND jsonb_set(p.profile,'{criteria,salary_target}','null')=%s
                                 ORDER BY (a.version=%s) DESC,(a.review IS NOT NULL) DESC,a.version""",
                              (job_id, current_version, POLICY, Jsonb(posting), Jsonb(profile), previous_version))
    for candidate in candidates:
        if assessment_version(candidate["posting"], candidate["profile"], POLICY) == candidate["version"]:
            return candidate["version"]
    return None


def version_posting(conn, posting: dict, profile: dict, run_id, *, reuse=True) -> bool:  # noqa: C901
    """Insert one assessment per material version and profile/policy context. With `reuse` off, a result saved under
    an earlier policy is screened again instead of carried over; it stays in effect until the new one finishes."""
    posting = normalize_screening_posting(posting)
    board = posting.pop("board_facts", None)
    raw = posting.get("raw") or {}
    lead = ats_lead(posting.get("url", ""))
    kind = board_kind(posting, lead)
    job_id = posting_id(posting)
    current = conn.execute("""SELECT current_version,status,url,posting->>'application_url' AS application_url,
                                     posting->'raw'->'pay_input_ranges' AS pay_input_ranges, posting->>'salary' AS salary,
                                     posting#>>'{raw,updated_at}' AS revision,
                                     (posting->'raw') ? 'pay_input_ranges' AS pay_checked,
                                     review_fingerprint,previous_assessment_version
                              FROM jobs WHERE id=%s FOR UPDATE""", (job_id,)).fetchone()
    previous_lead = ats_lead(current["url"]) if current and lead else None
    if (kind == "greenhouse" and lead and previous_lead == lead
            and current["pay_checked"] and "pay_input_ranges" not in raw
            and raw.get("updated_at") and raw["updated_at"] == current["revision"]):
        posting = with_greenhouse_pay(posting, current["pay_input_ranges"],
                                      salary=current["salary"] or posting["salary"])
        raw = posting["raw"]
    fingerprint = review_fingerprint(posting)
    if current and current["status"] != "Not applied yet":
        conn.execute("""UPDATE jobs SET title=%s,company=%s,employer_key=%s,url=%s,posting=%s,review_fingerprint=%s
                      WHERE id=%s AND (posting IS DISTINCT FROM %s OR review_fingerprint IS DISTINCT FROM %s)
                        AND NOT (posting @> '{"tracker_import":true}')""",
                     (posting["title"], posting["company"], posting_employer_key(posting), posting["url"],
                      Jsonb(posting), fingerprint, job_id, Jsonb(posting), fingerprint))
        return False
    envelope = screening_envelope(posting if board is None else {**posting, "board_facts": board}, profile, conn=conn)
    material, profile = envelope["posting"], envelope["profile"]
    version = assessment_version(material, profile, POLICY)
    if fingerprint:
        envelope["review_fingerprint"] = fingerprint
    envelope["employer_key"] = posting_employer_key(posting)
    if current and current["current_version"] == version:
        links = {"url": posting["url"], "application_url": posting.get("application_url")}
        updates = {key: value for key, value in links.items() if current[key] != value}
        if (kind == "greenhouse" and "pay_input_ranges" in raw
                and (not current["pay_checked"] or current["revision"] != raw.get("updated_at"))):
            updates["raw"] = raw
        if current["review_fingerprint"] != fingerprint and "raw" in posting:
            updates["raw"] = raw
        if updates or current["review_fingerprint"] != fingerprint:
            conn.execute("UPDATE jobs SET url=%s,posting=posting || %s,review_fingerprint=%s WHERE id=%s",
                         (posting["url"], Jsonb(updates), fingerprint, job_id))
        existing = conn.execute("SELECT state FROM assessments WHERE version=%s", (version,)).fetchone()
        if existing:
            retry = existing["state"] in RETRYABLE_ASSESSMENT_STATES and queue_assessment(conn, version, job_id, run_id, envelope)
            record_run_posting(conn, run_id, job_id, "updated" if retry else "reused")
            return retry
    if current:
        current_version = current["current_version"]
        previous_version = current["previous_assessment_version"]
        previous = conn.execute(f"""SELECT version,{SCREENING_INPUT} AS input,state,result FROM assessments a
                                    WHERE job_id=%s AND version IN (%s,%s)
                                    AND (input->>'policy'=%s OR review IS NOT NULL)
                                    AND state IN ('queued','running','complete','review')
                                    ORDER BY (version=%s) DESC LIMIT 1""",
                                (job_id, current_version, previous_version, POLICY, current_version)).fetchone()
        if previous:
            old_posting, old_profile = previous["input"]["posting"], previous["input"]["profile"]
            try:
                old_posting = with_board_facts(old_posting, conn=conn)
            except LookupError:  # The index no longer holds the version needed to rebuild the context.
                old_posting = None
            previous_policy = previous["input"].get("policy")
            if old_posting is not None and assessment_version(old_posting, old_profile, previous_policy) == previous["version"]:
                previous_result = previous["result"] or {}
                conflict = (previous["input"].get("preference_conflict") if previous["state"] in ("queued", "running")
                            else previous_result.get("preference_conflict"))
                if (conflict and previous_policy == POLICY and not previous_result.get("reviewed_by_user")
                        and old_posting.get("description") == material.get("description")):
                    envelope["preference_conflict"] = conflict
                old_profile = normalize_saved_assessment_pay(old_profile)
                reusable = old_profile == profile or (
                    previous_policy == POLICY and old_profile.get("criteria") == profile["criteria"]
                    and previous["state"] == "complete" and profile_independent_exclusion(previous["result"])
                )
                if (reuse and previous["version"] == current_version and reusable
                        and screening_content(old_posting, previous["input"].get("employer_key"))
                        == screening_content(material, envelope["employer_key"])):
                    conn.execute("""UPDATE jobs SET company=%s,url=%s,posting=%s,review_fingerprint=%s
                                    WHERE id=%s AND (posting IS DISTINCT FROM %s OR review_fingerprint IS DISTINCT FROM %s)""",
                                 (posting["company"], posting["url"], Jsonb(posting), fingerprint, job_id, Jsonb(posting),
                                  fingerprint))
                    record_run_posting(conn, run_id, job_id, "reused")
                    return False
        # Indexed assessment inputs save a board version reference instead of the full posting.
        if index_version.INDEX_BOARD_VERSION not in material:
            version = returning_assessment_version(conn, job_id, current_version, previous_version, material, profile) or version
    conn.execute(
        """INSERT INTO jobs(id,title,company,employer_key,url,current_version,posting,review_fingerprint)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (workspace_id,id) DO UPDATE SET title=excluded.title,company=excluded.company,
           employer_key=excluded.employer_key,
           url=excluded.url,current_version=excluded.current_version,posting=excluded.posting,
           review_fingerprint=excluded.review_fingerprint,
           previous_assessment_version=COALESCE((
               SELECT a.version FROM assessments a WHERE a.version=jobs.current_version
                 AND a.result IS NOT NULL AND (
                     a.state='complete' OR (jobs.previous_assessment_version IS NULL
                         AND (a.state='review' OR a.result->>'review_question' IS NOT NULL))
                 )
           ), jobs.previous_assessment_version)""",
        (job_id, posting["title"], posting["company"], posting_employer_key(posting), posting["url"], version,
         Jsonb(posting), fingerprint),
    )
    inserted = queue_assessment(conn, version, job_id, run_id, envelope)
    disposition = ("updated" if current else "new") if inserted else "reused"
    record_run_posting(conn, run_id, job_id, disposition)
    return inserted


def ingest_posting(conn, posting, profile, run_id, *, listed_urls=None, allow_new=True, redirect_sources=(), aliases=(), opening_id=None):
    """Resolve a job once for both discovery and watched boards before queuing screening."""
    native = posting_id(posting)
    suppression = employer_suppression(conn, posting)
    if suppression == "excluded":
        return None, False, suppression
    keys = sorted(set(aliases) if opening_id is not None else set(identity_keys(posting)).union(aliases))
    web_id = native if posting["key"].startswith("web:") else None
    if keys or redirect_sources or web_id:
        # Serialize identity resolution within the bound workspace.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_setting('rolewatch.workspace_id'), %s))",
                     (JOB_IDENTITY_LOCK,))
    match, blocked_web_id = resolve_job_identity(conn, keys, posting=posting, web_id=web_id,
                                                 redirect_sources=redirect_sources, opening_id=opening_id)
    if blocked_web_id and not match:
        # The original URL still owns the row's key after a move.
        return None, False, "unverified"
    if web_id and match and match["publisher"] and match["url"] == posting["url"]:
        raw = posting.get("raw") or {}
        if _publisher_domain(raw.get("publisher"), posting["url"]) != _publisher_domain(match["publisher"], match["url"]):
            posting = {**posting, "raw": {**raw, "publisher": match["publisher"]}}
    repost = matching_repost(conn, posting, listed_urls) if not match else None
    if repost and repost["id"] != native:
        if repost["status"] != "Not applied yet":
            if repost["status"] in APPLICATION_STAGES:
                remember_identities(conn, repost["id"], keys)
            return repost["id"], False, "tracked"
        queued = version_posting(conn, {**posting, "key": repost["key"]}, profile, run_id)
        return repost["id"], queued, "verified"
    # A web sighting must not replace a still-active native board representation,
    # including when the canonical ID was originally created from the web page.
    active_board = match and web_id and conn.execute(
        "SELECT 1 FROM job_sources WHERE job_id=%s AND on_board AND source_id NOT LIKE 'web:%%' LIMIT 1",
        (match["id"],)).fetchone()
    if match and (active_board or match["id"] != native):
        job_id = match["id"]
        remember_identities(conn, job_id, keys)
        if match["status"] != "Not applied yet":
            return job_id, False, "tracked"
        if active_board:
            record_run_posting(conn, run_id, job_id, "reused")
            return job_id, False, "verified"
        queued = version_posting(conn, {**posting, "key": match["key"]}, profile, run_id)
        return job_id, queued, "verified"
    if opening_id is not None and not match and conn.execute(
            f"SELECT 1 FROM jobs j WHERE j.id=%(native)s AND ({INDEX_IDENTITY_CONFLICT})",
            {"native": native, "opening": opening_id}).fetchone():
        return None, False, "unverified"
    if not allow_new and not match and not conn.execute("SELECT 1 FROM jobs WHERE id=%s", (native,)).fetchone():
        return None, False, "title_filtered"
    conn.execute("UPDATE jobs SET duplicate_of=NULL WHERE id=%s AND duplicate_of IS NOT NULL", (native,))
    queued = version_posting(conn, posting, profile, run_id)
    remember_identities(conn, native, keys)
    return native, queued, suppression or "verified"


_USE_CURRENT_STAGE = object()


def record_status(conn, job_id: str, status: str, *, closed_at_stage=_USE_CURRENT_STAGE) -> int | None:
    """Set a job's application status and return the ID of any new event."""
    old = conn.execute("SELECT status FROM jobs WHERE id=%s FOR UPDATE", (job_id,)).fetchone()
    if old is None:
        return None
    previous_status = old["status"]
    previous_stage = None
    if status in CLOSED_APPLICATION_STATUSES:
        if previous_status in APPLICATION_STAGES:
            previous_stage = previous_status
        elif previous_status in CLOSED_APPLICATION_STATUSES:
            previous_event = conn.execute("""SELECT closed_at_stage FROM application_events
                WHERE job_id=%s AND status=%s ORDER BY id DESC LIMIT 1""", (job_id, previous_status)).fetchone()
            previous_stage = previous_event["closed_at_stage"] if previous_event else None
        if closed_at_stage is _USE_CURRENT_STAGE:
            closed_at_stage = previous_stage
    else:
        closed_at_stage = None
    if previous_status == status and previous_stage == closed_at_stage:
        return None
    if previous_status != status and status == "Not applied yet":
        conn.execute("""UPDATE jobs SET status=%s, posting_clicked_at=NULL,
                        application_prompt_dismissed=false WHERE id=%s""", (status, job_id))
    elif previous_status != status:
        conn.execute("UPDATE jobs SET status=%s WHERE id=%s", (status, job_id))
    return conn.execute(
        "INSERT INTO application_events(job_id,status,closed_at_stage) VALUES (%s,%s,%s) RETURNING id",
        (job_id, status, closed_at_stage),
    ).fetchone()["id"]


def lock_board_for_write(conn, run_id, board_id, *, allow_unregistered=False):
    """Serialize board writes with run cancellation and board removal."""
    check_run_cancelled(conn, run_id, lock=True)
    board = conn.execute("SELECT watched FROM sources WHERE id=%s FOR UPDATE", (board_id,)).fetchone()
    return allow_unregistered if board is None else board["watched"]


def record_presence(conn, source_id: str, job_ids: list[str]):
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO job_sources(job_id,source_id,last_check_present) VALUES (%s,%s,true)
               ON CONFLICT (workspace_id,job_id,source_id) DO UPDATE SET on_board=true,last_seen_at=now(),last_check_present=true""",
            [(job_id, source_id) for job_id in job_ids],
        )


def record_absences(conn, source_id: str, seen_ids: list[str] | None = None) -> int:
    """Close source links absent from a verified listing, without rewriting sightings."""
    return conn.execute(
        """UPDATE job_sources SET on_board=false,last_check_present=false
           WHERE source_id=%s AND (on_board OR last_check_present IS DISTINCT FROM false)
             AND NOT (job_id = ANY(%s))""",
        (source_id, seen_ids or []),
    ).rowcount


def record_requisition_absences(conn, board, missing):
    """Close the links of jobs whose requisitions a partial read confirmed closed.

    An application also known by another requisition on this board keeps its link until that one is confirmed closed
    too: a partial read says nothing about the requisitions it did not reach."""
    keys = [posting_key(board["kind"], board["url"], req) for req in missing]
    ats_keys = [ats_identity_key(key) for key in keys]
    rows = conn.execute("""SELECT j.id,j.url,(j.id=ANY(%(ids)s) OR j.identity_keys && %(keys)s) AS linked
        FROM job_sources s JOIN jobs j ON j.id=s.job_id
        WHERE s.source_id=%(source_id)s AND j.duplicate_of IS NULL
          AND (s.on_board OR s.last_check_present IS DISTINCT FROM false)
          AND NOT (j.status=ANY(%(tracked)s) AND EXISTS (SELECT FROM unnest(j.identity_keys) k
                   WHERE starts_with(k, %(board_key)s) AND k<>ALL(%(keys)s)))""",
        {"ids": [posting_id({"key": key}) for key in keys], "keys": ats_keys,
         "source_id": board["id"], "tracked": list(APPLICATION_STAGES),
         "board_key": ats_identity_key(posting_key(board["kind"], board["url"], ""))})
    absent = []
    for job in rows:
        # The current link wins when a live repost replaced the original requisition.
        current = ats_lead(job["url"])
        if current and current[0]["url"] == board["url"]:
            if current[1] in missing or url_identity_key(job["url"]) in ats_keys:
                absent.append(job["id"])
        elif job["linked"]:
            absent.append(job["id"])
    if absent:
        return conn.execute("UPDATE job_sources SET on_board=false,last_check_present=false WHERE source_id=%s AND job_id=ANY(%s)",
                            (board["id"], absent)).rowcount
    return 0
