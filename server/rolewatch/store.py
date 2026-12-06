"""Postgres persistence for sources, posting versions, and user actions."""
import hashlib
import json
import os
import re
from concurrent.futures import CancelledError
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from secrets import randbits
from threading import Event
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .boards import (ats_identity_key, ats_lead, posting_employment, posting_key, posting_location,
                     structured_source_facts, validate_source, with_greenhouse_pay)
from .boards.common import public_url, registrable_domain, url_parts
from .boards.feeds import workable_shortlink_path
from .config import LOCAL_SUBJECT, LOCAL_WORKSPACE_ID, JEV_MODEL, SEARCH_MODEL, invite_only_enabled, open_signup_cap, screening_engine
from .criteria import criteria_from, screening_criteria, search_setup_error
from .migrations import control_v7, schema_v5, schema_v7, schema_v17, schema_v21, schema_v25
from .queues import COMPANY_NAME_KEY_SQL

DEFAULT_DB_URL = "postgresql://rolewatch:rolewatch@127.0.0.1:55432/rolewatch"
# Bump when screening rules change.
POLICY = "2026-12-scoped-screening-evidence"
WORKSPACE_BASELINE_VERSION = 4
MIGRATIONS_DIR = Path(__file__).with_name("migrations")
CONTROL_MIGRATIONS = (
    MIGRATIONS_DIR / "control_v1.sql",
    MIGRATIONS_DIR / "control_v2.sql",
    MIGRATIONS_DIR / "control_v3.sql",
    MIGRATIONS_DIR / "control_v4.sql",
    MIGRATIONS_DIR / "control_v5.sql",
    MIGRATIONS_DIR / "control_v6.sql",
    control_v7.migrate,
)
WORKSPACE_MIGRATIONS = (
    MIGRATIONS_DIR / "schema.sql",
    schema_v5.migrate,
    MIGRATIONS_DIR / "schema_v6.sql",
    schema_v7.migrate,
    MIGRATIONS_DIR / "schema_v8.sql",
    MIGRATIONS_DIR / "schema_v9.sql",
    MIGRATIONS_DIR / "schema_v10.sql",
    MIGRATIONS_DIR / "schema_v11.sql",
    MIGRATIONS_DIR / "schema_v12.sql",
    MIGRATIONS_DIR / "schema_v13.sql",
    MIGRATIONS_DIR / "schema_v14.sql",
    MIGRATIONS_DIR / "schema_v15.sql",
    MIGRATIONS_DIR / "schema_v16.sql",
    schema_v17.migrate,
    MIGRATIONS_DIR / "schema_v18.sql",
    MIGRATIONS_DIR / "schema_v19.sql",
    MIGRATIONS_DIR / "schema_v20.sql",
    schema_v21.migrate,
    MIGRATIONS_DIR / "schema_v22.sql",
    MIGRATIONS_DIR / "schema_v23.sql",
    MIGRATIONS_DIR / "schema_v24.sql",
    schema_v25.migrate,
    MIGRATIONS_DIR / "schema_v26.sql",
)
WORKSPACE_SCHEMA_LOCK = "SELECT pg_advisory_xact_lock(111916)"
WORKER_OWNERSHIP_LOCK = 111918
JOB_IDENTITY_LOCK = 111921
WORKER_HANDOFF_LOCK = 111922
SCREENING_DAY = "(now() AT TIME ZONE 'UTC')::date"
APPLICATION_STAGES = ("Submitted", "Recruiter screen", "Interviewing", "Technical interview", "Final interview", "Offer")
UNKNOWN_APPLICATION_STAGE = "Stage unknown"
CLOSED_APPLICATION_STATUSES = ("Rejected", "Declined")
TRACKED_BOARD_RECHECK = "tracked"
UNWATCHED_BOARD_RECHECK = "Unwatched board recheck"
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
_worker_lock = ContextVar[int | None]("rolewatch_worker_lock", default=None)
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


class WorkerOwnershipLost(CancelledError):
    """The worker's database session no longer owns the lock."""


class SignupCapacityReached(RuntimeError):
    """The open pilot has reached its workspace cap."""


class WorkspaceSchemaPending(RuntimeError):
    """This API cannot provision a workspace at the target database version."""


def _workspace_schema(workspace_id: UUID) -> str:
    return f"rw_{workspace_id.hex}"


def _configured_database_url(*, workspace_id: UUID | None = None) -> str:
    url = os.environ.get("DATABASE_URL", DEFAULT_DB_URL)
    options = conninfo_to_dict(url).get("options", os.environ.get("PGOPTIONS", ""))
    # Compilation can dominate execution time for short queries with high estimated costs.
    options += " -c jit=off"
    if workspace_id is not None:
        options += f" -csearch_path={_workspace_schema(workspace_id)}"
    return make_conninfo(url, options=options.strip())


