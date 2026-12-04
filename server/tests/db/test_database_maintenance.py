import json
import subprocess
from pathlib import Path

import psycopg

from rolewatch import store


def test_backup_maintenance_reclaims_bloated_checkpoints_without_waiting_for_busy_tables(disposable_database):
    script = Path(__file__).resolve().parents[3] / "ops" / "backup" / "compact-checkpoints.sql"
    database_url = store.database_url()

    def compact(volume_bytes=5_000_000_000):
        return subprocess.run(
            ["psql", "-X", "-qAt", "--dbname", database_url, "--set", f"volume_bytes={volume_bytes}",
             "--file", script],
            check=True, capture_output=True, text=True, timeout=40,
        ).stdout

    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("CREATE UNLOGGED TABLE checkpoint_blobs (thread_id integer PRIMARY KEY, blob bytea)")
        conn.execute("ALTER TABLE checkpoint_blobs ALTER COLUMN blob SET STORAGE EXTERNAL")
        conn.execute("""INSERT INTO checkpoint_blobs
                        SELECT thread, repeat('x',65536)::bytea FROM generate_series(1,1200) AS thread""")
        conn.execute("DELETE FROM checkpoint_blobs WHERE thread_id>1")
        conn.execute("VACUUM (TRUNCATE false) checkpoint_blobs")
        before, = conn.execute("SELECT pg_total_relation_size('checkpoint_blobs')").fetchone()
        assert before >= 64 * 1024**2

        assert "insufficient estimated volume headroom" in compact(volume_bytes=1024**3)
        with conn.transaction():
            conn.execute("SELECT 1 FROM checkpoint_blobs")
            assert json.loads(compact())["bytes_reclaimed"] == 0

        result = json.loads(compact())
        assert result["bytes_reclaimed"] > before * 0.9
        assert conn.execute("SELECT thread_id, length(blob) FROM checkpoint_blobs").fetchall() == [(1, 65536)]
        assert json.loads(compact())["tables_considered"] == 0
