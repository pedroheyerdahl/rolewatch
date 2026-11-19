"""Postgres persistence for sources, posting versions, and user actions."""
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .retrieval import local_embedding, vector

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


def version_posting(conn, posting: dict, profile: dict, mode: str, run_id) -> bool:
    """Insert one assessment per material version and profile/policy context."""
    from .retrieval import embedding_mode

    job_id = digest(posting["key"])[:24]
    # Raw ATS representations include display markup and volatile fetch metadata.
    material = {key: value for key, value in posting.items() if key != "raw"}
    model = os.getenv("ROLEWATCH_MODEL", "") if mode == "model" else ""
    verifier = os.getenv("ROLEWATCH_VERIFY_MODEL", "") if mode == "model" else ""
    version = digest([material, profile, POLICY, mode, model, verifier, embedding_mode(mode)])
    current = conn.execute("SELECT current_version,status FROM jobs WHERE id=%s FOR UPDATE", (job_id,)).fetchone()
    if current and current["current_version"] == version:
        if current["status"] != "Not applied yet" or conn.execute(
            "SELECT 1 FROM assessments WHERE version=%s", (version,),
        ).fetchone():
            return False
    conn.execute(
        """INSERT INTO jobs(id,title,company,url,current_version,posting)
           VALUES (%s,%s,%s,%s,%s,%s)
           ON CONFLICT (id) DO UPDATE SET title=excluded.title,company=excluded.company,
           url=excluded.url,current_version=excluded.current_version,posting=excluded.posting,updated_at=now()""",
        (job_id, posting["title"], posting["company"], posting["url"], version, Jsonb(posting)),
    )
    conn.execute(
        """INSERT INTO posting_index(job_id,content,embedding) VALUES (%s,%s,%s::vector)
           ON CONFLICT(job_id) DO UPDATE SET content=excluded.content,embedding=excluded.embedding""",
        (job_id, posting["title"], vector(local_embedding(posting["title"] + " " + posting["description"]))),
    )
    if current and current["status"] != "Not applied yet":
        return False
    inserted = conn.execute(
        """INSERT INTO assessments(version,job_id,run_id,input) VALUES (%s,%s,%s,%s)
           ON CONFLICT DO NOTHING RETURNING version""",
        (version, job_id, run_id, Jsonb({"posting": material, "profile": profile, "mode": mode,
                                       "namespace": digest([profile, mode, embedding_mode(mode)])})),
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


JOB_COLUMNS = """
       j.id,j.title,j.company,j.url,j.posting->>'location' AS location,
       j.posting->>'salary' AS salary,j.status,j.updated_at,
       CASE WHEN a.state IN ('queued','running','error') THEN a.state
            ELSE COALESCE(a.result->>'outcome', a.state, 'unassessed') END AS outcome,
       COALESCE(a.result->>'reason', a.error, '') AS reason,
       COALESCE(a.state='review', false) AS review_pending,
       EXISTS (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board) AS on_board
"""
JOB_JOIN = "FROM jobs j LEFT JOIN assessments a ON a.version=j.current_version"
JOB_QUERY = f"SELECT {JOB_COLUMNS} {JOB_JOIN}"
