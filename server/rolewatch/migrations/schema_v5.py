"""Move existing workspace data to the current settings and identity formats."""
from pathlib import Path

from psycopg.types.json import Jsonb


def migrate(conn):
    from ..store import identity_keys, remember_identities

    conn.execute(Path(__file__).with_suffix(".sql").read_text())
    migrate_assessments(conn)
    migrate_resume_facts(conn)
    for posting in conn.execute("""SELECT id,url,company,title,identity_keys,posting->>'key' AS key,
                                          posting->>'application_url' AS application_url
                                   FROM jobs WHERE duplicate_of IS NULL AND posting->>'key' IS NOT NULL
                                     AND NOT (posting @> '{"raw":{"demo":true}}')"""):
        saved_keys = posting.pop("identity_keys") or []
        missing = [key for key in identity_keys(posting) if key.startswith("uuid:") and key not in saved_keys]
        if missing:
            remember_identities(conn, posting["id"], missing)


def migrate_assessments(conn):
    from ..config import SEARCH_MODEL
    from ..screening_runs import settle_run
    from ..store import digest

    # Fence the v4 worker, which can still hold a copy of the old profile in memory.
    conn.execute("LOCK TABLE assessments IN SHARE ROW EXCLUSIVE MODE")
    rows = conn.execute("""SELECT a.version,a.job_id,a.run_id,a.state,a.review,a.input,
                                  converted.criteria,j.current_version,j.status
                           FROM assessments a JOIN jobs j ON j.id=a.job_id
                           CROSS JOIN LATERAL (SELECT pg_temp.rolewatch_v5_criteria(
                               a.input#>'{profile,criteria}') AS criteria) converted
                           WHERE a.input#>'{profile,criteria}' IS DISTINCT FROM converted.criteria
                           FOR UPDATE OF j,a""")
    runs = set()
    for row in rows:
        envelope = row["input"]
        envelope["profile"]["criteria"] = row["criteria"]
        conn.execute("UPDATE assessments SET input=%s WHERE version=%s", (Jsonb(envelope), row["version"]))
        if (row["state"] not in ("queued", "running") or row["review"] is not None
                or row["status"] != "Not applied yet" or row["current_version"] != row["version"]):
            continue

        # A new thread ID bypasses the old checkpoint even if the v4 worker is still writing it.
        mode = envelope["mode"]
        version = digest([envelope["posting"], envelope["profile"], envelope["policy"],
                          mode, SEARCH_MODEL if mode == "model" else ""])
        conn.execute("""INSERT INTO assessments(version,job_id,run_id,input) VALUES (%s,%s,%s,%s)
                        ON CONFLICT (version) DO UPDATE SET state='queued',attempts=0,error=NULL,retry_at=NULL,
                            run_id=excluded.run_id WHERE assessments.state IN ('error','superseded')""",
                     (version, row["job_id"], row["run_id"], Jsonb(envelope)))
        conn.execute("UPDATE jobs SET current_version=%s WHERE id=%s", (version, row["job_id"]))
        conn.execute("UPDATE assessments SET state='superseded' WHERE version=%s", (row["version"],))
        if row["run_id"]:
            runs.add(row["run_id"])
    for run in runs:
        settle_run(conn, run)
    conn.execute("""ALTER TABLE assessments ADD CONSTRAINT assessment_current_employer_locations CHECK (
        NOT COALESCE(input#>'{profile,criteria,employer_locations}' ?| ARRAY['LATAM', 'EMEA', 'APAC', 'NORTH_AMERICA'], false)
    )""")


def migrate_resume_facts(conn):
    from ..resume import fact_id

    saved = conn.execute("SELECT data FROM profile").fetchone()
    if saved is None:
        return
    profile = saved["data"]
    facts = profile.get("facts", [])
    evidence = profile.get("resume_evidence", [])
    sources = {entry["id"]: entry["source"] for entry in evidence}
    ids = {fact["id"] for fact in facts}
    renamed = {}
    for fact in facts:
        if not fact["id"].startswith("cv-"):
            continue
        source = sources.get(fact["id"]) or fact["text"].partition(": ")[2]
        if not source:
            continue
        identity = fact_id(source)
        if identity in ids:
            continue
        renamed[fact["id"]] = identity
        fact["id"] = identity
        ids.add(identity)
    if renamed:
        for entry in evidence:
            entry["id"] = renamed.get(entry["id"], entry["id"])
        conn.execute("UPDATE profile SET data=%s", (Jsonb(profile),))
