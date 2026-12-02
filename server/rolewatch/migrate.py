"""Apply versioned storage migrations during a Rolewatch release."""

import argparse
from pathlib import Path

from psycopg.types.json import Jsonb

from .baseline import HISTORY
from .collector import _description, ats_lead
from .store import POSTING_DESCRIPTION_FIELDS, _workspace_path, db


def migrate_assessment_profiles(conn):
    conn.execute("""
        INSERT INTO assessment_profiles(id,data)
        SELECT sha256(convert_to(serialized, 'UTF8')), serialized::jsonb
        FROM (SELECT DISTINCT (input->'profile')::text AS serialized
              FROM assessments WHERE input ? 'profile') profiles
        ON CONFLICT DO NOTHING
    """)
    updated = conn.execute("""
        UPDATE assessments
        SET profile_snapshot_id=sha256(convert_to((input->'profile')::text, 'UTF8')), input=input - 'profile'
        WHERE input ? 'profile'
    """).rowcount
    if not conn.execute("""
        SELECT 1 FROM pg_constraint WHERE conrelid='assessments'::regclass
        AND conname='assessment_input_without_profile'
    """).fetchone():
        conn.execute("""
            ALTER TABLE assessments ADD CONSTRAINT assessment_input_without_profile
            CHECK (NOT (input ? 'profile'))
        """)
    return updated


def migrate_posting_payloads(conn):
    rows = conn.execute(HISTORY + """
        SELECT h.version,j.posting->'raw' AS raw,a.input->'posting'->>'url' AS url
        FROM history h JOIN jobs j ON j.id=h.id AND j.current_version=h.version
        JOIN assessments a ON a.version=h.version
        WHERE jsonb_typeof(j.posting->'raw')='object' AND j.posting->'raw' <> '{}'::jsonb
    """)
    with conn.cursor() as cursor:
        cursor.executemany("INSERT INTO baseline_ats_inputs(version,raw) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                           [(row["version"], Jsonb(row["raw"])) for row in rows if row["url"] and ats_lead(row["url"])])
    # Re-screening previously re-derived Ashby text from raw data. Save that text before removing its source.
    descriptions = {}
    for job in conn.execute("""
        SELECT id,posting->>'description' AS description,posting->'raw' AS raw FROM jobs
        WHERE starts_with(posting->>'key', 'ashby:')
          AND (posting#>>'{raw,descriptionPlain}' <> '' OR posting#>>'{raw,descriptionHtml}' <> '')
    """):
        description = _description("ashby", job["raw"])
        if description and description != job["description"]:
            descriptions[job["id"]] = description

    fields = list(POSTING_DESCRIPTION_FIELDS)
    return conn.execute("""
        UPDATE jobs SET posting=jsonb_set(posting,'{raw}',(posting->'raw') - %s::text[])
            || CASE WHEN descriptions ? jobs.id THEN jsonb_build_object('description', descriptions->jobs.id)
                    ELSE '{}'::jsonb END
        FROM (VALUES (%s::jsonb)) AS reconciled(descriptions)
        WHERE jsonb_typeof(posting->'raw')='object' AND posting->'raw' ?| %s::text[]
          AND ((jsonb_typeof(posting->'description')='string' AND posting->>'description' <> '')
               OR descriptions ? jobs.id)
    """, (fields, Jsonb(descriptions), fields)).rowcount


MIGRATIONS = {
    "001-assessment-profiles": migrate_assessment_profiles,
    "002-posting-payloads": migrate_posting_payloads,
}


def migrate(version, expected_database):
    with db() as conn:
        if conn.info.dbname != expected_database:
            raise RuntimeError(f"Expected database {expected_database!r}; connected to {conn.info.dbname!r}")
        if not conn.execute("SELECT pg_try_advisory_xact_lock(111918) AS idle").fetchone()["idle"]:
            raise RuntimeError("Stop the Rolewatch worker before migrating its database")
        conn.execute("SELECT pg_advisory_xact_lock(111916)")
        if conn.execute("SELECT to_regclass('rolewatch_control.workspaces') AS relation").fetchone()["relation"]:
            paths = [_workspace_path(row["id"]) for row in conn.execute(
                "SELECT id FROM rolewatch_control.workspaces ORDER BY id"
            )]
        else:
            paths = ["public"]
        updated = 0
        for path in paths:
            conn.execute("SELECT set_config('search_path', %s, true)", (path,))
            if not conn.execute("SELECT to_regclass('assessments') AS relation").fetchone()["relation"]:
                raise RuntimeError(f"Missing Rolewatch assessments in {path}")
            conn.execute("CREATE TABLE IF NOT EXISTS storage_migrations (version text PRIMARY KEY)")
            if conn.execute("""INSERT INTO storage_migrations(version) VALUES (%s)
                               ON CONFLICT DO NOTHING RETURNING version""", (version,)).fetchone():
                conn.execute(Path(__file__).with_name("schema.sql").read_text())
                updated += MIGRATIONS[version](conn)
        return updated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", choices=MIGRATIONS)
    parser.add_argument("--expect-database", required=True)
    args = parser.parse_args()
    print(f"Migrated {migrate(args.version, args.expect_database)} rows")


if __name__ == "__main__":
    main()
