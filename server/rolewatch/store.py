"""Postgres persistence for sources, posting versions, and user actions."""
import hashlib
import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .collector import ats_lead, posting_key, validate_source
from .criteria import criteria_from
from .retrieval import embedding_mode

DEFAULT_DB_URL = "postgresql://rolewatch:rolewatch@127.0.0.1:55432/rolewatch"
# Bump when the screening rules change so every open posting is assessed again.
POLICY = "2026-11-v3"
STATUSES = (
    "Not applied yet", "Decided not to apply", "Submitted", "Interviewing",
    "Offer", "Rejected", "Incomplete", "Unknown",
)
APPLIED_STATUSES = ("Submitted", "Interviewing", "Offer", "Rejected")
STARTER_SOURCES = (
    ("CaptivateIQ", "lever", "https://api.lever.co/v0/postings/captivateiq"),
    ("Sourcegraph", "greenhouse", "https://boards-api.greenhouse.io/v1/boards/sourcegraph91/jobs"),
    ("Fireworks AI", "ashby", "https://api.ashbyhq.com/posting-api/job-board/fireworks"),
    ("TuxCare", "workable", "https://apply.workable.com/api/v1/widget/accounts/tuxcare"),
    ("Genesys", "workday", "https://genesys.wd1.myworkdayjobs.com/wday/cxs/genesys/Genesys/jobs"),
)

_workspace = ContextVar[UUID | None]("rolewatch_workspace", default=None)


class WorkspaceNotFound(LookupError):
    """The authenticated account has no usable workspace."""


def _configured_database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DB_URL)


def _workspace_schema(workspace_id: UUID) -> str:
    return f"rw_{workspace_id.hex}"


def database_url() -> str:
    url = _configured_database_url()
    workspace_id = _workspace.get()
    if workspace_id is None:
        return url
    options = conninfo_to_dict(url).get("options", "")
    options = f"{options} -csearch_path={_workspace_schema(workspace_id)},rolewatch_extensions".strip()
    return make_conninfo(url, options=options)


def db():
    return psycopg.connect(database_url(), row_factory=dict_row)


def workspace_id_for_subject(auth_subject: str) -> UUID | None:
    with psycopg.connect(_configured_database_url()) as conn:
        row = conn.execute("SELECT id FROM rolewatch_control.workspaces WHERE auth_subject=%s",
                           (auth_subject,)).fetchone()
        if row is None:
            return None
        if conn.execute("SELECT to_regnamespace(%s)", (_workspace_schema(row[0]),)).fetchone()[0] is None:
            raise WorkspaceNotFound("No workspace is registered for this account")
        return row[0]


@contextmanager
def workspace_scope(auth_subject: str):
    """Bind existing queries and checkpoint connections to a verified account's workspace."""
    workspace_id = workspace_id_for_subject(auth_subject)
    if workspace_id is None:
        raise WorkspaceNotFound("No workspace is registered for this account")
    with bind_workspace(workspace_id):
        yield workspace_id


@contextmanager
def bind_workspace(workspace_id: UUID):
    token = _workspace.set(workspace_id)
    try:
        yield
    finally:
        _workspace.reset(token)


def _initialize_pilot(conn):
    conn.execute("SELECT pg_advisory_xact_lock(111916)")
    if conn.execute("SELECT to_regclass('public.profile') AS relation").fetchone()["relation"]:
        raise RuntimeError("Use a dedicated database for pilot workspaces")
    conn.execute("CREATE SCHEMA IF NOT EXISTS rolewatch_extensions")
    conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA rolewatch_extensions")
    extension = conn.execute("SELECT extnamespace::regnamespace::text AS namespace FROM pg_extension "
                             "WHERE extname='vector'").fetchone()
    if extension["namespace"] != "rolewatch_extensions":
        raise RuntimeError("Use a dedicated database with pgvector in rolewatch_extensions")
    conn.execute("CREATE SCHEMA IF NOT EXISTS rolewatch_control")
    conn.execute("CREATE TABLE IF NOT EXISTS rolewatch_control.workspaces "
                 "(id uuid PRIMARY KEY, auth_subject text NOT NULL UNIQUE)")
    conn.execute("""CREATE TABLE IF NOT EXISTS rolewatch_control.invitations (
        email text PRIMARY KEY, accepted_by text REFERENCES rolewatch_control.workspaces(auth_subject))""")


