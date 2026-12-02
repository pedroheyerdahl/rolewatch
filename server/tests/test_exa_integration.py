"""Run against a disposable pgvector database via ROLEWATCH_TEST_DB_URL."""
import os
from contextlib import nullcontext
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from rolewatch import collector, exa, worker
from rolewatch.api import app
from rolewatch.store import db, digest, enqueue_run, initialize, record_presence, record_status, settle_run, version_posting
from rolewatch.worker import claim

pytestmark = pytest.mark.skipif(not os.getenv("ROLEWATCH_TEST_DB_URL"), reason="requires a disposable Postgres database")


def test_location_backfill_preserves_the_saved_screening(monkeypatch):
    from fastapi.testclient import TestClient
    from psycopg.types.json import Jsonb
    from rolewatch import graph

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    monkeypatch.setenv("ROLEWATCH_MODEL", "stub")
    initialize()
    with db() as conn:
        monkeypatch.setattr("rolewatch.api.db", lambda: nullcontext(conn))
        monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
        posting = {**POSTING, "key": "fixture:location-backfill", "url": "https://example.test/location-backfill",
                   "location": "Mexico", "workplace": "remote", "description": "We hire remotely across Latin America."}
        job_id = digest(posting["key"])[:24]
        run_id = enqueue_run(conn, "live")
        assert version_posting(conn, posting, {"facts": [], "languages": []}, "manual", run_id)
        record_presence(conn, "location-backfill-fixture", [job_id])
        original = {"outcome": "strong", "reason": "Saved recommendation", "location_scope": "brazil"}
        conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s", (Jsonb(original), job_id))
        location = {"arrangement": "remote", "places": ["Latin America"],
                    "evidence": {"quote": posting["description"], "source_url": posting["url"], "fact_ids": []}}
        monkeypatch.setattr(graph, "reviewer", lambda *_: object())
        monkeypatch.setattr(graph, "invoke", lambda _model, _prompt, payload: ({"work_location": {
            "arrangement": "remote", "places": ["Latin America"], "quote": posting["description"], "source": 0,
        } if payload["sources"][0]["url"] == posting["url"] else None}, {}))
        client = TestClient(app)
        assert client.get(f"/api/jobs/{job_id}").json()["location"] == "Remote · Location unclear"
        assert worker.backfill_work_locations() >= 1
        assert worker.backfill_work_locations() == 0
        saved = conn.execute("SELECT state,result FROM assessments WHERE job_id=%s", (job_id,)).fetchone()
        assert saved == {"state": "complete", "result": {**original, "work_location": location}}
        detail = client.get(f"/api/jobs/{job_id}").json()
        assert (detail["location"], detail["location_source"]) == ("Remote · Latin America", posting["url"])
        conn.rollback()


def test_cross_source_opening_preserves_existing_application(monkeypatch):
    from fastapi.testclient import TestClient
    from rolewatch import api
    from rolewatch.collector import _normalize
    from rolewatch.store import backfill_job_identities, ingest_posting, posting_id, record_status

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    direct = {"key": "tracker:turing-application-fixture", "company": "Turing", "title": "Data Engineer",
              "url": "https://careers.turing.com/job/apply/6123400004"}
    board = {"id": "turing-fixture", "kind": "greenhouse", "name": "Turing",
             "url": "https://boards-api.greenhouse.io/v1/boards/turing/jobs"}
    ats = _normalize(board, {"id": 6123400004, "title": "Data Engineer",
                             "absolute_url": "https://job-boards.greenhouse.io/turing/jobs/6123400004"})
    distinct = _normalize(board, {"id": 6123401004, "title": "Data Engineer",
                                  "absolute_url": "https://job-boards.greenhouse.io/turing/jobs/6123401004"})
    profile = {"facts": [], "languages": []}
    with db() as conn:
        run = enqueue_run(conn, "live")
        for posting in (ats, direct):
            assert version_posting(conn, posting, profile, "manual", run)
        conn.execute("UPDATE jobs SET status='Submitted',next_action='Await reply' WHERE id=%s", (posting_id(direct),))
        record_status(conn, posting_id(ats), "Decided not to apply")
        conn.execute("UPDATE assessments SET state='review' WHERE job_id=%s", (posting_id(ats),))
        conn.execute("INSERT INTO job_sources(job_id,source_id) VALUES (%s,%s)", (posting_id(ats), board["id"]))
        backfill_job_identities(conn)
        backfill_job_identities(conn)
        job_id, queued, disposition = ingest_posting(conn, ats, profile, "manual", run)
        assert (job_id, queued, disposition) == (posting_id(direct), False, "tracked")
        assert ingest_posting(conn, distinct, profile, "manual", run)[:2] == (posting_id(distinct), True)
        assert conn.execute("SELECT 1 FROM job_sources WHERE job_id=%s AND source_id=%s AND on_board",
                            (job_id, board["id"])).fetchone()
        monkeypatch.setattr(api, "db", lambda: nullcontext(conn))
        jobs = TestClient(api.app).get("/api/jobs/browse?title=Data+Engineer").json()["jobs"]
        turing = [job for job in jobs if job["company"] == "Turing"]
        assert [(job["id"], job["status"], job["next_action"]) for job in turing] == [
            (posting_id(direct), "Submitted", "Await reply"),
        ]
        conn.rollback()


def test_surviving_alternate_source_refreshes_the_canonical_unapplied_record(monkeypatch):
    from rolewatch.store import ingest_posting, posting_id

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    first = {"key": "ashby:api.ashbyhq.com:survivor:req1", "company": "Employer", "title": "Data Engineer",
             "url": "https://jobs.ashbyhq.com/survivor/req1", "location": "Brazil remote",
             "description": "Own the ingestion platform.", "application_url": "https://apply.test/req1"}
    # A different ATS lists the same opening (shared application link) with changed content.
    second = {**first, "key": "greenhouse:boards-api.greenhouse.io:survivor:900001",
              "url": "https://job-boards.greenhouse.io/survivor/jobs/900001",
              "description": "Own the ingestion platform and on-call rotation."}
    profile = {"facts": [], "languages": []}
    with db() as conn:
        run = enqueue_run(conn, "live")
        canonical, queued, _ = ingest_posting(conn, first, profile, "manual", run)
        assert queued and canonical == posting_id(first)
        job_id, requeued, disposition = ingest_posting(conn, second, profile, "manual", run)
        # Same record, but the changed content from the surviving source re-screens it.
        assert (job_id, requeued, disposition) == (canonical, True, "verified")
        stored = conn.execute("SELECT url,posting->>'description' AS description FROM jobs WHERE id=%s",
                              (canonical,)).fetchone()
        assert stored["url"] == second["url"] and stored["description"] == second["description"]
        conn.rollback()