def database_url() -> str:
    return _configured_database_url(workspace_id=_workspace.get())


def connection_pool():
    # Reused connections can switch to workspace schemas with different physical column layouts.
    return ConnectionPool(_configured_database_url(), kwargs={"row_factory": dict_row, "prepare_threshold": None},
                          min_size=1, max_size=8, timeout=5, open=False)


@contextmanager
def worker_ownership():
    with db() as ownership:
        ownership.autocommit = True
        acquired = ownership.execute("SELECT pg_try_advisory_lock(%s) AS acquired",
                                     (WORKER_OWNERSHIP_LOCK,)).fetchone()["acquired"]
        if not acquired:
            raise SystemExit("Another Rolewatch worker owns this database")
        # Only this session holds this key. Keep it outside the fixed lock range.
        worker_lock = -1 - randbits(63)
        ownership.execute("SELECT pg_advisory_lock(%s)", (worker_lock,))
        # Drain authorized database operations before recovering work from the previous owner.
        with ownership.transaction():
            ownership.execute("SELECT pg_advisory_xact_lock(%s)", (WORKER_HANDOFF_LOCK,))
        token = _worker_lock.set(worker_lock)
        try:
            yield ownership
        finally:
            _worker_lock.reset(token)


@contextmanager
def _guard_worker_connection(conn):
    worker_lock = _worker_lock.get()
    if worker_lock is None:
        yield
        return
    # Only the owner holds its key exclusively, so simultaneous probes cannot appear to own it.
    guard = conn.execute("""
        WITH handoff AS MATERIALIZED (SELECT pg_try_advisory_xact_lock_shared(%s) AS acquired)
        SELECT CASE WHEN acquired THEN NOT pg_try_advisory_xact_lock_shared(%s) ELSE false END AS owned
        FROM handoff
    """, (WORKER_HANDOFF_LOCK, worker_lock)).fetchone()
    if not guard["owned"]:
        raise WorkerOwnershipLost("Worker ownership changed")
    yield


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


def check_worker_stopping():
    if (stopping := _worker_stopping.get()) is not None and stopping.is_set():
        raise CancelledError


@contextmanager
def db(*, read_snapshot: bool = False):
    pool = _pool.get()
    connection = pool.connection() if pool is not None else psycopg.connect(database_url(), row_factory=dict_row)
    with connection as conn:
        if read_snapshot:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if pool is not None and (workspace_id := _workspace.get()) is not None:
            # A transaction-local path is discarded before another request can check out this connection.
            conn.execute("SELECT set_config('search_path', %s, true)", (_workspace_schema(workspace_id),))
        with _guard_worker_connection(conn):
            yield conn


def workspace_id_for_subject(auth_subject: str) -> UUID | None:
    with db() as conn:
        row = conn.execute("SELECT id,blocked_at FROM rolewatch_control.workspaces WHERE auth_subject=%s",
                           (auth_subject,)).fetchone()
        if row is None:
            return None
        if row["blocked_at"] is not None:
            raise WorkspaceBlocked
        workspace_id = row["id"]
        schema = conn.execute("SELECT to_regnamespace(%s) AS name", (_workspace_schema(workspace_id),)).fetchone()
        if schema["name"] is None:
            raise WorkspaceNotFound("No workspace is registered for this account")
        return workspace_id


@contextmanager
def bind_workspace(workspace_id: UUID):
    token = _workspace.set(workspace_id)
    try:
        yield
    finally:
        _workspace.reset(token)


def _migrate_control(conn):
    version = _control_schema_version(conn)
    if version > len(CONTROL_MIGRATIONS):
        raise RuntimeError("Rolewatch database schema requires a newer Rolewatch release.")
    if version == len(CONTROL_MIGRATIONS):
        return
    if version == 0:
        conn.execute("CREATE SCHEMA IF NOT EXISTS rolewatch_control")
        conn.execute("CREATE TABLE IF NOT EXISTS rolewatch_control.schema_migrations (version integer PRIMARY KEY)")
    for number, migration in enumerate(CONTROL_MIGRATIONS[version:], start=version + 1):
        if callable(migration):
            migration(conn)
        else:
            conn.execute(migration.read_text())
        conn.execute("INSERT INTO rolewatch_control.schema_migrations (version) VALUES (%s)", (number,))