def initialize_pilot():
    with psycopg.connect(_configured_database_url(), row_factory=dict_row) as conn:
        _initialize_pilot(conn)


def allow_workspace_email(email: str):
    email = email.strip().casefold()
    if email.count("@") != 1 or not all(email.split("@")) or any(char.isspace() for char in email):
        raise ValueError("An email address is required")
    with psycopg.connect(_configured_database_url(), row_factory=dict_row) as conn:
        _initialize_pilot(conn)
        conn.execute("INSERT INTO rolewatch_control.invitations(email) VALUES (%s) ON CONFLICT DO NOTHING", (email,))


def provision_workspace(auth_subject: str, *, invited_email: str | None = None) -> UUID:
    """Create an empty workspace for an invited account in the pilot database."""
    if not auth_subject.strip():
        raise ValueError("An authenticated subject is required")
    with psycopg.connect(_configured_database_url(), row_factory=dict_row) as conn:
        _initialize_pilot(conn)
        existing = conn.execute("SELECT id FROM rolewatch_control.workspaces WHERE auth_subject=%s",
                                (auth_subject,)).fetchone()
        if existing:
            return existing["id"]
        if invited_email is not None and not conn.execute(
            "SELECT 1 FROM rolewatch_control.invitations WHERE email=%s AND accepted_by IS NULL",
            (invited_email,),
        ).fetchone():
            raise WorkspaceNotFound("No invitation is available for this account")

        workspace_id = uuid4()
        schema = _workspace_schema(workspace_id)
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        conn.execute("SELECT set_config('search_path', %s, true)", (f"{schema},rolewatch_extensions",))
        _initialize_workspace(conn, search_schedule=[])
        conn.execute("INSERT INTO rolewatch_control.workspaces(id,auth_subject) VALUES (%s,%s)",
                     (workspace_id, auth_subject))
        if invited_email is not None:
            conn.execute("UPDATE rolewatch_control.invitations SET accepted_by=%s WHERE email=%s",
                         (auth_subject, invited_email))
        return workspace_id


def adopt_legacy_workspace(auth_subject: str, *, expected_database: str) -> UUID:
    """Move a restored single-user database into the owner workspace, atomically."""
    if not auth_subject.startswith("user_") or len(auth_subject) <= len("user_"):
        raise ValueError("Provide the owner's WorkOS user ID")
    required = {
        "profile", "sources", "runs", "jobs", "employer_exclusions", "known_jobs", "discovery_leads",
        "assessments", "run_postings", "job_sources", "application_events", "experience", "decision_feedback",
    }
    optional = {"checkpoints", "checkpoint_migrations", "checkpoint_blobs", "checkpoint_writes",
                "baseline_items", "baseline_samples"}
    with psycopg.connect(_configured_database_url(), row_factory=dict_row) as conn:
        if conn.info.dbname != expected_database:
            raise RuntimeError(f"Expected database {expected_database!r}; connected to {conn.info.dbname!r}")
        if not conn.execute("SELECT pg_try_advisory_xact_lock(111918) AS idle").fetchone()["idle"]:
            raise RuntimeError("Stop the legacy worker before migrating its database")
        conn.execute("SELECT pg_advisory_xact_lock(111916)")
        if conn.execute("SELECT to_regnamespace('rolewatch_control') AS namespace").fetchone()["namespace"]:
            raise RuntimeError("The target database already contains pilot workspaces")
        relations = {row["relname"] for row in conn.execute("""SELECT relname FROM pg_class
            WHERE relnamespace='public'::regnamespace AND relkind IN ('r','p','v','m','f')""")}
        extras = relations - required - optional
        if extras:
            raise RuntimeError(f"Unexpected relations in the legacy database: {', '.join(sorted(extras))}")
        if not required <= relations or conn.execute("SELECT count(*) AS n FROM public.profile").fetchone()["n"] != 1:
            raise RuntimeError("The target database is missing the restored single-user workspace")

        conn.execute("SET LOCAL search_path TO public")
        conn.execute("UPDATE public.profile SET search_times=%s WHERE search_times IS NULL", (search_times(conn),))
        conn.execute("CREATE SCHEMA IF NOT EXISTS rolewatch_extensions")
        conn.execute("ALTER EXTENSION vector SET SCHEMA rolewatch_extensions")
        workspace_id = uuid4()
        schema = sql.Identifier(_workspace_schema(workspace_id))
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        for table in sorted(relations):
            conn.execute(sql.SQL("ALTER TABLE {} SET SCHEMA {}").format(sql.Identifier("public", table), schema))
        _initialize_pilot(conn)
        conn.execute("INSERT INTO rolewatch_control.workspaces(id, auth_subject) VALUES (%s,%s)",
                     (workspace_id, auth_subject))
        return workspace_id


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def posting_id(posting: dict) -> str:
    return digest(posting["key"])[:24]


