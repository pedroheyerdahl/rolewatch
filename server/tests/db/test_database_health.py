import json
import os
import shutil
import subprocess
from pathlib import Path

import psycopg
import pytest


@pytest.mark.skipif(shutil.which("psql") is None, reason="the database health report requires psql")
@pytest.mark.parametrize("row_count", [0, 4096])
def test_database_health_reports_same_named_tables_separately(unmigrated_database, operator_url, row_count):
    url = os.environ["DATABASE_URL"]
    with psycopg.connect(url) as conn:
        conn.execute("CREATE SCHEMA rolewatch_control")
        conn.execute("CREATE SCHEMA rolewatch_index")
        conn.execute("CREATE TABLE rolewatch_control.workspaces (id integer)")
        conn.execute("CREATE TABLE public.sources (id integer)")
        conn.execute("CREATE TABLE rolewatch_index.sources (id integer PRIMARY KEY)")
        conn.execute("INSERT INTO public.sources SELECT generate_series(1, %s)", (row_count,))
        conn.execute("INSERT INTO rolewatch_index.sources SELECT generate_series(1, %s)", (row_count // 2,))
        sizes = conn.execute("""
            SELECT n.nspname, c.relname, pg_table_size(c.oid) + pg_indexes_size(c.oid), pg_indexes_size(c.oid)
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind = 'r' AND n.nspname IN ('public', 'rolewatch_control', 'rolewatch_index')
            ORDER BY 3 DESC, 1, 2
        """).fetchall()

    root = Path(__file__).resolve().parents[3]
    result = subprocess.run(
        ["psql", "-X", "-qAt", "-d", operator_url(), "-f", "ops/database-health.sql"],
        cwd=root, capture_output=True, text=True, check=True, timeout=20,
    )
    tables = json.loads(result.stdout)["largest_tables"]
    assert [
        (table["schema"], table["name"], table["total_bytes"], table["index_bytes"])
        for table in tables
    ] == sizes