def _pilot_at_capacity(conn, cap: int | None) -> bool:
    # Blocked workspaces release their seat so an admin can reclaim capacity from abuse.
    return cap is not None and conn.execute(
        "SELECT count(*) AS total FROM rolewatch_control.workspaces WHERE blocked_at IS NULL"
    ).fetchone()["total"] >= cap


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
    with db() as conn:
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
    with db() as conn:
        conn.execute(WORKSPACE_SCHEMA_LOCK)
        return bool(conn.execute("""
            UPDATE rolewatch_control.invite_requests r SET declined_at=COALESCE(r.declined_at, now())
            WHERE r.email=%s
              AND NOT EXISTS (SELECT 1 FROM rolewatch_control.invitations i WHERE i.email=r.email)
              AND NOT EXISTS (SELECT 1 FROM rolewatch_control.workspaces w WHERE w.email=r.email)
        """, (email,)).rowcount)


def cancel_workspace_invitation(email: str, approved_at: datetime | None) -> bool:
    email = _normalize_invite_email(email)
    with db() as conn:
        return bool(conn.execute("""
            DELETE FROM rolewatch_control.invitations
            WHERE email=%s AND accepted_by IS NULL AND approved_at IS NOT DISTINCT FROM %s
        """, (email, approved_at)).rowcount)


def allow_workspace_email(email: str) -> dict[str, str | UUID | datetime | None]:
    email = _normalize_invite_email(email)
    with db() as conn:
        conn.execute(WORKSPACE_SCHEMA_LOCK)
        if not control_schema_ready(conn):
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
    with psycopg.connect(_configured_database_url(), row_factory=dict_row) as conn:
        conn.execute(WORKSPACE_SCHEMA_LOCK)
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
        target = conn.execute(
            "SELECT COALESCE(max(version), 0) AS version FROM rolewatch_control.migration_targets"
        ).fetchone()["version"]
        if target > workspace_schema_version():
            raise WorkspaceSchemaPending
        _initialize_workspace(conn, workspace_id)
        return workspace_id, True


def current_workspace_id() -> UUID | None:
    return _workspace.get()


def replay_workspace_id(workspace_id: UUID | None) -> UUID:
    with db() as conn:
        if workspace_id is not None:
            if conn.execute("SELECT 1 FROM rolewatch_control.workspaces WHERE id=%s", (workspace_id,)).fetchone():
                return workspace_id
            raise ValueError("Workspace not found")
        rows = conn.execute("SELECT id FROM rolewatch_control.workspaces LIMIT 2").fetchall()
    if not rows:
        raise ValueError("No workspace exists")
    if len(rows) > 1:
        raise ValueError("Multiple workspaces exist. Select one with --workspace.")
    return rows[0]["id"]


def record_workspace_activity(workspace_id: UUID, email: str | None):
    with db() as conn:
        conn.execute("""UPDATE rolewatch_control.workspaces
            SET last_activity_at=now(),email=COALESCE(%s,email) WHERE id=%s""", (email, workspace_id))


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def posting_id(posting: dict) -> str:
    return digest(posting["key"])[:24]


def web_source_id(url):
    return "web:" + digest(url)[:20]