def test_hacker_news_lead_retries_after_a_transient_board_failure(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    initialize()
    url = "https://jobs.ashbyhq.com/retry-fixture/req"
    posting = {"key": "ashby:api.ashbyhq.com:retry-fixture:req", "title": "AI Engineer", "company": "Retry",
               "url": url, "location": "Brazil remote", "description": "Own agent workflows.",
               "countries": ["BR"], "location_scope": "brazil", "raw": {"id": "req"}}
    monkeypatch.setattr(exa, "hacker_news",
                        lambda previous: ([55], 1, [] if 55 in previous
                                          else [{"url": url, "title": "AI Engineer", "highlight": "", "hn_id": 55}]))
    boards = []
    monkeypatch.setattr(exa, "collect", lambda board, **_: boards.append(board["url"]) or _raise(OSError("HTTP 503")))

    def lead_state(run_id):
        with db() as conn:
            return conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s", (run_id,)).fetchone()

    def fresh_run():
        with db() as conn:
            run_id = enqueue_run(conn, "search")
            return conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()

    first = fresh_run()
    exa.discovery_run(first)
    assert lead_state(first["id"])["state"] == "board_unavailable"

    # The failed story is re-checked next run instead of being skipped as already seen.
    monkeypatch.setattr(exa, "collect", lambda board, **_: boards.append(board["url"]) or [posting])
    second = fresh_run()
    exa.discovery_run(second)
    assert lead_state(second["id"])["state"] == "verified"
    assert len(boards) == 2
    # Clear the committed fixture so the shared disposable database stays isolated.
    with db() as conn:
        job_id = conn.execute("SELECT id FROM jobs WHERE url=%s", (url,)).fetchone()["id"]
        conn.execute("DELETE FROM assessments WHERE job_id=%s", (job_id,))
        conn.execute("DELETE FROM job_sources WHERE job_id=%s", (job_id,))
        conn.execute("DELETE FROM runs WHERE id IN (%s,%s)", (first["id"], second["id"]))
        conn.execute("DELETE FROM jobs WHERE id=%s", (job_id,))


def _raise(exc):
    raise exc


@pytest.mark.parametrize("morning_finished", [False, True])
def test_evening_collection_runs_after_a_morning_search_spans_the_slot(monkeypatch, morning_finished):
    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    monkeypatch.setenv("EXA_API_KEY", "fixture-key")
    zone = ZoneInfo("America/Sao_Paulo")
    morning = datetime(2026, 11, 19, 8, tzinfo=zone)
    evening = morning.replace(hour=19)
    started_at = morning - timedelta(hours=1)
    times = [time(8), time(19)]
    with db() as conn:
        conn.execute("""CREATE TEMP TABLE runs (id uuid PRIMARY KEY, kind text, state text DEFAULT 'queued',
                        created_at timestamptz DEFAULT '2026-11-19 11:00:00+00',
                        collection_started_at timestamptz, finished_at timestamptz)""")
        monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
        worker.scheduled_run(morning, morning + timedelta(minutes=1), times)
        assert conn.execute("SELECT kind FROM runs").fetchall() == []
        worker.scheduled_run(morning, started_at, times)
        worker.scheduled_run(evening, started_at, times)
        assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]
        conn.execute("UPDATE runs SET state=%s,collection_started_at=created_at,finished_at=%s",
                     ("complete" if morning_finished else "screening",
                      evening + timedelta(minutes=20) if morning_finished else None))
        conn.execute("ALTER TABLE runs ALTER COLUMN created_at SET DEFAULT '2026-11-19 22:30:00+00'")
        worker.scheduled_run(evening + timedelta(minutes=30), started_at, times)
        conn.execute("UPDATE runs SET state='complete',collection_started_at=created_at WHERE kind='live'")
        worker.scheduled_run(evening + timedelta(minutes=31), started_at, times)
        assert conn.execute("SELECT kind FROM runs ORDER BY created_at").fetchall() == [
            {"kind": "search"}, {"kind": "live"},
        ]


def test_a_missed_calendar_search_runs_once_after_worker_restart(monkeypatch):
    from rolewatch.schedule import SearchSchedule

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    zone = ZoneInfo("America/Sao_Paulo")
    configured = datetime(2026, 11, 19, 8, tzinfo=zone)
    now = configured.replace(hour=12)
    rule = SearchSchedule(mode="once", date="2026-11-19", times=["09:00"]).stored(configured)
    with db() as conn:
        conn.execute("""CREATE TEMP TABLE runs (
            id uuid PRIMARY KEY, kind text, state text DEFAULT 'queued',
            created_at timestamptz DEFAULT '2026-11-19 15:00:00+00', collection_started_at timestamptz
        )""")
        monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
        worker.scheduled_run(now, now, [], rule)
        conn.execute("UPDATE runs SET state='complete'")
        worker.scheduled_run(now + timedelta(minutes=1), now, [], rule)
        assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]


@pytest.mark.parametrize("settings", [
    {"mode": "interval", "date": "2026-11-19", "times": ["09:15"], "hours": 4},
    {"mode": "cron", "expression": "15 9 * * *"},
])
def test_first_recurring_search_queues_at_the_scheduled_minute(monkeypatch, settings):
    from rolewatch.schedule import SEARCH_ZONE, SearchSchedule

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    saved_at = datetime(2026, 11, 19, 8, tzinfo=SEARCH_ZONE)
    start = saved_at.replace(hour=9, minute=15)
    rule = SearchSchedule(**settings).stored(saved_at)
    with db() as conn:
        conn.execute("""CREATE TEMP TABLE runs (
            id uuid PRIMARY KEY, kind text, state text DEFAULT 'queued',
            created_at timestamptz DEFAULT '2026-11-19 12:15:00+00', collection_started_at timestamptz
        )""")
        monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
        worker.scheduled_run(start - timedelta(seconds=1), saved_at, [], rule)
        assert not conn.execute("SELECT 1 FROM runs").fetchall()
        worker.scheduled_run(start, saved_at, [], rule)
        conn.execute("UPDATE runs SET state='complete'")
        worker.scheduled_run(start + timedelta(seconds=30), saved_at, [], rule)
        assert conn.execute("SELECT kind FROM runs").fetchall() == [{"kind": "search"}]


