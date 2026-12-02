import import_tracker
from import_tracker import apply, prepare

import pytest

pytestmark = pytest.mark.db


def test_reimport_updates_an_existing_untouched_job_without_overwriting_edits(monkeypatch, conn):
    from contextlib import nullcontext
    from rolewatch.store import record_status

    monkeypatch.setattr(import_tracker, "db", lambda: nullcontext(conn))
    row, = prepare([{"A": "Acme", "B": "Existing Engineer", "D": "Submitted",
                     "url": "https://job-boards.greenhouse.io/acme/jobs/8134357"}])
    conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
        VALUES (%s,%s,%s,%s,'original','{}')""", (row["id"], row["title"], row["company"], row["url"]))
    assert apply([row], (), (), (), dry_run=False)["statuses_updated"] == 1
    assert apply([row], (), (), (), dry_run=False)["statuses_updated"] == 0
    assert conn.execute("SELECT status,current_version FROM jobs WHERE id=%s", (row["id"],)).fetchone() == {
        "status": "Submitted", "current_version": "original",
    }
    record_status(conn, row["id"], "Not applied yet")
    assert apply([row], (), (), (), dry_run=False)["statuses_updated"] == 0
