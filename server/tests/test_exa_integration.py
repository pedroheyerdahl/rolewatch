"""Run against a disposable pgvector database via ROLEWATCH_TEST_DB_URL."""
import os
from contextlib import nullcontext
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from rolewatch import exa, worker
from rolewatch.api import app
from rolewatch.store import db, digest, enqueue_run, initialize, settle_run, version_posting
from rolewatch.worker import claim

pytestmark = pytest.mark.skipif(not os.getenv("ROLEWATCH_TEST_DB_URL"), reason="requires a disposable Postgres database")


def test_scheduled_slots_run_exa_once_and_wait_for_an_active_search(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    monkeypatch.setenv("EXA_API_KEY", "fixture-key")
    zone = ZoneInfo("America/Sao_Paulo")
    morning = datetime(2026, 11, 19, 8, tzinfo=zone)
    evening = morning.replace(hour=19)
    started_at = morning - timedelta(hours=1)
    times = [time(8), time(19)]
    with db() as conn:
        conn.execute("""CREATE TEMP TABLE runs (id uuid PRIMARY KEY, kind text, state text DEFAULT 'queued',
                        created_at timestamptz DEFAULT '2026-11-19 11:00:00+00', finished_at timestamptz)""")
        monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
        worker.scheduled_run(morning, morning + timedelta(minutes=1), times)
        assert conn.execute("SELECT kind FROM runs").fetchall() == []
        worker.scheduled_run(morning, started_at, times)
        worker.scheduled_run(evening, started_at, times)
        assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]
        conn.execute("UPDATE runs SET state='complete',finished_at=created_at")
        conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 22:00:00+00'")
        worker.scheduled_run(evening, started_at, times)
        conn.execute("UPDATE runs SET state='complete',finished_at=created_at")
        worker.scheduled_run(evening, started_at, times)
        assert conn.execute("SELECT kind FROM runs ORDER BY created_at").fetchall() == [
            {"kind": "search"}, {"kind": "live"},
        ]