def test_rescreen_preserves_mixed_workday_locations_for_the_assessment(monkeypatch):
    from rolewatch.graph import facts_gate

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    labels = ["Hybrid, United States", "Remote, Brazil"]
    posting = {**POSTING, "key": "workday:fixture:mixed", "location": " | ".join(labels),
               "location_evidence": " | ".join(labels), "location_scope": "excluded",
               "raw": {"place_labels": labels, "screening_locations": [labels[1]]}}
    profile = {"criteria": {"residence": "US"}, "languages": [], "facts": []}
    with db() as conn:
        run = enqueue_run(conn, "live")
        assert version_posting(conn, posting, profile, "manual", run)
        saved = conn.execute("SELECT input->'posting' AS posting FROM assessments WHERE run_id=%s", (run,)).fetchone()["posting"]
        assert saved["location"] == posting["location"]
        assert saved["location_evidence"] == "Remote, Brazil"
        assert saved["location_scope"] == "unknown"
        assert facts_gate(saved, profile) is None
        conn.rollback()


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
        assert version_posting(conn, {**visible, "location": "Remote", "location_scope": "unknown"}, profile, "manual", run_id)
        conn.execute("DELETE FROM assessments WHERE job_id=%s", (job_id,))
        conn.execute("DELETE FROM jobs WHERE id=%s", (job_id,))
        conn.execute("DELETE FROM runs WHERE id=%s", (run_id,))


@pytest.mark.parametrize("old_workplace_gate", [False, True])
def test_screening_upgrade_revisits_old_workplace_gate_without_reprocessing_other_archives(monkeypatch, old_workplace_gate):
    from psycopg.types.json import Jsonb
    from rolewatch import store

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    posting = {"key": "fixture:archived-geography-policy", "title": "Data Engineer", "company": "Example",
               "url": "https://example.test/archived-geography-policy", "location": "India - Bengaluru"}
    result = {"outcome": "excluded"}
    if old_workplace_gate:
        posting["raw"] = {"workplaceType": "Hybrid"}
        result.update(location_scope="excluded", screening_stage="eligibility", remote_evidence={"quote": "hybrid"})
    profile = {"criteria": {"residence": "BR"}, "facts": [], "languages": []}
    with db() as conn:
        run_id = enqueue_run(conn, "live")
        with monkeypatch.context() as old_policy:
            old_policy.setattr(store, "POLICY", store.PREVIOUS_POLICY)
            assert version_posting(conn, posting, profile, "manual", run_id)
        conn.execute("UPDATE assessments SET state='complete',result=%s WHERE run_id=%s",
                     (Jsonb(result), run_id))
        refresh = enqueue_run(conn, "live")
        assert version_posting(conn, posting, profile, "manual", refresh) is old_workplace_gate
        assert version_posting(conn, {**posting, "location": "Remote, Brazil"}, profile, "manual", refresh)
        conn.rollback()


