"""Postgres persistence for sources, posting versions, and user actions."""
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .collector import validate_source
from .criteria import criteria_from
from .retrieval import embedding_mode

DEFAULT_DB_URL = "postgresql://rolewatch:rolewatch@127.0.0.1:55432/rolewatch"
# Bump when the screening rules change so every open posting is assessed again.
POLICY = "2026-11-v3"
STATUSES = (
    "Not applied yet", "Decided not to apply", "Submitted", "Interviewing",
    "Offer", "Rejected", "Incomplete", "Unknown",
)
STARTER_SOURCES = (
    ("CaptivateIQ", "lever", "https://api.lever.co/v0/postings/captivateiq"),
    ("Sourcegraph", "greenhouse", "https://boards-api.greenhouse.io/v1/boards/sourcegraph91/jobs"),
    ("Fireworks AI", "ashby", "https://api.ashbyhq.com/posting-api/job-board/fireworks"),
)


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DB_URL)


def db():
    return psycopg.connect(database_url(), row_factory=dict_row)


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def posting_id(posting: dict) -> str:
    return digest(posting["key"])[:24]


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
        conn.execute(Path(__file__).with_name("schema.sql").read_text())
        conn.execute("INSERT INTO profile(data) VALUES (%s) ON CONFLICT DO NOTHING",
                     (Jsonb({"facts": [], "languages": []}),))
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
    row = conn.execute("SELECT sources,state FROM runs WHERE id=%s FOR UPDATE", (run_id,)).fetchone()
    # A run interrupted during collection is queued again. Its assessments must not close it.
    if not row or not (collected or row["state"] == "screening"):
        return
    pending = conn.execute(
        "SELECT 1 FROM assessments WHERE run_id=%s AND state IN ('queued','running') LIMIT 1", (run_id,),
    ).fetchone()
    failures = not row["sources"] or any(x.get("state") == "error" for x in row["sources"])
    failures |= bool(conn.execute(
        "SELECT 1 FROM discovery_leads WHERE run_id=%s AND state='board_unavailable' LIMIT 1", (run_id,),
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