def identity_keys(posting):
    """Strong opening aliases: the exact requisition and the normalized application link."""
    company = " ".join(posting.get("company", "").casefold().split())
    title = " ".join(posting.get("title", "").casefold().split())
    keys = set()
    web = posting.get("key", "").startswith("web:")
    for field in ("url", "application_url"):
        url = posting.get(field)
        if not url:
            continue
        lead = ats_lead(url)
        try:
            parts = urlsplit(url)
            path = parts.path.rstrip("/")
            shortlink = workable_shortlink_path(parts)
            # Employer pages may link every opening to the same application form.
            if web and field == "application_url" and not (lead or shortlink):
                continue
            uuid_path = path.removesuffix("/application").rstrip("/")
            uuid = re.search(r"/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", uuid_path, re.I)
            if uuid and company and title:
                keys.add("uuid:" + digest([uuid.group(1).lower(), company, title]))
        except ValueError:
            continue
        if lead:
            board, req = lead
            keys.add(ats_identity_key(posting_key(board["kind"], board["url"], req)))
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
            keys.update("url:" + digest([host, path, query, company, title]) for path in paths)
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
    body_key = digest(description.casefold())
    title = re.findall(r"[\w+#]+", (posting.get("title") or "").casefold())
    company = " ".join((posting.get("company") or "").casefold().split())
    if not company or not title:
        return None
    categories = raw["categories"] if isinstance(raw.get("categories"), dict) else {}
    facts = posting.get("source_facts") or structured_source_facts(board["kind"], raw)
    applicant_locations = sorted({digest(record["value"]) for record in facts.get("applicant_locations", [])})
    terms_key = digest([
        board["url"], company, title,
        raw.get("department") or categories.get("department"), raw.get("team") or categories.get("team"),
        (posting_employment(raw) or {}).get("types"), posting.get("salary"), posting.get("salary_cap"),
        applicant_locations,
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


def resolve_job_identity(conn, keys, *, posting, web_id, redirect_sources):
    rows = conn.execute(
        """SELECT id, status, url, posting->>'key' AS key, posting #> '{raw,publisher}' AS publisher
           FROM jobs WHERE duplicate_of IS NULL AND (identity_keys && %s OR id=%s)""", (keys, web_id),
    ).fetchall() if keys or web_id else []
    if redirect_sources:
        rows.extend(conn.execute(f"""SELECT j.id, j.status, j.url, j.posting->>'key' AS key,
                   j.posting #> '{{raw,publisher}}' AS publisher
            FROM jobs j JOIN job_sources s ON s.job_id=j.id
            WHERE j.duplicate_of IS NULL AND s.source_id=ANY(%s)
              AND {COMPANY_NAME_KEY_SQL.format('j.company')}={COMPANY_NAME_KEY_SQL.format('%s')}""",
            (redirect_sources, posting["company"])).fetchall())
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
        ON CONFLICT (job_id,source_id) DO UPDATE SET
            last_seen_at=GREATEST(job_sources.last_seen_at, excluded.last_seen_at),
            on_board=job_sources.on_board OR excluded.on_board,
            last_check_present=job_sources.last_check_present OR excluded.last_check_present""", (applied_id, ids))
    conn.execute("UPDATE discovery_leads SET job_id=%s WHERE job_id=ANY(%s)", (applied_id, ids))


def search_rule(conn, *, lock=False):
    return conn.execute("SELECT data->'search_schedule' AS rule FROM profile" +
                        (" FOR UPDATE" if lock else "")).fetchone()["rule"]


def saved_criteria(conn):
    saved = conn.execute("SELECT data->'criteria' AS criteria FROM profile").fetchone()["criteria"]
    return criteria_from({"criteria": saved or {}})


def profile_data(conn, *, lock=False) -> dict:
    return conn.execute(
        "SELECT data - 'onboarding_hidden' - 'search_schedule' AS data FROM profile" + (" FOR UPDATE" if lock else "")
    ).fetchone()["data"]


COMPLETED_SEARCH = """EXISTS (
    SELECT FROM runs WHERE kind='search' AND finished_at IS NOT NULL
    AND (state='complete' OR (state='partial' AND EXISTS (
        SELECT FROM jsonb_array_elements(sources) AS receipt
        WHERE receipt->>'state' IN ('ok','partial') AND (
            NOT starts_with(receipt->>'id', 'agent:') OR
            (starts_with(receipt->>'id', 'agent:step:') AND
                receipt->'searches'->0 IS NOT NULL)
        )
    )))
)"""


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
        END || CASE WHEN data ? 'search_schedule' THEN jsonb_build_object('search_schedule', data->'search_schedule')
            ELSE '{{}}'::jsonb END
    """, (Jsonb(data), bool(data.get("facts"))))


def add_source(conn, name: str, kind: str, url: str) -> dict:
    """Watch a board. Adding its canonical URL again can rename or reactivate it."""
    url = validate_source(kind, url)
    return conn.execute(
        """INSERT INTO sources(id,name,kind,url) VALUES (%s,%s,%s,%s)
           ON CONFLICT (url) DO UPDATE SET name=excluded.name,watched=true RETURNING id,name,kind,url""",
        (digest(url)[:20], name, kind, url),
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
    return lead_suppression(conn, posting.get("url", ""), posting.get("company", ""))


def lead_suppression(conn, url: str, employer: str = "") -> str | None:
    alias = " ".join(employer.split())
    # Imported exclusion lists used Python casefold for their stored keys.
    if alias and conn.execute(f"SELECT 1 FROM employer_exclusions WHERE name IN ({COMPANY_NAME_KEY_SQL.format('%s')}, %s)",
                              (alias, alias.casefold())).fetchone():
        return "excluded"
    host = (urlsplit(url).hostname or "").casefold().rstrip(".")
    if not host:
        return None
    domains = conn.execute("SELECT name FROM employer_exclusions WHERE name LIKE 'domain:%'").fetchall()
    if any(host == (domain["name"][7:]) or host.endswith("." + domain["name"][7:]) for domain in domains):
        return "excluded"
    return None


def workspace_schema_version() -> int:
    return WORKSPACE_BASELINE_VERSION + len(WORKSPACE_MIGRATIONS) - 1


def _workspace_schema_version(conn) -> int:
    if not conn.execute("SELECT to_regclass('schema_migrations') AS ledger").fetchone()["ledger"]:
        return 0
    return conn.execute("SELECT COALESCE(max(version), 0) AS version FROM schema_migrations").fetchone()["version"]


def require_workspace_schema(conn):
    required = workspace_schema_version()
    version = _workspace_schema_version(conn)
    if version > required:
        raise RuntimeError("Workspace schema requires a newer Rolewatch release.")
    if version == required:
        return
    raise RuntimeError("Workspace schema needs an upgrade. Run python -m rolewatch.pilot migrate.")


def _registered_workspaces(conn) -> list[UUID]:
    return [row["id"] for row in conn.execute("SELECT id FROM rolewatch_control.workspaces ORDER BY id")]


def _select_workspace(conn, workspace_id: UUID):
    conn.execute("SELECT set_config('search_path', %s, true)", (_workspace_schema(workspace_id),))
    if conn.execute("SELECT current_schema() AS schema").fetchone()["schema"] != _workspace_schema(workspace_id):
        raise WorkspaceNotFound(f"No database schema for workspace {workspace_id}")


def _control_schema_version(conn) -> int:
    if not conn.execute(
        "SELECT to_regclass('rolewatch_control.schema_migrations') AS ledger"
    ).fetchone()["ledger"]:
        return 0
    return conn.execute(
        "SELECT COALESCE(max(version), 0) AS version FROM rolewatch_control.schema_migrations"
    ).fetchone()["version"]


def control_schema_ready(conn) -> bool:
    return _control_schema_version(conn) == len(CONTROL_MIGRATIONS)


def _check_workspace_layout(workspaces, *, local: bool):
    if local and any(workspace_id != LOCAL_WORKSPACE_ID for workspace_id in workspaces):
        raise RuntimeError("Use a separate database for local Rolewatch. This database contains WorkOS workspaces.")
    if not local and LOCAL_WORKSPACE_ID in workspaces:
        raise RuntimeError("Use a separate database for WorkOS. This database contains the local workspace.")


def require_database_schema(*, local: bool):
    with db() as conn:
        if not control_schema_ready(conn):
            raise RuntimeError("Rolewatch database needs an upgrade. Run python -m rolewatch.pilot migrate.")
        workspaces = _registered_workspaces(conn)
        _check_workspace_layout(workspaces, local=local)
        if local and not workspaces:
            raise RuntimeError("Local workspace is missing. Run python -m rolewatch.pilot migrate.")
        for workspace_id in workspaces:
            _select_workspace(conn, workspace_id)
            require_workspace_schema(conn)


def migrate(*, provision_local: bool = False) -> int:
    """Commit control changes with the first workspace, then upgrade each remaining workspace separately."""
    with psycopg.connect(_configured_database_url(), row_factory=dict_row) as conn:
        conn.execute("SET lock_timeout = '5s'")
        conn.execute("SET statement_timeout = '60s'")
        conn.execute(WORKSPACE_SCHEMA_LOCK)
        registry = conn.execute("SELECT to_regclass('rolewatch_control.workspaces') AS registry").fetchone()
        workspaces = _registered_workspaces(conn) if registry["registry"] else []
        _check_workspace_layout(workspaces, local=provision_local)
        upgraded = 0
        # Avoid holding control-table DDL locks while upgrading the first workspace.
        if workspaces:
            _select_workspace(conn, workspaces[0])
            upgraded += _migrate_workspace(conn)
            conn.execute("SET LOCAL search_path TO DEFAULT")
        _migrate_control(conn)
        registered = _registered_workspaces(conn)
        _check_workspace_layout(registered, local=provision_local)
        if provision_local and not workspaces:
            if registered:
                _select_workspace(conn, LOCAL_WORKSPACE_ID)
                _migrate_workspace(conn)
            else:
                conn.execute("INSERT INTO rolewatch_control.workspaces (id, auth_subject) VALUES (%s, %s)",
                             (LOCAL_WORKSPACE_ID, LOCAL_SUBJECT))
                _initialize_workspace(conn, LOCAL_WORKSPACE_ID)
            upgraded += 1
        conn.execute("INSERT INTO rolewatch_control.migration_targets (version) VALUES (%s) ON CONFLICT DO NOTHING",
                     (workspace_schema_version(),))
        conn.commit()
        for workspace_id in workspaces[1:]:
            conn.execute(WORKSPACE_SCHEMA_LOCK)
            _select_workspace(conn, workspace_id)
            upgraded += _migrate_workspace(conn)
            conn.commit()
        return upgraded


def _migrate_workspace(conn) -> bool:
    version = _workspace_schema_version(conn)
    if version > workspace_schema_version():
        raise RuntimeError("Workspace schema requires a newer Rolewatch release.")
    if version == workspace_schema_version():
        return False
    if version < WORKSPACE_BASELINE_VERSION:
        if version or conn.execute("SELECT to_regclass('profile') AS relation").fetchone()["relation"]:
            raise RuntimeError("Workspace schema is older than the supported baseline (version 4).")
        conn.execute("CREATE TABLE schema_migrations (version integer PRIMARY KEY)")
        conn.execute(WORKSPACE_MIGRATIONS[0].read_text())
        conn.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (WORKSPACE_BASELINE_VERSION,))
        version = WORKSPACE_BASELINE_VERSION
    for number, migration in enumerate(WORKSPACE_MIGRATIONS[1:], start=WORKSPACE_BASELINE_VERSION + 1):
        if number > version:
            if callable(migration):
                migration(conn)
            else:
                conn.execute(migration.read_text())
            conn.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (number,))
    return True