def test_new_jobs_are_claimed_before_updates_and_run_counts_deduplicate(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    old = {"key": "fixture:incremental-existing", "company": "Fixture", "title": "AI Engineer",
           "url": "https://example.test/work", "description": "Build agent runtimes.",
           "location": "Brazil remote", "location_scope": "brazil"}
    new = {**old, "key": "fixture:incremental-new", "url": "https://example.test/new"}
    old_id, new_id = (digest(p["key"])[:24] for p in (old, new))
    profile = {"facts": [], "languages": [], "criteria": {"skills": ["RAG", "Evaluation"]}}
    with db() as conn:
        first, repeat = (enqueue_run(conn, "demo") for _ in range(2))
        assert version_posting(conn, old, profile, "manual", first)
        conn.execute("UPDATE assessments SET state='complete' WHERE job_id=%s", (old_id,))
        cosmetic = {**old, "url": old["url"] + "?utm_source=board",
                    "application_url": "https://example.test/work/apply-temporary"}
        reordered = {**profile, "criteria": {"skills": ["Evaluation", "RAG"]}}
        assert not version_posting(conn, cosmetic, reordered, "manual", repeat)
        assert conn.execute("SELECT url FROM jobs WHERE id=%s", (old_id,)).fetchone()["url"] == cosmetic["url"]
        assert not version_posting(conn, old, profile, "manual", repeat)
        restored = conn.execute("SELECT url,posting->>'application_url' AS apply FROM jobs WHERE id=%s",
                                (old_id,)).fetchone()
        assert restored == {"url": old["url"], "apply": None}
        assert conn.execute("SELECT disposition FROM run_postings WHERE run_id=%s", (repeat,)).fetchall() == [
            {"disposition": "reused"},
        ]
        changed = {**profile, "criteria": {"skills": ["Agent runtimes"]}}
        assert version_posting(conn, old, changed, "manual", repeat)
        assert version_posting(conn, new, changed, "manual", repeat)
        assert not version_posting(conn, new, changed, "manual", repeat)
        assert conn.execute("""SELECT disposition FROM run_postings WHERE run_id=%s
            ORDER BY disposition""", (repeat,)).fetchall() == [{"disposition": "new"}, {"disposition": "updated"}]
        assert claim(conn, "assessments")["job_id"] == new_id
        assert claim(conn, "assessments")["job_id"] == old_id
        conn.rollback()


def test_worker_collects_between_batches_and_skips_obsolete_versions(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    profile = {"facts": [], "languages": []}
    old = {**POSTING, "key": "fixture:overlap"}
    changed = {**old, "description": "Updated agent runtime work."}
    with db() as conn:
        morning = enqueue_run(conn, "live")
        conn.execute("UPDATE runs SET state='screening' WHERE id=%s", (morning,))
        assert version_posting(conn, old, profile, "manual", morning)
        job_id = digest(old["key"])[:24]
        record_presence(conn, "overlap-test", [job_id])
        evening = enqueue_run(conn, "live")
        run, tasks = worker.claim_work(conn)
        assert run["id"] == evening and run["collection_started_at"] and tasks == []
        assert version_posting(conn, changed, profile, "manual", evening)
        first = claim(conn, "assessments")
        second = claim(conn, "assessments")
        obsolete = first if first["run_id"] == morning else second
        current = second if obsolete is first else first
        assert obsolete["actionable"] is False and current["actionable"] is True
        monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
        worker.assess(obsolete, None)
        assert conn.execute("SELECT state FROM assessments WHERE version=%s",
                            (obsolete["version"],)).fetchone()["state"] == "superseded"
        assert version_posting(conn, old, profile, "manual", evening)
        assert claim(conn, "assessments")["version"] == obsolete["version"]
        conn.rollback()


def test_job_presets_keep_status_filters_combinable_and_skip_history_out_of_applications(monkeypatch):
    from fastapi.testclient import TestClient
    from psycopg.types.json import Jsonb

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    with db() as conn:
        # Use the actual API over one transaction, rolled back when the test ends.
        monkeypatch.setattr("rolewatch.api.db", lambda: nullcontext(conn))
        client = TestClient(app)
        run_id = enqueue_run(conn, "demo")
        locations = {"open": "Remote anywhere", "review": "Remote · Location unclear",
                     "submitted": "Remote · São Paulo / Rio de Janeiro", "skipped": "Remote · Latin America"}
        for name, status in (("open", "Not applied yet"), ("review", "Not applied yet"),
                             ("submitted", "Submitted"), ("skipped", "Decided not to apply")):
            posting = {**POSTING, "key": f"fixture:preset:{name}", "company": "Preset test",
                       "raw": {"demo": True}, "location": "US" if name == "open" else "Mexico", "workplace": "remote"}
            result = {"outcome": "plausible"}
            if name == "submitted":
                result["work_location"] = {"arrangement": "remote", "places": ["São Paulo", "Rio de Janeiro"],
                                           "evidence": {"quote": "Remote from São Paulo or Rio de Janeiro",
                                                        "source_url": "https://example.test/remote-cities"}}
            elif name == "skipped":
                result["work_location"] = {"arrangement": "remote", "places": ["Latin America"]}
            elif name == "review":
                posting["location_evidence"] = "Brazil"
                result["remote_evidence"] = {"quote": "Remote", "source_url": "https://example.test/remote-policy"}
            else:
                result["work_location"] = {"arrangement": "remote", "places": ["Anywhere"]}
            assert version_posting(conn, posting, {"facts": [], "languages": []}, "fixture", run_id)
            job_id = digest(posting["key"])[:24]
            record_presence(conn, "preset-fixture", [job_id])
            state = "review" if name == "review" else "complete"
            conn.execute("UPDATE assessments SET state=%s,result=%s WHERE job_id=%s",
                         (state, Jsonb(result), job_id))
            record_status(conn, job_id, status)

        # The saved schedule overrides the environment, including an explicit pause.
        assert client.put("/api/schedule", json={"times": ["25:30"]}).status_code == 422
        for times in (["19:00", "08:00", "08:00"], []):
            assert client.put("/api/schedule", json={"times": times}).status_code == 200
            assert client.get("/api/schedule").json()["times"] == sorted(set(times))

        def statuses(queue, **filters):
            params = {"workspace": "demo", "queue": queue, **filters}
            browse = client.get("/api/jobs/browse", params=params)
            metadata = client.get("/api/jobs/metadata", params=params)
            assert browse.status_code == metadata.status_code == 200, (browse.text, metadata.text)
            assert browse.json().keys() == {"jobs", "total"}
            return browse.json()["total"], [r["value"] for r in metadata.json()["facets"]["status"]]

        assert statuses("review") == (2, ["Needs review", "Ready to review"])
        assert statuses("review", status="Needs review", title="AI Engineer", place="Remote · Location unclear")[0] == 1
        assert statuses("applications") == (1, ["Submitted"])
        assert statuses("all")[0] == 4
        for name, location in locations.items():
            job_id = digest(f"fixture:preset:{name}")[:24]
            detail = client.get(f"/api/jobs/{job_id}?workspace=demo").json()
            assert detail["location"] == location
            if name == "review":
                assert detail["location_source"] is None
            if name == "submitted":
                assert detail["location_source"] == "https://example.test/remote-cities"
            place = "Remote · Rio de Janeiro" if name == "submitted" else location
            browse = client.get("/api/jobs/browse", params={"workspace": "demo", "place": place}).json()
            assert {job["id"]: job["location"] for job in browse["jobs"]} == {job_id: location}
        assert statuses("skipped", q="Preset test", pay="undisclosed")[0] == 1
        assert statuses("review", pay="published")[0] == 0
        assert statuses("review", eligibility="eligible")[0] == 2
        assert statuses("review", eligibility="unknown")[0] == 0
        filtered = client.get("/api/jobs/metadata", params={
            "workspace": "demo", "queue": "review", "status": "Needs review",
        }).json()
        assert filtered["totals"] == {"review": 2, "applications": 1, "screened_out": 0, "skipped": 1}
        assert filtered["facets"]["status"] == [
            {"value": "Needs review", "count": 1}, {"value": "Ready to review", "count": 1},
        ]
        assert filtered["facets"]["place"] == [
            {"value": "Remote · Location unclear", "count": 1}, {"value": "Remote anywhere", "count": 0},
        ]
        submitted = digest("fixture:preset:submitted")[:24]
        path = f"/api/jobs/{submitted}/application?workspace=demo"
        stale = client.put(path, json={"status": "Decided not to apply", "expected_status": "Not applied yet"})
        assert stale.status_code == 409
        assert statuses("applications") == (1, ["Submitted"])
        retry = client.put(path, json={"status": "Submitted", "expected_status": "Not applied yet"})
        assert retry.status_code == 200
        conn.rollback()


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
    from types import SimpleNamespace
    import json
    from rolewatch.discovery import DiscoveryStep
    from rolewatch import discovery, web_postings

    monkeypatch.setenv("ROLEWATCH_MODEL", "stub")
    calls = {"searches": [], "boards": [], "steps": []}
    queries = ["Remote Brazil query one", "Remote Brazil query two"]

    def search(query, **kwargs):
        calls["searches"].append(query)
        return LEADS, 0.007, {}

    def decide(messages):
        data = json.loads(messages[-1][1])
        calls["steps"].append(data)
        if offers := data.get("jobgether_offers"):
            resolve = [row["id"] for row in offers if row["title"] == "Engineer, Applied AI"]
            if resolve:
                return DiscoveryStep(scope=None, query=None, inspect=[], resolve_jobgether=[*resolve, 999, *resolve])
        if any("Discovery Fixture" in row["title"] for row in data["leads"]):
            ids = [row["id"] for row in data["leads"] if row["state"] == "candidate"
                   and row["title"] == "Staff AI Engineer at Discovery Fixture"]
            return DiscoveryStep(scope=None, query=None, inspect=ids)
        remaining = [q for q in queries if q not in {s["query"] for s in data["previous_searches"]}]
        return DiscoveryStep(scope="web" if remaining else None, query=remaining[0] if remaining else None,
                             inspect=[r["id"] for r in data["leads"] if r["state"] == "candidate"][:4])

    def read_pages(messages):
        pages = json.loads(messages[-1][1])
        return web_postings.Openings(openings=[
            web_postings.Opening(page=i, title="Data Engineer", employer=p["title"].split(" | ")[1],
                                 duty="Build " + p["text"].split("Build ", 1)[1].split(".")[0], apply="Apply now", application_link=0, location="Remote, Brazil")
            for i, p in enumerate(pages) if "Build" in p["text"]
        ], closures=[web_postings.Closure(page=i, quote="This position is closed.")
                     for i, p in enumerate(pages) if "This position is closed." in p["text"]])

    monkeypatch.setattr(discovery, "init_chat_model", lambda *_a, **_k:
                        SimpleNamespace(with_structured_output=lambda _: SimpleNamespace(invoke=decide)))
    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(invoke=read_pages))
    monkeypatch.setattr(exa, "hacker_news", lambda _previous: ([], 0, []))
    monkeypatch.setattr(collector, "_fetch_json", lambda *_args, **_kwargs: {"jobs": []})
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


def test_jobgether_search_verifies_original_requisition(search_stack, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    client, calls = search_stack
    offer = {"title": "Engineer, Applied AI", "company": "Discovery Fixture"}
    direct = "https://jobs.ashbyhq.com/discovery-fixture/req1"
    queries = []

    def jobgether_api(url, **_kwargs):
        query = parse_qs(urlsplit(url).query)
        queries.append(query)
        if query["page"] == ["2"]:
            raise TimeoutError("timed out")
        return {"jobs": [offer, {"title": "Finance Researcher", "company": offer["company"]}],
                "pagination": {"hasMore": query["locations"] == ["brazil"]}}

    def search(query, **_kwargs):
        calls["searches"].append(query)
        if query.startswith("Engineer, Applied AI"):
            if sum(q.startswith("Engineer, Applied AI") for q in calls["searches"]) == 1:
                raise exa.SearchError("Temporary lookup failure")
            return [
                {"title": "Staff AI Engineer at Discovery Fixture", "url": "https://jobs.lever.co/jobgether/repost"},
                {"title": "Staff AI Engineer at Other Company", "url": "https://jobs.ashbyhq.com/other-company/req"},
                {"title": "Data Engineer at Discovery Fixture", "url": "https://jobs.ashbyhq.com/discovery-fixture/req2"},
                {"title": "Staff AI Engineer at Discovery Fixture", "url": direct, "highlight": ""},
            ], 0.005, {}
        return [], 0, {}

    posting = {**POSTING, "key": "ashby:api.ashbyhq.com:discovery-fixture:req1",
               "url": direct, "title": offer["title"], "company": offer["company"], "raw": {"id": "req1"}}
    monkeypatch.setattr(exa, "profile_data", lambda _conn: {
        "criteria": {"titles": ["Senior Applied AI Engineer"], "residence": "BR"},
        "facts": [], "languages": [],
    })
    monkeypatch.setattr(collector, "_fetch_json", jobgether_api)
    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(exa, "collect", lambda board: calls["boards"].append(board["url"]) or [posting])

    run = start_search(client)
    worker.process_run(run)
    assert {q["locations"][0] for q in queries if q["keyword"] == ["Senior Applied AI Engineer"]} == {"brazil", "south-america"}
    assert {row["title"] for row in calls["steps"][0]["jobgether_offers"]} == {offer["title"], "Finance Researcher"}
    assert calls["steps"][0]["brief"]["residence_country"] == "Brazil"
    assert {"employer_location_mode", "employer_locations", "employment_types", "excluded_posting_languages",
            "exclude_local_payroll"} <= calls["steps"][0]["brief"].keys()
    assert calls["boards"] == ["https://api.ashbyhq.com/posting-api/job-board/discovery-fixture"]
    assert sum(q.startswith("Engineer, Applied AI") for q in calls["searches"]) == 2
    with db() as conn:
        saved = conn.execute("SELECT * FROM runs WHERE id=%s", (run["id"],)).fetchone()
        lead = conn.execute("SELECT url,state FROM discovery_leads WHERE run_id=%s AND state='verified'",
                            (run["id"],)).fetchone()
        assert lead == {"url": direct, "state": "verified"}
        receipt = next(r for r in saved["sources"] if r["id"] == "jobgether:jobs")
        assert (receipt["state"], receipt["seen"], receipt["error"]) == (
            "error", 2, "Senior Applied AI Engineer / brazil: timed out")
        assert [r["id"] for r in saved["sources"] if r["state"] == "error"] == ["jobgether:jobs"]
        assert conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s AND state='queued'",
                            (run["id"],)).rowcount == 1
    worker.process_run(saved)
    assert sum(q.startswith("Engineer, Applied AI") for q in calls["searches"]) == 2


def test_search_verifies_leads_resumes_from_receipts_and_keeps_application_history(search_stack, monkeypatch):
    client, calls = search_stack
    run = start_search(client)
    worker.process_run(run)
    first = client.get("/api/runs").json()[0]
    assert first["id"] == str(run["id"]) and first["kind"] == "search"
    assert (first["phase"], first["new_versions"], first["pending_assessments"]) == ("screening", 1, 1)
    summary = client.get("/api/runs/latest").json()
    assert summary == {
        "latest": {"created_at": first["created_at"], "finished_at": None, "phase": "screening", "source_failure_count": 0},
        "watching": True,
    }
    assert first["current_assessment"] is None and first["source_failures"] == []
    assert len(calls["searches"]) == 2 and len(calls["boards"]) == 1
    assert client.get("/api/runs").json()[0]["postings"] == {"new": 1}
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
    worker.process_run(start_search(client))
    assert len(calls["searches"]) == 4
    assert any(lead["state"] == "known" for step in calls["steps"] for lead in step["leads"])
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
    assert client.get("/api/runs/latest").json()["latest"]["source_failure_count"] == len(result["source_failures"])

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


def test_open_web_discovery_keeps_unknown_hosts_and_verifies_before_screening(search_stack, monkeypatch):
    client, _ = search_stack
    url = "https://tulipsoftware.com/careers/engineer"
    index = "https://tulipsoftware.com/careers"
    pages = {url: ("# Data Engineer\nCompany: Tulip Software\nLocation: Remote, Brazil\n"
                   "## Responsibilities\n- Build and operate data pipelines.\n"
                   "[Apply now](https://tulipsoftware.com/apply/engineer)", "Data Engineer | Tulip Software"),
             index: ("# Careers\nBrowse our open positions.", "Careers | Tulip Software")}
    def search(query, *, open_web, **kwargs):
        assert open_web and "tulip" not in query.lower()
        return [{"url": u, "title": "Search result", "highlight": ""} for u in pages], 0.01, {"raw_results": 2, "rejected_results": 0, "duplicate_results": 0}
    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(exa, "get_live_pages", lambda urls: {u: pages[u] for u in urls})
    run = start_search(client)
    worker.process_run(run)
    with db() as conn:
        leads = {r["url"]: r for r in conn.execute("SELECT * FROM discovery_leads WHERE run_id=%s", (run["id"],))}
        assert leads[index]["state"] == "unverified" and leads[index]["job_id"] is None
        job = leads[url]["job_id"]
        assert job and leads[url]["state"] == "verified" and leads[url]["board"] is None
        assert conn.execute("SELECT 1 FROM job_sources WHERE job_id=%s AND on_board", (job,)).fetchone()
        assert conn.execute("SELECT 1 FROM assessments WHERE job_id=%s", (job,)).fetchone()
        receipt = next(r for r in conn.execute("SELECT sources FROM runs WHERE id=%s", (run["id"],)).fetchone()["sources"]
                       if r["id"].startswith("agent:step:") and r.get("query"))
        assert receipt["domains"] == []
        assert receipt["result_limit"] == 25
        assert receipt["raw_results"] == 2
        assert receipt["rejected_results"] == 0
    # Absence from future search results cannot close a role. A weekly page
    # recheck can, once the employer explicitly marks the opening closed.
    with db() as conn:
        conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s", (run["id"],))
        settle_run(conn, run["id"])
        conn.execute("UPDATE runs SET created_at=now()-interval '8 days' WHERE id=%s", (run["id"],))
    monkeypatch.setattr(exa, "search", lambda *args, **kwargs: ([], 0, {}))
    monkeypatch.setattr(exa, "get_live_pages", lambda urls: {u: ("This position is closed.", "Data Engineer") for u in urls})
    later = start_search(client)
    worker.process_run(later)
    with db() as conn:
        lead = conn.execute("SELECT query,state FROM discovery_leads WHERE run_id=%s AND url=%s",
                            (later["id"], url)).fetchone()
        assert lead == {"query": "Open web recheck", "state": "not_listed"}
        assert not conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job,)).fetchone()["on_board"]