def identity_keys(posting):
    """Strong opening aliases: the exact requisition and the normalized application link."""
    if (posting.get("raw") or {}).get("demo"):
        return []
    company = " ".join(posting.get("company", "").casefold().split())
    title = " ".join(posting.get("title", "").casefold().split())
    keys = set()
    for url in (posting.get("url"), posting.get("application_url")):
        if not url:
            continue
        lead = ats_lead(url)
        # Employer pages may link every opening to the same application form.
        if posting.get("key", "").startswith("web:") and url != posting.get("url") and not lead:
            continue
        try:
            parts = urlsplit(url)
            path = parts.path.rstrip("/")
            if path.endswith("/application"):
                path = path[:-len("/application")].rstrip("/")
            uuid = re.search(r"/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", path, re.I)
            if uuid and company and title:
                keys.add("uuid:" + digest([uuid.group(1).lower(), company, title]))
        except ValueError:
            continue
        if lead:
            board, req = lead
            keys.add("ats:" + posting_key(board["kind"], board["url"], req).casefold())
            continue
        try:
            host = parts.hostname or ""
            query = sorted((name, value) for name, value in parse_qsl(parts.query)
                           if not name.lower().startswith("utm_") and name.lower() not in ("ref", "source", "trk"))
        except ValueError:
            continue
        if parts.scheme == "https" and host and parts.path not in ("", "/"):
            keys.add("url:" + digest([host, parts.path.rstrip("/"), query, company, title]))
    return sorted(keys)


def find_job_identity(conn, keys):
    if not keys:
        return None
    rows = conn.execute(
        """SELECT id, status, posting->>'key' AS key, identity_keys FROM jobs
           WHERE duplicate_of IS NULL AND identity_keys && %s""", (keys,),
    ).fetchall()
    if not rows:
        return None
    return min(rows, key=lambda row: (row["status"] not in APPLIED_STATUSES,
                                      row["status"] == "Not applied yet", row["id"]))


def remember_identities(conn, job_id, keys):
    conn.execute("""UPDATE jobs SET identity_keys=ARRAY(
        SELECT DISTINCT unnest(COALESCE(identity_keys,'{}') || %s::text[]))
        WHERE id=%s AND (identity_keys IS NULL OR NOT identity_keys @> %s::text[])""", (keys, job_id, keys))


