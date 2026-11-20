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

from .retrieval import embedding_mode

DEFAULT_DB_URL = "postgresql://rolewatch:rolewatch@127.0.0.1:55432/rolewatch"
POLICY = "2026-11-v1"
STATUSES = (
    "Not applied yet", "Decided not to apply", "Submitted", "Interviewing",
    "Offer", "Rejected", "Incomplete", "Unknown",
)


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DB_URL)


def db():
    return psycopg.connect(database_url(), row_factory=dict_row)


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def posting_id(posting: dict) -> str:
    return digest(posting["key"])[:24]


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
    from .collector import validate_source
    from .demo import DEMO_PROFILE

    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(111916)")
        conn.execute(Path(__file__).with_name("schema.sql").read_text())
        private_profile = {**DEMO_PROFILE, "facts": [], "languages": []}
        conn.execute("INSERT INTO profile(data) VALUES (%s) ON CONFLICT DO NOTHING", (Jsonb(private_profile),))
        for name, kind, url in (
            ("CaptivateIQ", "lever", "https://api.lever.co/v0/postings/captivateiq?mode=json"),
            ("Sourcegraph", "greenhouse", "https://boards-api.greenhouse.io/v1/boards/sourcegraph91/jobs?content=true"),
            ("Fireworks AI", "ashby", "https://api.ashbyhq.com/posting-api/job-board/fireworks?includeCompensation=true"),
        ):
            canonical = validate_source(kind, url)
            conn.execute(
                """INSERT INTO sources(id,name,kind,url) SELECT %s,%s,%s,%s
                   WHERE NOT EXISTS (SELECT FROM sources WHERE split_part(url,'?',1)=%s)
                   ON CONFLICT DO NOTHING""",
                (digest(canonical)[:20], name, kind, canonical, canonical),
            )


def assessment_mode(kind: str) -> str:
    if kind == "demo":
        return "fixture"
    return "model" if os.getenv("ROLEWATCH_MODEL") else "manual"


def enqueue_run(conn, kind: str):
    run_id = uuid4()
    conn.execute("INSERT INTO runs(id,kind) VALUES (%s,%s)", (run_id, kind))
    return run_id


def evidence_namespace(facts: list[dict], mode: str) -> str:
    return digest([facts, embedding_mode(mode) or "local-hash-v1"])


def screening_content(posting: dict) -> dict:
    content = {key: value for key, value in posting.items() if key != "countries"}
    for key in ("location", "location_evidence"):
        if key in content:
            content[key] = sorted({text.strip() for text in content[key].split("|") if text.strip()})
    return content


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
    current = conn.execute("SELECT current_version,status FROM jobs WHERE id=%s FOR UPDATE", (job_id,)).fetchone()
    if current and current["current_version"] == version:
        if current["status"] != "Not applied yet" or conn.execute(
            "SELECT 1 FROM assessments WHERE version=%s", (version,),
        ).fetchone():
            return False
    if current and current["status"] == "Not applied yet":
        previous = conn.execute("SELECT input FROM assessments WHERE version=%s AND state IN ('complete','review')",
                                (current["current_version"],)).fetchone()
        if previous:
            old_posting = previous["input"]["posting"]
            if (screening_content(old_posting) == screening_content(material)
                    and digest([old_posting, *context]) == current["current_version"]):
                conn.execute("UPDATE jobs SET posting=%s WHERE id=%s AND posting IS DISTINCT FROM %s",
                             (Jsonb(posting), job_id, Jsonb(posting)))
                return False
    conn.execute(
        """INSERT INTO jobs(id,title,company,url,current_version,posting)
           VALUES (%s,%s,%s,%s,%s,%s)
           ON CONFLICT (id) DO UPDATE SET title=excluded.title,company=excluded.company,
           url=excluded.url,current_version=excluded.current_version,posting=excluded.posting,updated_at=now()""",
        (job_id, posting["title"], posting["company"], posting["url"], version, Jsonb(posting)),
    )
    if current and current["status"] != "Not applied yet":
        return False
    inserted = conn.execute(
        """INSERT INTO assessments(version,job_id,run_id,input) VALUES (%s,%s,%s,%s)
           ON CONFLICT DO NOTHING RETURNING version""",
        (version, job_id, run_id, Jsonb({"posting": material, "profile": profile, "mode": mode,
                                       "namespace": evidence_namespace(profile["facts"], mode)})),
    ).fetchone()
    return bool(inserted)