@pytest.mark.parametrize('stop_at_search', [False, True])
def test_exa_stop_skips_remaining_web_requests_and_still_checks_boards(search_stack, monkeypatch, stop_at_search):
    client, calls = search_stack
    web = [{'url': f'https://acme.com/jobs/{i}', 'title': 'Engineer', 'highlight': ''} for i in range(11)]

    def search(query, **kwargs):
        if stop_at_search and query.endswith("two"):
            raise exa.SearchError('Rate limited', stop=True)
        return [*web, *LEADS], 0, {}

    contents_calls = []
    def contents(urls):
        contents_calls.append(urls)
        raise exa.ContentsError('Rate limited', stop=True)

    monkeypatch.setattr(exa, 'search', search)
    monkeypatch.setattr(exa, 'get_live_pages', contents)
    run = start_search(client)
    worker.process_run(run)
    assert len(contents_calls) == (0 if stop_at_search else 1)
    with db() as conn:
        states = conn.execute("SELECT state,error FROM discovery_leads WHERE run_id=%s AND board IS NULL",
                              (run['id'],)).fetchall()
        inspected = [row for row in states if row["state"] != "candidate"]
        assert len(states) == 11 and inspected
        assert all(row == {"state": "board_unavailable", "error": "Rate limited"} for row in inspected)