def backfill_job_identities(conn):
    """Index existing rows in application-first order and retain duplicate rows for history."""
    conn.execute("SELECT pg_advisory_xact_lock(111919)")
    rows = conn.execute("""SELECT j.id,j.url,j.company,j.title,j.posting FROM jobs j
        LEFT JOIN assessments a ON a.version=j.current_version
        WHERE j.identity_keys IS NULL ORDER BY (j.status<>ALL(%s)), (j.status='Not applied yet'),
        (SELECT max(e.recorded_at) FROM application_events e WHERE e.job_id=j.id) DESC NULLS LAST,
        COALESCE(a.state IN ('complete','review'),false) DESC,j.id""", (list(APPLIED_STATUSES),)).fetchall()
    for row in rows:
        posting = {**row["posting"], **{key: row[key] for key in ("url", "company", "title")}}
        keys = identity_keys(posting)
        match = find_job_identity(conn, keys)
        if match:
            canonical = match["id"]
            conn.execute("UPDATE jobs SET duplicate_of=%s,identity_keys=%s WHERE id=%s",
                         (canonical, keys, row["id"]))
            conn.execute("""INSERT INTO job_sources(job_id,source_id,last_seen_at,on_board)
                SELECT %s,source_id,last_seen_at,on_board FROM job_sources WHERE job_id=%s
                ON CONFLICT (job_id,source_id) DO UPDATE SET
                last_seen_at=GREATEST(job_sources.last_seen_at,excluded.last_seen_at),
                on_board=job_sources.on_board OR excluded.on_board""", (canonical, row["id"]))
            remember_identities(conn, canonical, keys)
        else:
            remember_identities(conn, row["id"], keys)


def search_times(conn):
    times = conn.execute("SELECT search_times FROM profile").fetchone()["search_times"]
    if times is not None:
        return times
    return [value.strip() for value in os.getenv("ROLEWATCH_SEARCH_TIMES", "").split(",") if value.strip()]


def profile_data(conn, *, lock=False) -> dict:
    return conn.execute("SELECT data FROM profile" + (" FOR UPDATE" if lock else "")).fetchone()["data"]


def save_profile(conn, data: dict):
    conn.execute("UPDATE profile SET data=%s", (Jsonb(data),))


def add_source(conn, name: str, kind: str, url: str) -> dict:
    """Watch a board. The canonical URL is its identity; adding it again renames it."""
    url = validate_source(kind, url)
    return conn.execute(
        """INSERT INTO sources(id,name,kind,url) VALUES (%s,%s,%s,%s)
           ON CONFLICT (url) DO UPDATE SET name=excluded.name RETURNING id,name,kind,url""",
        (digest(url)[:20], name, kind, url),
    ).fetchone()