def record_status(conn, job_id: str, status: str):
    old = conn.execute("SELECT status FROM jobs WHERE id=%s FOR UPDATE", (job_id,)).fetchone()
    if old is None:
        return False
    if old["status"] != status:
        conn.execute("UPDATE jobs SET status=%s, updated_at=now() WHERE id=%s", (status, job_id))
        conn.execute("INSERT INTO application_events(job_id,status) VALUES (%s,%s)", (job_id, status))
    return True


def update_application(conn, job_id: str, request, *, demo=False):
    old = conn.execute(
        "SELECT status FROM jobs WHERE id=%s AND COALESCE((posting->'raw'->>'demo')::boolean,false)=%s FOR UPDATE",
        (job_id, demo),
    ).fetchone()
    if old is None:
        return False
    if request.model_fields_set & {"next_action", "follow_up_on"}:
        conn.execute(
            """UPDATE jobs SET next_action=CASE WHEN %s THEN %s ELSE next_action END,
               follow_up_on=CASE WHEN %s THEN %s ELSE follow_up_on END WHERE id=%s""",
            ("next_action" in request.model_fields_set, request.next_action,
             "follow_up_on" in request.model_fields_set, request.follow_up_on, job_id),
        )
    if request.status is not None and old["status"] != request.status:
        record_status(conn, job_id, request.status)
    return request.status or old["status"]


def settle_run(conn, run_id):
    row = conn.execute("SELECT kind,sources FROM runs WHERE id=%s FOR UPDATE", (run_id,)).fetchone()
    if not row:
        return
    pending = conn.execute(
        "SELECT count(*) AS n FROM assessments WHERE run_id=%s AND state IN ('queued','running')", (run_id,),
    ).fetchone()["n"]
    failures = any(x.get("state") == "error" for x in row["sources"])
    if row["kind"] in ("search", "live", "demo") and not row["sources"]:
        failures = True
    failures |= bool(conn.execute(
        "SELECT 1 FROM discovery_leads WHERE run_id=%s AND state='board_unavailable' LIMIT 1", (run_id,),
    ).fetchone())
    failures |= bool(conn.execute(
        "SELECT 1 FROM assessments WHERE run_id=%s AND state='error' LIMIT 1", (run_id,),
    ).fetchone())
    state = "screening" if pending else ("partial" if failures else "complete")
    error = "Some sources or assessments failed." if failures else None
    conn.execute("""UPDATE runs SET state=%s,finished_at=CASE WHEN %s='screening' THEN NULL ELSE now() END,
        lease_until=NULL,error=%s WHERE id=%s""", (state, state, error, run_id))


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


JOB_COLUMNS = """
       j.id,j.title,j.company,j.url,j.posting->>'location' AS location,
       j.posting->>'salary' AS salary,j.status,j.updated_at,j.next_action,j.follow_up_on,
       j.posting->>'application_url' AS application_url,
       (SELECT e.recorded_at FROM application_events e WHERE e.job_id=j.id AND e.status=j.status
        ORDER BY e.id DESC LIMIT 1) AS status_changed_at,
       CASE WHEN COALESCE(j.posting#>>'{raw,publishedAt}',j.posting#>>'{raw,first_published}') ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T'
        AND pg_input_is_valid(
           COALESCE(j.posting#>>'{raw,publishedAt}',j.posting#>>'{raw,first_published}'), 'timestamptz'
       ) THEN COALESCE(j.posting#>>'{raw,publishedAt}',j.posting#>>'{raw,first_published}')::timestamptz END AS posted_at,
       (SELECT min(r.created_at) FROM assessments seen JOIN runs r ON r.id=seen.run_id
        WHERE seen.job_id=j.id) AS found_at,
       CASE WHEN a.state IN ('queued','running','error') THEN a.state
            ELSE COALESCE(a.result->>'outcome', a.state, 'unassessed') END AS outcome,
       COALESCE(a.result->>'reason', a.error, '') AS reason,
       COALESCE(a.state='review', false) AS review_pending,
       EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board) AS on_board
"""
JOB_JOIN = "FROM jobs j LEFT JOIN assessments a ON a.version=j.current_version"
JOB_QUERY = f"SELECT {JOB_COLUMNS} {JOB_JOIN}"