def _initialize_workspace(conn, workspace_id: UUID):
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(_workspace_schema(workspace_id))))
    _select_workspace(conn, workspace_id)
    _migrate_workspace(conn)
    conn.execute("INSERT INTO profile(data) VALUES (%s)", (Jsonb({"facts": [], "languages": []}),))


def reserve_preferred_discovery(conn, limit):
    return conn.execute(f"""
        INSERT INTO screening_usage(day,used,preferred_attempts) VALUES ({SCREENING_DAY},0,1)
        ON CONFLICT (day) DO UPDATE SET preferred_attempts=screening_usage.preferred_attempts+1
        WHERE screening_usage.preferred_attempts < %s RETURNING preferred_attempts
    """, (limit,)).fetchone() is not None


def enqueue_run(conn, kind: str, *, created_at: datetime | None = None, start_deadline: datetime | None = None):
    run_id = uuid4()
    conn.execute("""INSERT INTO runs(id,kind,created_at,start_deadline)
                    VALUES (%s,%s,COALESCE(%s,now()),%s)""",
                 (run_id, kind, created_at, start_deadline))
    return run_id


def check_run_cancelled(conn, run_id, *, lock=False):
    check_worker_stopping()
    run = conn.execute("SELECT state FROM runs WHERE id=%s" + (" FOR UPDATE" if lock else ""),
                       (run_id,)).fetchone()
    if run and run["state"] == "cancelled":
        raise CancelledError