def test_exact_links_use_normal_verification_without_running_a_broad_search(search_stack, monkeypatch):
    _, calls = search_stack
    url = "https://www.phdata.io/jobs?gh_jid=8084122&utm_source=example"
    canonical = "https://job-boards.greenhouse.io/phdata/jobs/8084122"
    from rolewatch.collector import _normalize

    monkeypatch.setattr(exa, "collect", lambda source: [_normalize(source, {
        "id": 8084122, "title": "Machine Learning Solutions Architect", "absolute_url": canonical,
        "location": {"name": "LATAM - Remote"}, "content": "Build production AI systems.",
    })])
    for ordinal in range(2):
        with db() as conn:
            run_id = exa.enqueue_link_run(conn, [url, canonical])
            run = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()
        worker.process_run(run)
        with db() as conn:
            lead = conn.execute("SELECT url,job_id,state FROM discovery_leads WHERE run_id=%s", (run_id,)).fetchone()
            assert lead["url"] == canonical
            assert conn.execute("SELECT url FROM jobs WHERE id=%s", (lead["job_id"],)).fetchone()["url"] == canonical
            assert conn.execute("SELECT count(*) AS n FROM assessments WHERE job_id=%s", (lead["job_id"],)).fetchone()["n"] == 1
            assert conn.execute("SELECT seen FROM runs WHERE id=%s", (run_id,)).fetchone()["seen"] == 1
            if ordinal == 0:
                assert lead["state"] == "verified"
                record_status(conn, lead["job_id"], "Submitted")
            else:
                assert lead["state"] == "known"
                assert conn.execute("SELECT status FROM jobs WHERE id=%s", (lead["job_id"],)).fetchone()["status"] == "Submitted"
    assert not calls["searches"]


