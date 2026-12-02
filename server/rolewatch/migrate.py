"""Upgrade existing workspace data to the compact posting and assessment format."""

from pathlib import Path

from psycopg.types.json import Jsonb

from .baseline import HISTORY
from .collector import _description, _salary, ats_lead
from .store import POSTING_DESCRIPTION_FIELDS, _workspace_path, db


def upgrade_workspace(conn):
    baseline_rows = conn.execute(HISTORY + """
        SELECT h.version,a.input->'posting'->>'url' AS url
        FROM history h JOIN jobs j ON j.id=h.id AND j.current_version=h.version
        JOIN assessments a ON a.version=h.version
        WHERE jsonb_typeof(j.posting->'raw')='object' AND j.posting->'raw' <> '{}'::jsonb
    """)
    versions = [row["version"] for row in baseline_rows if row["url"] and ats_lead(row["url"])]
    conn.execute("""UPDATE assessments a SET baseline_ats_input=j.posting->'raw'
                    FROM jobs j WHERE j.id=a.job_id AND a.version=ANY(%s)""", (versions,))

    # Old saved Ashby postings were re-parsed during re-screening.
    ashby_jobs = conn.execute("""
        SELECT id,posting->>'description' AS description, posting->'salary' AS salary,
               posting->'salary_usd_max' AS salary_usd_max,
               jsonb_build_object('descriptionPlain',posting#>'{raw,descriptionPlain}',
                                  'descriptionHtml',posting#>'{raw,descriptionHtml}',
                                  'compensation',posting#>'{raw,compensation}') AS raw
        FROM jobs WHERE starts_with(posting->>'key', 'ashby:')
        AND jsonb_typeof(posting->'raw')='object' AND posting->'raw' <> '{}'::jsonb
    """)
    updates = []
    for job in ashby_jobs:
        raw = job["raw"]
        salary, maximum = _salary("ashby", raw)
        patch = {"salary": salary, "salary_usd_max": maximum}
        if raw.get("descriptionPlain") or raw.get("descriptionHtml"):
            patch["description"] = _description("ashby", raw) or job["description"]
        patch = {key: value for key, value in patch.items() if value != job[key]}
        if patch:
            updates.append((Jsonb(patch), job["id"]))
    with conn.cursor() as cursor:
        cursor.executemany("UPDATE jobs SET posting=posting || %s WHERE id=%s", updates)

    fields = list(POSTING_DESCRIPTION_FIELDS)
    conn.execute("""
        UPDATE jobs SET posting=jsonb_set(posting,'{raw}',(posting->'raw') - %s::text[])
        WHERE jsonb_typeof(posting->'raw')='object' AND posting->'raw' ?| %s::text[]
          AND jsonb_typeof(posting->'description')='string' AND posting->>'description' <> ''
    """, (fields, fields))
    conn.execute("""
        INSERT INTO assessment_profiles(id,data)
        SELECT sha256(convert_to(serialized, 'UTF8')), serialized::jsonb
        FROM (SELECT DISTINCT (input->'profile')::text AS serialized
              FROM assessments WHERE input ? 'profile') profiles
        ON CONFLICT DO NOTHING;
        UPDATE assessments
        SET profile_snapshot_id=sha256(convert_to((input->'profile')::text, 'UTF8')), input=input - 'profile'
        WHERE input ? 'profile';
        ALTER TABLE assessments ADD CONSTRAINT assessment_input_without_profile CHECK (NOT (input ? 'profile'));
    """)


def migrate(expected_database):
    schema = Path(__file__).with_name("schema.sql").read_text()
    with db() as conn:
        if conn.info.dbname != expected_database:
            raise RuntimeError(f"Expected database {expected_database!r}; connected to {conn.info.dbname!r}")
        if not conn.execute("SELECT pg_try_advisory_xact_lock(111918) AS idle").fetchone()["idle"]:
            raise RuntimeError("Stop the Rolewatch worker before migrating its database")
        conn.execute("SELECT pg_advisory_xact_lock(111916)")
        paths = ["public"]
        if conn.execute("SELECT to_regclass('rolewatch_control.workspaces') AS relation").fetchone()["relation"]:
            paths = [_workspace_path(row["id"]) for row in conn.execute(
                "SELECT id FROM rolewatch_control.workspaces ORDER BY id"
            )]
        upgraded = 0
        for path in paths:
            conn.execute("SELECT set_config('search_path', %s, true)", (path,))
            if not conn.execute("SELECT to_regclass('assessments') AS relation").fetchone()["relation"]:
                raise RuntimeError(f"Missing Rolewatch assessments in {path}")
            if conn.execute("""
                SELECT 1 FROM pg_constraint WHERE conrelid='assessments'::regclass
                AND conname='assessment_input_without_profile'
            """).fetchone():
                continue
            conn.execute(schema)
            upgrade_workspace(conn)
            upgraded += 1
        return upgraded