def unwatched_board_recheck_candidates(conn, run_id):
    # Materialize aging sources so a small sources table cannot lead to repeated history scans.
    return conn.execute("""WITH aging AS MATERIALIZED (
            SELECT j.id,j.url,j.title,j.company,js.source_id,js.last_seen_at,
                   lower(COALESCE(j.posting#>>'{raw,id}',j.posting#>>'{raw,shortcode}')) AS requisition
            FROM job_sources js JOIN jobs j ON j.id=js.job_id
            LEFT JOIN sources s ON s.id=js.source_id
            WHERE js.on_board AND js.source_id NOT LIKE 'web:%%' AND s.id IS NULL
              AND j.status='Not applied yet' AND j.duplicate_of IS NULL
              AND js.last_seen_at<=now()-interval '7 days'
              AND NOT EXISTS (SELECT FROM discovery_leads
                WHERE run_id=%(run)s AND query=%(query)s)
        ), origins AS (
            SELECT DISTINCT ON (j.id,j.source_id,l.board->>'url')
                   l.url,l.board,l.requisition,j.title,j.company,j.source_id,j.last_seen_at
            FROM aging j JOIN discovery_leads l ON l.job_id=j.id JOIN runs r ON r.id=l.run_id
            WHERE l.board IS NOT NULL AND l.state IN ('verified','known')
            ORDER BY j.id,j.source_id,l.board->>'url', (l.url=j.url) DESC,
                     (l.requisition=j.requisition) DESC NULLS LAST, r.created_at DESC,l.url
        ), rechecks AS (
            SELECT l.board->>'url' AS board_url,l.requisition,
                   max(COALESCE(r.collection_started_at,r.created_at)) AS attempted_at
            FROM discovery_leads l JOIN runs r ON r.id=l.run_id
            WHERE l.query=%(query)s GROUP BY l.board->>'url',l.requisition
        )
        SELECT o.url,o.title,o.company,o.board,o.requisition,o.source_id
        FROM origins o
        LEFT JOIN rechecks a ON a.board_url=o.board->>'url' AND a.requisition=o.requisition
        WHERE GREATEST(o.last_seen_at,a.attempted_at)<=now()-interval '7 days'
          AND NOT EXISTS (SELECT FROM discovery_leads current WHERE current.run_id=%(run)s AND current.url=o.url)
        ORDER BY GREATEST(o.last_seen_at,a.attempted_at),o.url""",
        {"run": run_id, "query": UNWATCHED_BOARD_RECHECK})


