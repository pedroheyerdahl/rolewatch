"""Apply versioned storage migrations during a Rolewatch release."""

import argparse
from pathlib import Path

from .store import _workspace_path, db


def migrate_assessment_profiles(conn):
    conn.execute(Path(__file__).with_name("schema.sql").read_text())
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


MIGRATIONS = {"001-assessment-profiles": migrate_assessment_profiles}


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
