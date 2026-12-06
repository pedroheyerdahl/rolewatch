"""Install the shared schema and copy data from the last schema-per-workspace release."""
from pathlib import Path

from psycopg import sql

PREVIOUS_RELEASE = "rolewatch-workspace-schema-v26"
TABLES = (
    "jobs", "runs", "application_events", "application_skill_analysis", "assessments",
    "decision_feedback", "discovery_leads", "employer_exclusions", "inbox_revision",
    "job_sources", "profile", "run_postings", "screening_usage", "sources",
)


def migrate(conn, version: int):
    baseline = Path(__file__).with_name("baseline.sql").read_text()
    if version == 0 and not conn.execute(
        """SELECT to_regclass('public.schema_migrations') IS NOT NULL
               OR to_regclass('rolewatch_control.workspaces') IS NOT NULL AS legacy"""
    ).fetchone()["legacy"]:
        conn.execute(baseline)
        return
    if version != 7:
        raise RuntimeError(f"Deploy {PREVIOUS_RELEASE} and run its database migration first.")

    # Run outside Railway's pre-deploy window. The caller holds the migration lock to commit.
    conn.execute("SET LOCAL statement_timeout = 0")
    old_workspaces = []
    conn.execute("""LOCK TABLE rolewatch_control.workspaces,
        rolewatch_control.provider_usage IN ACCESS EXCLUSIVE MODE""")
    for row in conn.execute("SELECT id FROM rolewatch_control.workspaces ORDER BY id"):
        workspace = row["id"]
        schema = f"rw_{workspace.hex}"
        ledger = sql.Identifier(schema, "schema_migrations")
        present = conn.execute("SELECT to_regclass(%s) IS NOT NULL AS present",
                               (f"{schema}.schema_migrations",)).fetchone()["present"]
        current = conn.execute(sql.SQL("SELECT max(version) AS version FROM {}").format(
            ledger)).fetchone()["version"] if present else None
        if not current or current < 26:
            raise RuntimeError(f"Workspace {workspace} needs schema version 26. "
                               f"Deploy {PREVIOUS_RELEASE} and run its database migration first.")
        if current != 26:
            raise RuntimeError(f"Workspace {workspace} has schema version {current}, expected 26.")
        tables = sql.SQL(", ").join(sql.Identifier(schema, name) for name in (*TABLES, "schema_migrations"))
        conn.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(tables))
        old_workspaces.append((workspace, schema, tables))

    conn.execute(baseline)

    # Columns can have different physical orders. The baseline computes generated columns again.
    columns = conn.execute("""
        SELECT table_name, array_agg(column_name::text ORDER BY ordinal_position) AS names
        FROM information_schema.columns
        WHERE table_schema='public' AND table_name=ANY(%s)
          AND column_name<>'workspace_id' AND is_generated='NEVER'
        GROUP BY table_name
    """, (list(TABLES),)).fetchall()
    columns_by_table = {
        row["table_name"]: sql.SQL(", ").join(map(sql.Identifier, row["names"])) for row in columns
    }
    for workspace, schema, _ in old_workspaces:
        counts = []
        for table in TABLES:
            source = sql.Identifier(schema, table)
            target = sql.Identifier("public", table)
            conn.execute(sql.SQL("""
                INSERT INTO {target} (workspace_id, {fields}) OVERRIDING SYSTEM VALUE
                SELECT %s, {fields} FROM {source}
            """).format(source=source, target=target, fields=columns_by_table[table]), (workspace,))
            before = conn.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(source)).fetchone()["n"]
            after = conn.execute(sql.SQL("SELECT count(*) AS n FROM {} WHERE workspace_id=%s").format(
                target), (workspace,)).fetchone()["n"]
            if before != after:
                raise RuntimeError(f"Workspace {workspace}: {table} row count {before} != {after}.")
            counts.append(f"{table}={before}")
        print(f"Verified row counts for {workspace} in old and shared tables: {', '.join(counts)}", flush=True)

    conn.execute("""
        UPDATE assessments a SET error=reasons.code
        FROM (VALUES
            ('Daily screening limit reached. Screening resumes at 00:00 UTC.', 'account_screening'),
            ('This workspace reached its daily openai call limit. Try again after midnight UTC.', 'account_openai'),
            ('Rolewatch reached its daily openai call limit. Try again after midnight UTC.', 'shared_openai')
        ) AS reasons(message, code)
        WHERE a.error=reasons.message;

        UPDATE rolewatch_control.provider_usage
        SET estimated_dollars = COALESCE(estimated_dollars, 0) + openai_estimated_dollars
        WHERE openai_estimated_dollars IS NOT NULL;
        ALTER TABLE rolewatch_control.provider_usage DROP COLUMN openai_estimated_dollars;

        SELECT setval('application_events_id_seq', COALESCE(max(id), 1), max(id) IS NOT NULL)
        FROM application_events;
        SELECT setval('decision_feedback_id_seq', COALESCE(max(id), 1), max(id) IS NOT NULL)
        FROM decision_feedback;
    """)

    conn.execute(sql.SQL("ANALYZE {}").format(
        sql.SQL(", ").join(sql.Identifier("public", name) for name in TABLES)))
    for _, schema, tables in old_workspaces:
        # Old evaluation samples have no runtime readers. The v26 backup retains them.
        conn.execute(sql.SQL("DROP TABLE IF EXISTS {}, {}").format(
            sql.Identifier(schema, "baseline_items"), sql.Identifier(schema, "baseline_samples")))
        conn.execute(sql.SQL("DROP TABLE {}").format(tables))
        conn.execute(sql.SQL("DROP SCHEMA {}").format(sql.Identifier(schema)))
    conn.execute("DROP TABLE rolewatch_control.migration_targets")
    conn.execute("DELETE FROM rolewatch_control.schema_migrations")