def run_exact_links(*urls):
    with db() as conn:
        run_id = exa.enqueue_link_run(conn, urls)
        run = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()
    worker.process_run(run)
    return run_id


def test_exact_ats_absence_clears_only_the_confirmed_source(search_stack, monkeypatch):
    from rolewatch.collector import _normalize

    first = "https://jobs.lever.co/presencefixture/first"
    sibling = "https://jobs.lever.co/presencefixture/sibling"
    monkeypatch.setattr(exa, "collect", lambda source: [
        _normalize(source, {"id": req, "text": title, "hostedUrl": url})
        for req, title, url in [("first", "Data Engineer", first), ("sibling", "Support Engineer", sibling)]
    ])
    initial = run_exact_links(first, sibling)
    with db() as conn:
        job = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s AND url=%s", (initial, first)).fetchone()["job_id"]
        record_presence(conn, "other-source", [job])

    def unavailable(_):
        raise OSError("Temporary board outage")

    monkeypatch.setattr(exa, "collect", unavailable)
    run_exact_links(first)
    with db() as conn:
        assert all(r["on_board"] for r in conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job,)))

    monkeypatch.setattr(exa, "collect", lambda _: [])
    removed = run_exact_links(first)
    with db() as conn:
        assert conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s", (removed,)).fetchone()["state"] == "not_listed"
        presences = conn.execute("""SELECT j.url,s.source_id,s.on_board FROM job_sources s JOIN jobs j ON j.id=s.job_id
            WHERE j.url IN (%s,%s)""", (first, sibling)).fetchall()
        assert len(presences) == 3
        assert [r["url"] for r in presences if not r["on_board"]] == [first]
        assert next(r["on_board"] for r in presences if r["source_id"] == "other-source")


def test_exact_link_run_exposes_unverified_and_missing_results(search_stack, monkeypatch):
    client, _ = search_stack
    web = "https://resultfixture.com/jobs/engineer"
    ats = "https://jobs.lever.co/resultfixture/removed"
    monkeypatch.setattr(exa, "get_live_pages", lambda _: {})
    monkeypatch.setattr(exa, "collect", lambda _: [])
    run_id = run_exact_links(web, ats)
    result = next(row for row in client.get("/api/runs").json() if row["id"] == str(run_id))
    assert result["phase"] == "partial"
    assert result["link_results"] == [
        {"url": ats, "state": "not_listed", "error": "The opening was not listed on the employer board."},
        {"url": web, "state": "unverified", "error": "Fresh page content was unavailable."},
    ]


