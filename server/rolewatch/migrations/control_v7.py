"""Adopt the former local schema without copying or rewriting workspace data."""
from psycopg import sql

from ..config import LOCAL_SUBJECT, LOCAL_WORKSPACE_ID

TABLES = (
    "application_events", "application_skill_analysis", "assessments",
    "checkpoint_blobs", "checkpoint_migrations", "checkpoint_writes", "checkpoints", "decision_feedback",
    "discovery_leads", "employer_exclusions", "inbox_revision", "job_sources", "jobs",
    "known_jobs", "profile", "run_postings", "runs", "schema_migrations", "screening_usage", "sources",
)


def migrate(conn):
    if not conn.execute("""
        SELECT to_regclass('public.profile') IS NOT NULL
           AND to_regclass('public.schema_migrations') IS NOT NULL AS legacy
    """).fetchone()["legacy"]:
        return
    workspace = sql.Identifier(f"rw_{LOCAL_WORKSPACE_ID.hex}")
    conn.execute("INSERT INTO rolewatch_control.workspaces(id, auth_subject) VALUES (%s, %s)",
                 (LOCAL_WORKSPACE_ID, LOCAL_SUBJECT))
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(workspace))
    # PostgreSQL moves each table's indexes, constraints, and owned sequences with it.
    for name in TABLES:
        conn.execute(sql.SQL("ALTER TABLE IF EXISTS {} SET SCHEMA {}").format(
            sql.Identifier("public", name), workspace,
        ))