def test_location_formatting_reuses_the_assessment_but_eligibility_changes_reopen_it(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    posting = {"key": "fixture:version", "company": "Fixture", "title": "AI Engineer",
               "url": "https://example.test/job", "location": "Brazil | Remote",
               "countries": ["BR"], "location_scope": "brazil"}
    with db() as conn:
        run_id = enqueue_run(conn, "live")
        profile = conn.execute("SELECT data FROM profile").fetchone()["data"]
        assert version_posting(conn, posting, profile, "manual", run_id)
        job_id = digest(posting["key"])[:24]
        conn.execute("UPDATE assessments SET state='complete' WHERE job_id=%s", (job_id,))
        visible = {**posting, "location": "Remote | Brazil | Brazil", "countries": ["AR", "BR"]}
        assert not version_posting(conn, visible, profile, "manual", run_id)
        assert conn.execute("SELECT posting->>'location' AS name FROM jobs WHERE id=%s",
                            (job_id,)).fetchone()["name"] == visible["location"]
        assert version_posting(conn, {**visible, "location_scope": "unknown"}, profile, "manual", run_id)
        conn.execute("DELETE FROM assessments WHERE job_id=%s", (job_id,))
        conn.execute("DELETE FROM jobs WHERE id=%s", (job_id,))
        conn.execute("DELETE FROM runs WHERE id=%s", (run_id,))


POSTING = {
    "key": "ashby:api.ashbyhq.com:fixture:exact", "title": "AI Engineer", "company": "Fixture",
    "url": "https://jobs.ashbyhq.com/fixture/exact", "location": "Brazil remote",
    "description": "Own production agent workflows.", "salary": "Not disclosed", "countries": ["BR"],
    "location_scope": "brazil", "required_languages": [], "salary_usd_max": None, "raw": {"id": "exact"},
}
LEADS = [
    {"url": POSTING["url"], "title": "Exact opening", "highlight": "Own production agent workflows."},
    {"url": "https://jobs.ashbyhq.com/fixture/stale", "title": "Stale opening", "highlight": ""},
]


@pytest.fixture
def search_stack(monkeypatch):
    """A real database and API with the network replaced by fixed search and board results."""
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    monkeypatch.setenv("EXA_API_KEY", "stub")
    monkeypatch.delenv("ROLEWATCH_MODEL", raising=False)
    calls = {"searches": [], "since": [], "boards": []}

    def search(query, since=None):
        calls["searches"].append(query)
        calls["since"].append(since)
        assert "Brazil" in query
        return LEADS, 0.007

    monkeypatch.setattr(exa, "configured_queries", lambda _profile: [("first", "query one"), ("second", "query two")])
    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(exa, "collect", lambda board: calls["boards"].append(board["url"]) or [POSTING])
    monkeypatch.setattr(worker, "collect", lambda _source: [])
    with TestClient(app) as client:
        with db() as conn:
            conn.execute("UPDATE runs SET state='complete' WHERE state IN ('queued','running','screening')")
        yield client, calls


def start_search(client):
    run_id = client.post("/api/runs", json={"kind": "search"}).json()["id"]
    with db() as conn:
        run = claim(conn, "runs")
    assert str(run["id"]) == run_id
    return run


def test_search_verifies_leads_resumes_from_receipts_and_keeps_application_history(search_stack, monkeypatch):
    client, calls = search_stack
    run = start_search(client)
    worker.process_run(run)
    first = client.get("/api/runs").json()[0]
    assert first["id"] == str(run["id"]) and first["kind"] == "search"
    assert (first["phase"], first["new_versions"], first["pending_assessments"]) == ("screening", 1, 1)
    assert first["current_assessment"] is None and first["source_failures"] == []
    assert len(calls["searches"]) == 2 and len(calls["boards"]) == 1
    job_id = digest(POSTING["key"])[:24]
    with db() as conn:
        leads = conn.execute("SELECT state,job_id FROM discovery_leads WHERE run_id=%s", (run["id"],)).fetchall()
        assert {lead["state"]: lead["job_id"] for lead in leads} == {"verified": job_id, "not_listed": None}
        conn.execute("UPDATE assessments SET state='running' WHERE run_id=%s", (run["id"],))
        stored = conn.execute("SELECT * FROM runs WHERE id=%s", (run["id"],)).fetchone()
    assert client.get("/api/runs").json()[0]["current_assessment"] == {"title": "AI Engineer", "company": "Fixture"}

    # A reclaimed run uses stored receipts and never repeats searches or board verification.
    worker.process_run(stored)
    assert len(calls["searches"]) == 2 and len(calls["boards"]) == 1

    assert client.put("/api/jobs/missing/application", json={"status": "Submitted"}).status_code == 404
    assert client.put(f"/api/jobs/{job_id}/application", json={"status": "Nonsense"}).status_code == 422
    assert client.put(f"/api/jobs/{job_id}/application", json={"status": "Submitted"}).json() == {"status": "Submitted"}
    with db() as conn:
        conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s", (run["id"],))
        settle_run(conn, run["id"])
    # Only a query that already succeeded gets a cutoff. A new one searches without it.
    assert calls["since"] == [None, None]
    monkeypatch.setattr(exa, "configured_queries", lambda _profile: [("first", "query one"), ("third", "query three")])
    worker.process_run(start_search(client))
    assert calls["since"][2] and calls["since"][3] is None
    assert client.get("/api/runs").json()[0]["new_versions"] == 0
    assert client.get("/api/jobs/" + job_id).json()["status"] == "Submitted"
    listed = client.get("/api/jobs/browse", params={"status": "Submitted"}).json()
    assert job_id in {job["id"] for job in listed["jobs"]}


def test_failed_boards_make_the_run_partial_and_a_new_run_retries_failed_assessments(search_stack, monkeypatch):
    client, _ = search_stack

    def unavailable(_board):
        raise OSError("HTTP 503")

    monkeypatch.setattr(exa, "collect", unavailable)
    run = start_search(client)
    worker.process_run(run)
    result = client.get("/api/runs").json()[0]
    assert result["phase"] == "partial"
    assert {"name": "fixture", "error": "HTTP 503"} in result["source_failures"]

    posting = {**POSTING, "key": "fixture:retry", "url": "https://example.test/retry"}
    with db() as conn:
        profile = conn.execute("SELECT data FROM profile").fetchone()["data"]
        assert version_posting(conn, posting, profile, "manual", run["id"])
        assert not version_posting(conn, posting, profile, "manual", run["id"])
        task = claim(conn, "assessments")
        assert task["attempts"] == 1
        conn.execute("UPDATE assessments SET state='error',error='boom' WHERE version=%s", (task["version"],))
        assert version_posting(conn, posting, profile, "manual", run["id"])
        retried = conn.execute("SELECT state,attempts,error FROM assessments WHERE version=%s", (task["version"],)).fetchone()
        assert retried == {"state": "queued", "attempts": 0, "error": None}
        conn.execute("DELETE FROM assessments WHERE version=%s", (task["version"],))
        conn.execute("DELETE FROM jobs WHERE id=%s", (task["job_id"],))