def test_web_rechecks_prioritize_oldest_attempt_over_url_order(search_stack, monkeypatch):
    client, _ = search_stack
    earlier = "https://fairnessfixture.com/jobs/z"
    later = [f"https://fairnessfixture.com/jobs/a{i}" for i in range(10)]
    page = ("# Data Engineer\nCompany: FairnessFixture\nLocation: Remote, Brazil\n"
            "## Responsibilities\nBuild pipelines.\n[Apply now](/apply)", "Data Engineer | FairnessFixture")
    monkeypatch.setattr(exa, "get_live_pages", lambda urls: dict.fromkeys(urls, page))
    older_run = run_exact_links(earlier)
    newer_run = run_exact_links(*later)
    with db() as conn:
        conn.execute("UPDATE runs SET created_at=now()-interval '30 days',state='complete' WHERE id=%s", (older_run,))
        conn.execute("UPDATE runs SET created_at=now()-interval '8 days',state='complete' WHERE id=%s", (newer_run,))
        sighting = enqueue_run(conn, "search")
        conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,state)
                       VALUES (%s,%s,'Data Engineer','','agent:step:00','known')""", (sighting, earlier))
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (sighting,))
    monkeypatch.setattr(exa, "search", lambda *args, **kwargs: ([], 0, {}))
    run = start_search(client)
    worker.process_run(run)
    with db() as conn:
        urls = {row["url"] for row in conn.execute(
            "SELECT url FROM discovery_leads WHERE run_id=%s AND query='Open web recheck'", (run["id"],))}
    assert urls == {earlier, *later[:9]}


def test_discovery_reverifies_a_reopened_employer_page(search_stack, monkeypatch):
    client, _ = search_stack
    url = "https://reopenfixture.com/jobs/engineer"
    page = ("# Data Engineer\nCompany: ReopenFixture\nLocation: Remote, Brazil\n"
            "## Responsibilities\nBuild pipelines.\n[Apply now](/apply)", "Data Engineer | ReopenFixture")
    monkeypatch.setattr(exa, "get_live_pages", lambda urls: dict.fromkeys(urls, page))
    original = run_exact_links(url)
    with db() as conn:
        job_id = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s", (original,)).fetchone()["job_id"]
    monkeypatch.setattr(exa, "get_live_pages", lambda urls: dict.fromkeys(urls, ("This position is closed.", "")))
    run_exact_links(url)
    with db() as conn:
        assert not conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job_id,)).fetchone()["on_board"]

    lead = {"url": url, "title": "Data Engineer", "highlight": "Updated posting"}
    monkeypatch.setattr(exa, "search", lambda *_a, **_k: ([lead], 0, {}))
    updated = (page[0].replace("Build pipelines.", "Build and operate warehouse pipelines."), page[1])
    monkeypatch.setattr(exa, "get_live_pages", lambda urls: dict.fromkeys(urls, updated))
    run = start_search(client)
    worker.process_run(run)
    with db() as conn:
        assert conn.execute("SELECT state,job_id FROM discovery_leads WHERE run_id=%s AND url=%s",
                            (run["id"], url)).fetchone() == {"state": "verified", "job_id": job_id}
        assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job_id,)).fetchone()["on_board"]
        assert conn.execute("SELECT count(*) AS n FROM assessments WHERE job_id=%s", (job_id,)).fetchone()["n"] == 2


def repost_fixture():

    posting = {
        **POSTING, "company": "Repostfixture", "title": "Data Engineer",
        "description": ("Build pipelines to integrate raw source feeds, serve reliable analytical models, "
                        "monitor data quality, implement schemas, and own the architecture powering "
                        "our documented internal reporting, external billing, and daily operations. ") * 2,
        "location": "Remote Brazil",
        "raw": {"screening_locations": ["Brazil"], "workplaceType": "Remote"},
    }
    return posting


def test_exact_reposts_share_the_existing_history_and_distinct_hiring_areas_do_not(search_stack):
    from rolewatch.store import ingest_posting, profile_data

    posting = repost_fixture()
    main = {**posting, "key": "repost-first", "url": "https://job-boards.greenhouse.io/repostfixture/jobs/81231"}
    duplicate = {**posting, "key": "repost-copy", "url": "https://job-boards.greenhouse.io/repostfixture/jobs/81232"}
    with db() as conn:
        run = enqueue_run(conn, "search")
        profile = profile_data(conn)
        job_id, queued, _ = ingest_posting(conn, main, profile, "manual", run)
        assert queued
        record_status(conn, job_id, "Submitted")
        assert ingest_posting(conn, duplicate, profile, "manual", run) == (job_id, False, "tracked")
        changed = {**duplicate, "location": "Remote Canada",
                   "raw": {**posting["raw"], "screening_locations": ["Canada"]}}
        other, queued, _ = ingest_posting(conn, changed, profile, "manual", run)
        assert other != job_id and queued
        assert conn.execute("SELECT status FROM jobs WHERE id=%s", (job_id,)).fetchone()["status"] == "Submitted"
        conn.rollback()


def test_teamtailor_reposts_with_different_locations_stay_separate(search_stack):
    from rolewatch.store import ingest_posting, profile_data

    with db() as conn:
        run = enqueue_run(conn, "live")
        jobs = []
        for req, location in [(81231, "New York, United States"), (81232, "São Paulo, Brazil")]:
            posting = {**repost_fixture(), "key": f"teamtailor:regionalfixture:{req}", "location": location,
                       "url": f"https://regionalfixture.teamtailor.com/jobs/{req}-data-engineer",
                       "raw": {"screening_locations": [], "place_labels": [location], "workplaceType": "Remote"}}
            jobs.append(ingest_posting(conn, posting, profile_data(conn), "manual", run)[0])
        assert len(set(jobs)) == 2
        conn.rollback()


@pytest.mark.parametrize(("kind", "refresh_path"), [("greenhouse", "watch"), ("greenhouse", "verify"), ("teamtailor", "verify")])
def test_expired_repost_link_does_not_hide_live_replacement(search_stack, monkeypatch, kind, refresh_path):
    from rolewatch.collector import _normalize
    from rolewatch.store import add_source

    tenant = f"replacement{kind}{refresh_path}"
    if kind == "greenhouse":
        board_url = f"https://boards-api.greenhouse.io/v1/boards/{tenant}/jobs"
        posting_urls = [f"https://job-boards.greenhouse.io/{tenant}/jobs/{req}" for req in (82411, 82412)]
    else:
        board_url = f"https://{tenant}.teamtailor.com/jobs"
        posting_urls = [f"{board_url}/{req}-data-engineer" for req in (82411, 82412)]
    with db() as conn:
        board = add_source(conn, "Replacement Fixture", kind, board_url)
    original, replacement = [
        _normalize(board, {"id": req, "title": "Data Engineer", "content": repost_fixture()["description"],
                           "absolute_url": url, "applyUrl": url + "/apply",
                           "location": {"name": "Remote Brazil"}, "place_labels": ["Remote Brazil"]})
        for req, url in zip((82411, 82412), posting_urls, strict=True)
    ]
    monkeypatch.setattr(exa, "collect", lambda _board, **_kwargs: [original])
    first_run = run_exact_links(original["url"])
    with db() as conn:
        job_id = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s", (first_run,)).fetchone()["job_id"]
    monkeypatch.setattr(exa, "collect", lambda _board, **kwargs: [replacement] if
                        not kwargs.get("exact_urls") or replacement["url"] in kwargs["exact_urls"] else [])
    if refresh_path == "verify":
        run_exact_links(replacement["url"])
    else:
        with db() as conn:
            refresh = enqueue_run(conn, "live")
            run = conn.execute("SELECT * FROM runs WHERE id=%s", (refresh,)).fetchone()
        monkeypatch.setattr(worker, "collect", lambda source: [replacement] if source["id"] == board["id"] else [])
        worker.process_run(run)

    run_exact_links(original["url"])
    with db() as conn:
        assert conn.execute("""SELECT j.url,j.posting->>'application_url' AS apply_url,s.on_board
                               FROM jobs j JOIN job_sources s ON s.job_id=j.id
                               WHERE j.id=%s AND s.source_id=%s""", (job_id, board["id"])).fetchone() == {
            "url": replacement["url"], "apply_url": replacement["application_url"], "on_board": True,
        }
    monkeypatch.setattr(exa, "collect", lambda _board, **_kwargs: [])
    run_exact_links(replacement["url"])
    with db() as conn:
        assert not conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s AND source_id=%s",
                                (job_id, board["id"])).fetchone()["on_board"]


def test_upgrade_reuses_archived_negatives_until_the_posting_changes(search_stack):
    from rolewatch.store import profile_data

    posting = {**POSTING, "key": "upgrade-negative", "url": "https://example.test/upgrade"}
    with db() as conn:
        run = enqueue_run(conn, "search")
        profile = profile_data(conn)
        assert version_posting(conn, posting, profile, "model", run)
        job_id = digest(posting["key"])[:24]
        conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"excluded"}',
                     input=jsonb_set(input,'{posting}',(input->'posting')-'workplace')
                     WHERE job_id=%s""", (job_id,))
        conn.execute("UPDATE jobs SET current_version=%s WHERE id=%s", ("legacy-version", job_id))
        conn.execute("UPDATE assessments SET version=%s WHERE job_id=%s", ("legacy-version", job_id))
        assert not version_posting(conn, posting, profile, "model", run)
        assert version_posting(conn, {**posting, "description": "New responsibilities and hiring terms."},
                               profile, "model", run)
        conn.rollback()