def screening_content(posting: dict) -> dict:
    content = {key: value for key, value in posting.items()
               if key not in {"countries", "url", "application_url"}}
    if "company" in content:
        content["company"] = " ".join(content["company"].casefold().split())
    for key in ("location", "location_evidence"):
        if key in content:
            content[key] = sorted({text.strip() for text in content[key].split("|") if text.strip()})
    return content


def screening_profile(profile: dict) -> dict:
    criteria = screening_criteria(profile)
    for field in ("titles", "skills", "avoid", "avoid_required_duties", "authorized", "employer_locations", "excluded_posting_languages", "employment_types",
                  "work_arrangements"):
        criteria[field] = sorted(criteria[field], key=str.casefold)
    saved = {key: value for key, value in profile.items() if key not in ("resume", "resume_evidence")}
    return {**saved, "criteria": criteria}


def record_run_posting(conn, run_id, job_id: str, disposition: str):
    if run_id is None:
        return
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
           ON CONFLICT (run_id, job_id) DO UPDATE SET disposition = excluded.disposition
           WHERE run_postings.disposition = 'reused' AND excluded.disposition <> 'reused'""",
        {"run_id": run_id, "job_id": job_id, "disposition": disposition},
    )


def assessment_version(posting, profile, policy):
    return digest([posting, profile, policy, "model", SEARCH_MODEL])


def screening_policy():
    return f"{POLICY}:{JEV_MODEL}" if screening_engine() == "jev" else POLICY


def queue_assessment(conn, version, job_id, run_id, envelope):
    return conn.execute(
        """INSERT INTO assessments(version,job_id,run_id,input) VALUES (%s,%s,%s,%s)
           ON CONFLICT (version) DO UPDATE SET state='queued',attempts=0,error=NULL,retry_at=NULL,run_id=excluded.run_id,
               input=COALESCE(assessments.input,excluded.input)
           WHERE assessments.state=ANY(%s) RETURNING version""",
        (version, job_id, run_id, Jsonb(envelope), list(RETRYABLE_ASSESSMENT_STATES)),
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


def version_posting(conn, posting: dict, profile: dict, run_id) -> bool:
    """Insert one assessment per material version and profile/policy context."""
    raw = posting.get("raw") or {}
    lead = ats_lead(posting.get("url", ""))
    kind = lead[0]["kind"] if lead else posting["key"].split(":", 1)[0]
    _, workplace, evidence = posting_location(kind, raw)
    posting = {**posting, "workplace": workplace or posting.get("workplace"),
               "description": (posting.get("description") or "")[:MAX_POSTING_DESCRIPTION_CHARS],
               "location_evidence": evidence if evidence != "Not disclosed" else
               (posting.get("location_evidence") or posting.get("location") or evidence),
               "location_scope": "unknown"}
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
    facts = posting.get("source_facts")
    if facts is None:
        facts = structured_source_facts(kind, raw)
    if facts:
        posting["source_facts"] = facts
    else:
        posting.pop("source_facts", None)
    fingerprint = review_fingerprint(posting)
    if current and current["status"] != "Not applied yet":
        conn.execute("""UPDATE jobs SET title=%s,company=%s,url=%s,posting=%s,review_fingerprint=%s
                      WHERE id=%s AND (posting IS DISTINCT FROM %s OR review_fingerprint IS DISTINCT FROM %s)
                        AND NOT (posting @> '{"tracker_import":true}')""",
                     (posting["title"], posting["company"], posting["url"], Jsonb(posting), fingerprint,
                      job_id, Jsonb(posting), fingerprint))
        return False
    # Raw ATS representations include display markup and volatile fetch metadata.
    material = {key: value for key, value in posting.items() if key != "raw"}
    if employment := posting_employment(raw):
        material["board_employment"] = employment
    profile = screening_profile(profile)
    policy = screening_policy()
    version = assessment_version(material, profile, policy)
    envelope = {"posting": material, "profile": profile, "policy": policy}
    if fingerprint:
        envelope["review_fingerprint"] = fingerprint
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
        previous = conn.execute("""SELECT version,input,state,result FROM assessments
                                WHERE version IN (%s,%s) AND (input->>'policy'=%s OR review IS NOT NULL)
                                AND state IN ('queued','running','complete','review')
                                ORDER BY (version=%s) DESC LIMIT 1""",
                                (current["current_version"], current["previous_assessment_version"],
                                 policy, current["current_version"])).fetchone()
        if previous:
            old_posting, old_profile = previous["input"]["posting"], previous["input"]["profile"]
            previous_policy = previous["input"].get("policy")
            same_context = assessment_version(old_posting, old_profile, previous_policy) == previous["version"]
            previous_result = previous["result"] or {}
            conflict = previous_result.get("preference_conflict")
            if previous["state"] in ("queued", "running"):
                conflict = previous["input"].get("preference_conflict")
            if (conflict and same_context and previous_policy == policy and not previous_result.get("reviewed_by_user")
                    and old_posting.get("description") == material.get("description")):
                envelope["preference_conflict"] = conflict
            reusable = old_profile == profile or (
                previous_policy == policy and old_profile.get("criteria") == profile["criteria"]
                and previous["state"] == "complete"
                and profile_independent_exclusion(previous["result"])
            )
            if (previous["version"] == current["current_version"] and same_context and reusable
                    and screening_content(old_posting) == screening_content(material)):
                conn.execute("""UPDATE jobs SET url=%s,posting=%s,review_fingerprint=%s
                                WHERE id=%s AND (posting IS DISTINCT FROM %s OR review_fingerprint IS DISTINCT FROM %s)""",
                             (posting["url"], Jsonb(posting), fingerprint, job_id, Jsonb(posting), fingerprint))
                record_run_posting(conn, run_id, job_id, "reused")
                return False
    conn.execute(
        """INSERT INTO jobs(id,title,company,url,current_version,posting,review_fingerprint)
           VALUES (%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (id) DO UPDATE SET title=excluded.title,company=excluded.company,
           url=excluded.url,current_version=excluded.current_version,posting=excluded.posting,
           review_fingerprint=excluded.review_fingerprint,
           previous_assessment_version=COALESCE((
               SELECT version FROM assessments WHERE version=jobs.current_version
                 AND result IS NOT NULL AND (
                     state='complete' OR (jobs.previous_assessment_version IS NULL
                         AND (state='review' OR result->>'review_question' IS NOT NULL))
                 )
           ), jobs.previous_assessment_version)""",
        (job_id, posting["title"], posting["company"], posting["url"], version, Jsonb(posting), fingerprint),
    )
    inserted = queue_assessment(conn, version, job_id, run_id, envelope)
    disposition = ("updated" if current else "new") if inserted else "reused"
    record_run_posting(conn, run_id, job_id, disposition)
    return inserted


def ingest_posting(conn, posting, profile, run_id, *, listed_urls=None, allow_new=True, redirect_sources=()):
    """Resolve a job once for both discovery and watched boards before queuing screening."""
    native = posting_id(posting)
    suppression = employer_suppression(conn, posting)
    if suppression == "excluded":
        return None, False, suppression
    keys = identity_keys(posting)
    web_id = native if posting["key"].startswith("web:") else None
    if keys or redirect_sources or web_id:
        # Use the schema OID to serialize identity resolution only within this workspace.
        conn.execute("SELECT pg_advisory_xact_lock(%s, current_schema()::regnamespace::oid::integer)",
                     (JOB_IDENTITY_LOCK,))
    match, blocked_web_id = resolve_job_identity(conn, keys, posting=posting, web_id=web_id,
                                                 redirect_sources=redirect_sources)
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
    if previous_status != status:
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
               ON CONFLICT (job_id,source_id) DO UPDATE SET on_board=true,last_seen_at=now(),last_check_present=true""",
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
    keys = [posting_key(board["kind"], board["url"], req) for req in missing]
    rows = conn.execute("""WITH sightings AS (
        SELECT job_id, bool_or(requisition=ANY(%(missing)s)) AS missing,
            bool_or(requisition<>ALL(%(missing)s) AND state IN ('verified','known')) AS other_verified
        FROM discovery_leads WHERE board->>'url'=%(board_url)s AND job_id IS NOT NULL GROUP BY job_id
    ) SELECT j.id,j.url,
        (j.id=ANY(%(ids)s) OR j.identity_keys && %(keys)s OR sightings.missing) AS linked
        FROM job_sources s JOIN jobs j ON j.id=s.job_id
        LEFT JOIN sightings ON sightings.job_id=j.id
        WHERE s.source_id=%(source_id)s AND j.duplicate_of IS NULL
          AND (s.on_board OR s.last_check_present IS DISTINCT FROM false)
          AND (j.status<>ALL(%(tracked)s) OR sightings.other_verified IS NOT TRUE)""",
        {"ids": [posting_id({"key": key}) for key in keys], "keys": [ats_identity_key(key) for key in keys],
         "board_url": board["url"], "missing": list(missing), "source_id": board["id"], "tracked": list(APPLICATION_STAGES)})
    absent = []
    for job in rows:
        # The current link wins when a live repost replaced the original requisition.
        current = ats_lead(job["url"])
        if current and current[0]["url"] == board["url"]:
            if current[1] in missing:
                absent.append(job["id"])
        elif job["linked"]:
            absent.append(job["id"])
    if absent:
        return conn.execute("UPDATE job_sources SET on_board=false,last_check_present=false WHERE source_id=%s AND job_id=ANY(%s)",
                            (board["id"], absent)).rowcount
    return 0
