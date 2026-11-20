"""Run against a disposable pgvector database via ROLEWATCH_TEST_DB_URL."""
import os
from contextlib import nullcontext
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from rolewatch import exa, worker
from rolewatch.api import app
from rolewatch.store import db, digest, enqueue_run, initialize, record_status, settle_run, version_posting
from rolewatch.worker import claim, source_run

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


def test_discovery_worker_handoff_resumes_and_deduplicates(monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    monkeypatch.delenv("ROLEWATCH_MODEL", raising=False)
    initialize()
    with db() as conn:
        # Exercise migration from the constraint installed by the previous release.
        conn.execute("ALTER TABLE runs DROP CONSTRAINT runs_kind_check")
        conn.execute("ALTER TABLE runs ADD CONSTRAINT runs_kind_check CHECK (kind IN ('demo', 'live'))")

    url = "https://jobs.ashbyhq.com/fixture/exact"
    leads = [
        {"url": url, "title": "Exact opening", "highlight": "Own production agent workflows."},
        {"url": "https://jobs.ashbyhq.com/fixture/stale", "title": "Stale opening", "highlight": ""},
        {"url": "https://custom.example/careers/job", "title": "Custom careers site", "highlight": ""},
    ]
    posting = {
        "key": "ashby:api.ashbyhq.com:fixture:exact", "title": "AI Engineer", "company": "Fixture",
        "url": url, "location": "Brazil remote", "description": "Own production agent workflows.",
        "salary": "Not disclosed", "countries": ["BR"], "location_scope": "brazil",
        "required_languages": [], "salary_usd_max": None, "raw": {"id": "exact"},
    }
    searches, boards = [], []

    def search(query):
        searches.append(query)
        assert "Brazil" in query
        return leads, 0.007

    def collect(board):
        boards.append(board["url"])
        return [posting]

    monkeypatch.setattr(exa, "QUERIES", (("first", "query one"), ("second", "query two")))
    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(exa, "collect", collect)

    with TestClient(app) as client:
        response = client.post("/api/runs", json={"kind": "discovery"})
        assert response.status_code == 202
        run_id = response.json()["id"]
        with db() as conn:
            run = claim(conn, "runs")
        exa.discovery_run(run)
        first = client.get("/api/runs").json()[0]
        assert first["id"] == run_id
        assert (first["state"], first["seen"], first["new_versions"]) == ("complete", 3, 1)
        assert first["pending_assessments"] == 1
        assert len(searches) == 2 and len(boards) == 1
        by_state = {lead["state"]: lead for lead in client.get("/api/discovery").json()}
        assert set(by_state) == {"verified", "not_listed", "manual"}
        job_id = by_state["verified"]["job_id"]
        assert job_id == digest(posting["key"])[:24]
        assert by_state["manual"]["job_id"] is None
        with db() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()
            record_status(conn, job_id, "Submitted")
        # A reclaimed run uses stored receipts and never repeats searches or board verification.
        exa.discovery_run(run)
        assert len(searches) == 2 and len(boards) == 1
        with db() as conn:
            next_id = enqueue_run(conn, "discovery")
        with db() as conn:
            next_run = claim(conn, "runs")
        assert next_run["id"] == next_id
        exa.discovery_run(next_run)
        assert client.get("/api/runs").json()[0]["new_versions"] == 0
        assert client.get("/api/jobs/" + job_id).json()["status"] == "Submitted"


def test_search_combines_watched_boards_and_unique_exa_leads_without_network(monkeypatch):
    from fastapi.testclient import TestClient
    from rolewatch import worker

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    monkeypatch.delenv("ROLEWATCH_MODEL", raising=False)
    monkeypatch.setenv("EXA_API_KEY", "stub")
    initialize()
    suffix = digest("combined-workflow-test")[:8]
    url = f"https://jobs.ashbyhq.com/fixture/req-{suffix}"
    posting = {
        "key": f"ashby:fixture:{suffix}", "title": "Workflow fixture", "company": "Fixture",
        "url": url, "location": "Brazil remote", "description": "Own a production workflow.",
        "salary": "Not disclosed", "countries": ["BR"], "location_scope": "brazil",
        "required_languages": [], "salary_usd_max": None, "raw": {"id": f"req-{suffix}"},
    }
    monkeypatch.setattr(worker, "collect", lambda _source: [posting])
    monkeypatch.setattr(exa, "collect", lambda _source: [posting])
    monkeypatch.setattr(exa, "QUERIES", (("first", "first query"), ("second", "second query")))
    monkeypatch.setattr(exa, "search", lambda _query: ([
        {"url": url, "title": "Workflow fixture", "highlight": "Own a production workflow."},
    ], 0.0))

    with TestClient(app) as client:
        run_id = client.post("/api/runs", json={"kind": "search"}).json()["id"]
        with db() as conn:
            run = claim(conn, "runs")
        assert str(run["id"]) == run_id
        source_run(run, finalize=False)
        with db() as conn:
            current = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()
        exa.discovery_run(current, finalize=False)
        with db() as conn:
            settle_run(conn, run_id)

        result = next(row for row in client.get("/api/runs").json() if row["id"] == run_id)
        assert result["kind"] == "search"
        assert result["phase"] == "screening"
        assert result["seen"] == sum(source["seen"] for source in result["sources"] if not source["id"].startswith("exa:")) + 1
        assert result["new_versions"] == 1
        assert result["pending_assessments"] == 1
        assert result["current_assessment"] is None
        assert result["source_failures"] == []
        assert len(client.get("/api/discovery").json()) == 1

        with db() as conn:
            conn.execute("UPDATE assessments SET state='running' WHERE run_id=%s", (run_id,))
        result = next(row for row in client.get("/api/runs").json() if row["id"] == run_id)
        assert result["current_assessment"] == {"title": "Workflow fixture", "company": "Fixture"}