def watch_board(conn, name: str, kind: str, url: str):
    """Start watching a board the candidate applies to or that produced a match. Keeps an existing name."""
    conn.execute("INSERT INTO sources(id,name,kind,url) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                 (digest(url)[:20], name, kind, validate_source(kind, url)))


def employer_suppression(conn, posting: dict) -> str | None:
    job_id = posting_id(posting)
    if conn.execute("SELECT 1 FROM known_jobs WHERE id=%s", (job_id,)).fetchone():
        return "known"
    existing = conn.execute("SELECT status FROM jobs WHERE id=%s", (job_id,)).fetchone()
    # Refresh native applications without rescreening. History imports keep their original data.
    if existing and existing["status"] != "Not applied yet":
        return "tracked"
    return lead_suppression(conn, posting.get("url", ""), posting.get("company", ""))


def lead_suppression(conn, url: str, employer: str = "") -> str | None:
    alias = " ".join(employer.split()).casefold()
    if alias and conn.execute("SELECT 1 FROM employer_exclusions WHERE name=%s", (alias,)).fetchone():
        return "excluded"
    host = (urlsplit(url).hostname or "").casefold().rstrip(".")
    domains = conn.execute("SELECT name FROM employer_exclusions WHERE name LIKE 'domain:%'").fetchall()
    if any(host == (domain["name"][7:]) or host.endswith("." + domain["name"][7:]) for domain in domains):
        return "excluded"
    return None


def initialize():
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(111916)")
        workspace_id = _workspace.get()
        if workspace_id is None:
            if conn.execute("SELECT to_regnamespace('rolewatch_control') AS namespace").fetchone()["namespace"]:
                raise RuntimeError("Pilot database initialization requires a workspace")
        elif conn.execute("SELECT current_schema() AS schema").fetchone()["schema"] != _workspace_schema(workspace_id):
            raise WorkspaceNotFound("No workspace is registered for this account")
        _initialize_workspace(conn, search_schedule=[] if workspace_id else None)


def _initialize_workspace(conn, *, search_schedule):
    conn.execute(Path(__file__).with_name("schema.sql").read_text())
    conn.execute("INSERT INTO profile(data,search_times) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                 (Jsonb({"facts": [], "languages": []}), search_schedule))
    backfill_job_identities(conn)
    if not conn.execute("SELECT 1 FROM sources LIMIT 1").fetchone():
        for source in STARTER_SOURCES:
            add_source(conn, *source)


def assessment_mode(kind: str) -> str:
    if kind == "demo":
        return "fixture"
    return "model" if os.getenv("ROLEWATCH_MODEL") else "manual"


def enqueue_run(conn, kind: str):
    run_id = uuid4()
    conn.execute("INSERT INTO runs(id,kind) VALUES (%s,%s)", (run_id, kind))
    return run_id


def screening_content(posting: dict) -> dict:
    content = {key: value for key, value in posting.items() if key not in ("countries", "url", "application_url")}
    if "company" in content:
        content["company"] = " ".join(content["company"].casefold().split())
    for key in ("location", "location_evidence"):
        if key in content:
            content[key] = sorted({text.strip() for text in content[key].split("|") if text.strip()})
    return content


def screening_profile(profile: dict) -> dict:
    criteria = criteria_from(profile)
    for field in ("titles", "skills", "avoid"):
        criteria[field] = sorted(criteria[field], key=str.casefold)
    return {**profile, "criteria": criteria}


def record_run_posting(conn, run_id, job_id: str, disposition: str):
    # A second sighting on another source must not overwrite an assessment queued by this run.
    conn.execute(
        """INSERT INTO run_postings(run_id,job_id,disposition) VALUES (%s,%s,%s)
           ON CONFLICT (run_id,job_id) DO UPDATE SET disposition=excluded.disposition
           WHERE run_postings.disposition='reused' AND excluded.disposition<>'reused'""",
        (run_id, job_id, disposition),
    )


def version_posting(conn, posting: dict, profile: dict, mode: str, run_id) -> bool:
    """Insert one assessment per material version and profile/policy context."""
    profile = {key: value for key, value in profile.items() if key not in ("resume", "resume_evidence")}
    from .collector import _location, _salary, employer_headquarters, location_for, office_location_line
    country, hq_evidence = employer_headquarters(posting.get("description", ""))
    posting = {key: value for key, value in posting.items() if key not in ("employer_hq_country", "employer_hq_evidence")}
    if country:
        posting.update(employer_hq_country=country, employer_hq_evidence=hq_evidence)
    residence = criteria_from(profile)["residence"]
    if posting.get("key", "").startswith("ashby:") and isinstance(posting.get("raw"), dict):
        salary, maximum = _salary("ashby", posting["raw"], residence)
        posting = {**posting, "salary": salary, "salary_usd_max": maximum}
    raw = posting.get("raw")
    scope_hint = posting.get("location_scope")
    structured_exclusion = False
    if isinstance(raw, dict) and (raw.get("screening_locations") or (residence == "BR" and raw.get("workplaceType"))):
        # Older postings combined remote options and other office locations in the saved evidence.
        _, scope_hint, evidence = _location(posting["key"].split(":", 1)[0], raw)
        structured_exclusion = scope_hint == "excluded"
        if raw.get("screening_locations") or structured_exclusion:
            posting = {**posting, "location_evidence": evidence}
    scope = location_for(posting.get("location_evidence") or posting.get("location", ""), residence)
    if residence == "BR" and (structured_exclusion or (scope == "unknown" and scope_hint == "excluded")):
        scope = "excluded"
    if scope == "unknown" and (office := office_location_line(posting.get("description", ""))):
        posting = {**posting, "location_evidence": office}
        scope = "excluded"
    posting = {**posting, "location_scope": "brazil" if scope == "eligible" else scope}
    job_id = posting_id(posting)
    # Raw ATS representations include display markup and volatile fetch metadata.
    material = {key: value for key, value in posting.items() if key != "raw"}
    model = os.getenv("ROLEWATCH_MODEL", "") if mode == "model" else ""
    verifier = os.getenv("ROLEWATCH_VERIFY_MODEL", "") if mode == "model" else ""
    context = [profile, POLICY, mode, model, verifier, embedding_mode(mode)]
    version = digest([material, *context])
    current = conn.execute("""SELECT current_version,status,url,posting->>'application_url' AS application_url
                              FROM jobs WHERE id=%s FOR UPDATE""", (job_id,)).fetchone()
    if current and current["current_version"] == version:
        links = {"url": posting["url"], "application_url": posting.get("application_url")}
        if any(current[key] != value for key, value in links.items()):
            conn.execute("UPDATE jobs SET url=%s,posting=posting || %s WHERE id=%s",
                         (posting["url"], Jsonb(links), job_id))
        if current["status"] != "Not applied yet":
            return False
        existing = conn.execute("SELECT state FROM assessments WHERE version=%s", (version,)).fetchone()
        if existing:
            retry = existing["state"] in ("error", "superseded")
            if retry:
                conn.execute("UPDATE assessments SET state='queued',attempts=0,error=NULL,run_id=%s WHERE version=%s",
                             (run_id, version))
            record_run_posting(conn, run_id, job_id, "updated" if retry else "reused")
            return retry
    if current and current["status"] == "Not applied yet":
        previous = conn.execute("SELECT input FROM assessments WHERE version=%s AND state IN ('complete','review')",
                                (current["current_version"],)).fetchone()
        if previous:
            old_posting, old_profile = previous["input"]["posting"], previous["input"]["profile"]
            if (screening_content(old_posting) == screening_content(material)
                    and screening_profile(old_profile) == screening_profile(profile)
                    and digest([old_posting, old_profile, *context[1:]]) == current["current_version"]):
                conn.execute("UPDATE jobs SET url=%s,posting=%s WHERE id=%s AND posting IS DISTINCT FROM %s",
                             (posting["url"], Jsonb(posting), job_id, Jsonb(posting)))
                record_run_posting(conn, run_id, job_id, "reused")
                return False
    conn.execute(
        """INSERT INTO jobs(id,title,company,url,current_version,posting)
           VALUES (%s,%s,%s,%s,%s,%s)
           ON CONFLICT (id) DO UPDATE SET title=excluded.title,company=excluded.company,
           url=excluded.url,current_version=excluded.current_version,posting=excluded.posting""",
        (job_id, posting["title"], posting["company"], posting["url"], version, Jsonb(posting)),
    )
    if current and current["status"] != "Not applied yet":
        return False
    inserted = conn.execute(
        """INSERT INTO assessments(version,job_id,run_id,input) VALUES (%s,%s,%s,%s)
           ON CONFLICT (version) DO UPDATE SET state='queued',attempts=0,error=NULL,run_id=excluded.run_id
           WHERE assessments.state IN ('error','superseded') RETURNING version""",
        (version, job_id, run_id, Jsonb({"posting": material, "profile": profile, "mode": mode})),
    ).fetchone()
    disposition = ("updated" if current else "new") if inserted else "reused"
    record_run_posting(conn, run_id, job_id, disposition)
    return bool(inserted)


def ingest_posting(conn, posting, profile, mode, run_id):
    """Resolve a job once for both discovery and watched boards before queuing screening."""
    native = posting_id(posting)
    suppression = None if mode == "fixture" else employer_suppression(conn, posting)
    if suppression == "excluded":
        return None, False, suppression
    keys = identity_keys(posting)
    if keys:
        conn.execute("SELECT pg_advisory_xact_lock(111919)")
    match = find_job_identity(conn, keys)
    # Older indexed records predate UUID aliases. Search only matching employer/title rows.
    uuid_keys = [key for key in keys if key.startswith("uuid:")]
    if uuid_keys and posting["key"].startswith("web:") and (not match or match["id"] == native):
        candidates = conn.execute("""SELECT id,status,posting->>'key' AS key,identity_keys,posting,url,company,title
            FROM jobs WHERE duplicate_of IS NULL AND lower(regexp_replace(trim(company),'\\s+',' ','g'))=%s
            AND lower(regexp_replace(trim(title),'\\s+',' ','g'))=%s""",
            (" ".join(posting.get("company", "").casefold().split()),
             " ".join(posting.get("title", "").casefold().split()))).fetchall()
        candidates = [row for row in candidates if set(uuid_keys) & set(identity_keys(
            {**row["posting"], **{name: row[name] for name in ("url", "company", "title")}}))]
        if match and all(row["id"] != match["id"] for row in candidates):
            candidates.append(match)
        if candidates:
            match = min(candidates, key=lambda row: (row["status"] not in APPLIED_STATUSES,
                        row["status"] == "Not applied yet", row["key"].startswith("web:"), row["id"]))
    # A web sighting must not replace a still-active native board representation,
    # including when the canonical ID was originally created from the web page.
    active_board = match and posting["key"].startswith("web:") and conn.execute(
        "SELECT 1 FROM job_sources WHERE job_id=%s AND on_board AND source_id NOT LIKE 'web:%%' LIMIT 1",
        (match["id"],)).fetchone()
    if match and (active_board or match["id"] != native):
        job_id = match["id"]
        remember_identities(conn, job_id, keys)
        if match["status"] != "Not applied yet":
            return job_id, False, "tracked"
        if active_board or suppression == "known":
            record_run_posting(conn, run_id, job_id, "reused")
            return job_id, False, "verified"
        queued = version_posting(conn, {**posting, "key": match["key"]}, profile, mode, run_id)
        return job_id, queued, "verified"
    if suppression == "known":
        return None, False, suppression
    queued = version_posting(conn, posting, profile, mode, run_id)
    remember_identities(conn, native, keys)
    return native, queued, suppression or "verified"


def record_status(conn, job_id: str, status: str) -> bool:
    """Set a job's application status, logging an event only when it changes. False if the job is unknown."""
    old = conn.execute("SELECT status FROM jobs WHERE id=%s FOR UPDATE", (job_id,)).fetchone()
    if old is None:
        return False
    if old["status"] != status:
        conn.execute("UPDATE jobs SET status=%s WHERE id=%s", (status, job_id))
        conn.execute("INSERT INTO application_events(job_id,status) VALUES (%s,%s)", (job_id, status))
    return True


def settle_run(conn, run_id, *, collected=False):
    """Close a collected run once its assessments finish: screening, then complete or partial."""
    row = conn.execute("SELECT sources,state,kind FROM runs WHERE id=%s FOR UPDATE", (run_id,)).fetchone()
    # A run interrupted during collection is queued again. Its assessments must not close it.
    if not row or not (collected or row["state"] == "screening"):
        return
    pending = conn.execute(
        "SELECT 1 FROM assessments WHERE run_id=%s AND state IN ('queued','running') LIMIT 1", (run_id,),
    ).fetchone()
    failures = not row["sources"] or any(x.get("state") == "error" for x in row["sources"])
    failures |= bool(conn.execute(
        """SELECT 1 FROM discovery_leads WHERE run_id=%s
           AND (state='board_unavailable' OR (%s AND state='unverified')) LIMIT 1""",
        (run_id, row["kind"] == "links"),
    ).fetchone())
    failures |= bool(conn.execute(
        "SELECT 1 FROM assessments WHERE run_id=%s AND state='error' LIMIT 1", (run_id,),
    ).fetchone())
    state = "screening" if pending else ("partial" if failures else "complete")
    conn.execute(
        "UPDATE runs SET state=%s,finished_at=CASE WHEN %s THEN NULL ELSE now() END,error=%s WHERE id=%s",
        (state, bool(pending), "Some sources or assessments failed." if failures else None, run_id),
    )


def record_presence(conn, source_id: str, job_ids: list[str], *, complete=False):
    if complete:
        conn.execute(
            """UPDATE job_sources SET on_board=false
               WHERE source_id=%s AND on_board AND NOT (job_id = ANY(%s))""",
            (source_id, job_ids),
        )
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO job_sources(job_id,source_id) VALUES (%s,%s)
               ON CONFLICT (job_id,source_id) DO UPDATE SET on_board=true,last_seen_at=now()""",
            [(job_id, source_id) for job_id in job_ids],
        )
