from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from urllib.error import HTTPError
from uuid import uuid4

import httpx
import pytest
from openai import RateLimitError
from psycopg.types.json import Jsonb

from tests.search_fixtures import claim_test_assessments, expire_claims, process_next

from rolewatch import screening_runs
from rolewatch import discovery_leads, worker
from rolewatch.boards import ats_lead, posting_key, workday
from rolewatch.store import (
    MAX_POSTING_DESCRIPTION_CHARS,
    digest, enqueue_run, identity_keys, ingest_posting, posting_id, record_absences, record_presence,
    record_status, review_fingerprint, version_posting,
)

from tests.search_fixtures import POSTING, verify_discovery_leads


@pytest.mark.parametrize(("headers", "attempt", "delay"), [
    (None, 1, 15),
    (None, 2, 60),
    ({"Retry-After": "120"}, 1, 120),
    ({"Retry-After": "120", "Retry-After-Ms": "30000"}, 1, 30),
    ({"Retry-After": "120", "Retry-After-Ms": "NaN"}, 1, 120),
    ({"Retry-After": "9" * 30}, 1, 15),
    ({"Retry-After": "120", "Retry-After-Ms": "9" * 30}, 1, 120),
    ({}, 1, 15),
    ({"Retry-After-Ms": "0"}, 1, 0),
])
def test_failed_assessment_retries_at_the_scheduled_time(monkeypatch, conn, profile, headers, attempt, delay):
    run_id = enqueue_run(conn, "live")
    assert version_posting(conn, POSTING, profile, run_id)
    record_presence(conn, "retry-test", [posting_id(POSTING)])
    conn.execute("UPDATE assessments SET attempts=%s WHERE run_id=%s", (attempt - 1, run_id))
    screening_runs.settle_run(conn, run_id, collected=True)
    first, = claim_test_assessments(conn)

    def fail(*_, attempt):
        if headers is None:
            raise ValueError("Invalid model response")
        response = httpx.Response(429, headers=headers, request=httpx.Request("POST", "https://model.example"))
        raise RateLimitError("Provider rate limit", response=response, body=None)

    monkeypatch.setattr(worker, "process_assessment", fail)
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    worker.assess(first, None)

    saved = conn.execute("""SELECT extract(epoch FROM retry_at-now()) AS delay,budget_deferred
                         FROM assessments WHERE version=%s""",
                         (first["version"],)).fetchone()
    assert saved == {"delay": delay, "budget_deferred": False}
    if delay:
        other = {**POSTING, "key": "fixture:unrelated", "title": "Data Engineer", "url": "https://example.test/another-posting"}
        assert version_posting(conn, other, profile, run_id)
        other_task, = claim_test_assessments(conn)
        assert other_task["job_id"] == posting_id(other)
        assert not claim_test_assessments(conn)
    conn.execute("UPDATE assessments SET retry_at=now() WHERE version=%s", (first["version"],))
    retried, = claim_test_assessments(conn)
    assert retried["version"] == first["version"]
    assert retried["attempt"] == attempt + 1
    assert retried["retry_at"] is None


def test_first_assessment_failure_keeps_verified_opening_out_of_the_inbox_until_screened(api_client, conn, profile):
    run_id = enqueue_run(conn, "search")
    assert version_posting(conn, POSTING, profile, run_id)
    job_id = posting_id(POSTING)
    record_presence(conn, "verified-source", [job_id])
    conn.execute("UPDATE assessments SET attempts=%s WHERE job_id=%s", (screening_runs.MAX_ATTEMPTS - 1, job_id))

    def jobs_in(queue):
        return api_client.get("/api/jobs/browse", params={"queue": queue}).json()["jobs"]

    assert jobs_in("review") == []
    screening_runs.settle_run(conn, run_id, collected=True)
    task, = claim_test_assessments(conn)
    assert screening_runs.start_final_attempt(conn, task)
    screening_runs.record_assessment_failure(conn, task, TimeoutError("Provider diagnostic"))
    assert jobs_in("review") == []

    retry_id = enqueue_run(conn, "search")
    assert version_posting(conn, POSTING, profile, retry_id)
    assert jobs_in("review") == []
    assert api_client.post(f"/api/runs/{retry_id}/cancel").status_code == 200
    assert jobs_in("review") == []

    revised = {**POSTING, "description": "Own and improve production agent workflows."}
    revised_run = enqueue_run(conn, "search")
    assert version_posting(conn, revised, profile, revised_run)
    screening_runs.settle_run(conn, revised_run, collected=True)
    retry, = claim_test_assessments(conn)
    metadata = api_client.get("/api/jobs/metadata?queue=review").json()
    assert metadata["totals"]["review"] == 0
    assert jobs_in("screened_out") == []

    screening_runs.record_assessment_result(conn, retry, {"outcome": "plausible"})
    job, = jobs_in("review")
    assert (job["id"], job["outcome"]) == (job_id, "plausible")


def test_recovery_fails_only_the_exhausted_assessment(conn, profile):
    failed_run, other_run = (enqueue_run(conn, "live") for _ in range(2))
    for index in range(screening_runs.CONCURRENT_ASSESSMENTS):
        posting = {**POSTING, "key": f"fixture:{index}", "url": f"https://example.test/jobs/{index}"}
        assert version_posting(conn, posting, profile, other_run if index else failed_run)
    conn.execute("UPDATE runs SET created_at=now()-interval '1 minute' WHERE id=%s",
                 (failed_run,))
    screening_runs.save_run_step(conn, failed_run, "board", "Board")
    screening_runs.settle_run(conn, failed_run, collected=True)
    screening_runs.settle_run(conn, other_run, collected=True)

    for attempt in range(1, screening_runs.MAX_ATTEMPTS):
        batch = claim_test_assessments(conn)
        assert len(batch) == screening_runs.CONCURRENT_ASSESSMENTS
        assert all(task["attempts"] == attempt for task in batch)
        expire_claims(conn)

    task, = claim_test_assessments(conn)
    assert task["run_id"] == failed_run
    # The worker stopped after claiming the final attempt, before a thread started it.
    expire_claims(conn)
    waiting = conn.execute("SELECT state,attempts FROM assessments WHERE version=%s", (task["version"],)).fetchone()
    assert waiting == {"state": "queued", "attempts": screening_runs.MAX_ATTEMPTS - 1}

    restarted, = claim_test_assessments(conn)
    assert restarted["version"] == task["version"]
    assert screening_runs.start_final_attempt(conn, restarted)
    expire_claims(conn)

    saved = conn.execute("SELECT state,error FROM assessments WHERE version=%s",
                         (task["version"],)).fetchone()
    assert saved == {"state": "error", "error": "Worker stopped repeatedly on this assessment"}
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (failed_run,)).fetchone()["state"] == "partial"
    others = conn.execute("SELECT state,attempts FROM assessments WHERE run_id=%s", (other_run,)).fetchall()
    assert others == [{"state": "queued", "attempts": screening_runs.MAX_ATTEMPTS - 1}] * (screening_runs.CONCURRENT_ASSESSMENTS - 1)


def test_cross_source_opening_preserves_existing_application(conn, api_client, profile):
    from rolewatch.collector import _normalize
    from rolewatch.store import ingest_posting

    direct = {"key": "tracker:turing-application-fixture", "company": "Turing", "title": "Data Engineer",
              "url": "https://careers.turing.com/job/apply/6123400004"}
    board = {"id": "turing-fixture", "kind": "greenhouse", "name": "Turing",
             "url": "https://boards-api.greenhouse.io/v1/boards/turing/jobs"}
    ats = _normalize(board, {"id": 6123400004, "title": "Data Engineer",
                             "absolute_url": "https://job-boards.greenhouse.io/turing/jobs/6123400004"})
    distinct = _normalize(board, {"id": 6123401004, "title": "Data Engineer",
                                  "absolute_url": "https://job-boards.greenhouse.io/turing/jobs/6123401004"})
    run = enqueue_run(conn, "live")
    assert ingest_posting(conn, direct, profile, run)[:2] == (posting_id(direct), True)
    record_status(conn, posting_id(direct), "Submitted")
    conn.execute("UPDATE jobs SET next_action='Await reply' WHERE id=%s", (posting_id(direct),))
    job_id, queued, disposition = ingest_posting(conn, ats, profile, run)
    assert (job_id, queued, disposition) == (posting_id(direct), False, "tracked")
    assert ingest_posting(conn, distinct, profile, run)[:2] == (posting_id(distinct), True)
    jobs = api_client.get("/api/jobs/browse?title=Data+Engineer").json()["jobs"]
    turing = [job for job in jobs if job["company"] == "Turing"]
    assert [(job["id"], job["status"], job["next_action"]) for job in turing] == [
        (posting_id(direct), "Submitted", "Await reply"),
    ]


@pytest.mark.parametrize("saved_source", ["historical-board", "web"])
def test_shortlink_refresh_preserves_the_saved_application(conn, profile, saved_source):
    shortlink = "https://apply.workable.com/j/27254F1D50"
    url = "https://acme.com/jobs/engineer"
    web = {"key": "web:" + url, "url": url, "company": "Acme", "title": "Engineer",
           "application_url": shortlink}
    board = {"key": "workable:apply.workable.com:acme:27254f1d50", "url": shortlink,
             "company": "Acme", "title": "Engineer"}
    if saved_source == "historical-board":
        # The feed dropped its application URL before the upgrade.
        saved, incoming = {**board, "url": "https://apply.workable.com/acme/j/27254F1D50"}, web
        old_key = "url:" + digest(["apply.workable.com", "/j/27254F1D50/apply", [], "acme", "engineer"])
    else:
        saved, incoming = web, board
        old_key = "url:" + digest(["acme.com", "/jobs/engineer", [], "acme", "engineer"])
    run = enqueue_run(conn, "live")
    assert version_posting(conn, saved, profile, run)
    job_id = posting_id(saved)
    conn.execute("UPDATE jobs SET identity_keys=%s WHERE id=%s", ([old_key, *identity_keys(saved)], job_id))
    event_id = record_status(conn, job_id, "Submitted")

    assert ingest_posting(conn, incoming, profile, run) == (job_id, False, "tracked")
    assert old_key in conn.execute("SELECT identity_keys FROM jobs WHERE id=%s", (job_id,)).fetchone()["identity_keys"]
    assert conn.execute("SELECT job_id,status FROM application_events WHERE id=%s", (event_id,)).fetchone() == {
        "job_id": job_id, "status": "Submitted",
    }


def test_native_board_refresh_keeps_the_imported_application_snapshot(conn, profile):
    from psycopg.types.json import Jsonb
    from rolewatch.store import ingest_posting, posting_id

    job_id = posting_id(POSTING)
    snapshot = {**POSTING, "title": "Original role title", "salary": "$120k", "tracker_import": True}
    conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,status)
                    VALUES (%s,%s,%s,%s,'saved',%s,'Submitted')""",
                 (job_id, snapshot["title"], snapshot["company"], snapshot["url"], Jsonb(snapshot)))
    assert ingest_posting(conn, POSTING, profile, enqueue_run(conn, "live")) == (job_id, False, "tracked")
    assert conn.execute("SELECT title,posting FROM jobs WHERE id=%s", (job_id,)).fetchone() == {
        "title": "Original role title", "posting": snapshot,
    }


@pytest.mark.parametrize(("outcome", "previously_seen", "watched"), [
    ("open", True, False), ("closed", True, False), ("unavailable", True, False),
    ("closed", False, False), ("unavailable", False, False), ("closed", False, True),
    ("mixed_workday", True, False),
    ("unlinked_workday", True, True),
])
def test_board_refresh_updates_application_posting_status(search_stack, monkeypatch, conn, profile,
                                                          outcome, previously_seen, watched):
    from rolewatch import collector
    from rolewatch.store import add_source

    client, _ = search_stack
    if outcome == "mixed_workday":
        urls = [f"https://mixed.wd1.myworkdayjobs.com/en-US/Careers/job/Engineer_JR{number}" for number in (1, 2)]
        board, _ = ats_lead(urls[0])
        postings = [{**POSTING, "url": url, "key": posting_key("workday", board["url"], req)}
                    for url, req in zip(urls, ("jr1", "jr2"), strict=True)]
        states = ["not_listed", "board_unavailable"]
    elif outcome == "unlinked_workday":
        url = "https://unlinked.wd1.myworkdayjobs.com/en-US/Careers/job/Engineer_JR1"
        board, _ = ats_lead(url)
        postings = [{**POSTING, "url": url, "key": posting_key("workday", board["url"], "jr1")}]
        states = ["known"]
    else:
        postings = [POSTING if previously_seen else {**POSTING, "key": "tracker:legacy", "tracker_import": True}]
        board, _ = ats_lead(POSTING["url"])
        states = [{"open": "known", "closed": "not_listed", "unavailable": "board_unavailable"}[outcome]]

    prior = enqueue_run(conn, "live")
    job_ids = []
    for posting in postings:
        job_id, _, _ = ingest_posting(conn, posting, profile, prior)
        job_ids.append(job_id)
        assert client.put(f"/api/jobs/{job_id}/application", json={"status": "Submitted"}).status_code == 200
    if previously_seen:
        record_presence(conn, digest(board["url"])[:20], job_ids)
    if watched:
        add_source(conn, postings[0]["company"], board["kind"], board["url"])
    conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (prior,))
    expire_claims(conn)

    def fetch_workday(url, payload=None):
        if outcome == "unlinked_workday":
            if payload is not None:  # The listing still has the requisition, without a link to it.
                return {"total": 1, "jobPostings": [{"bulletFields": ["JR1"]}]}
            return {"jobPostingInfo": {"jobReqId": "JR1", "title": POSTING["title"], "canApply": True,
                                       "location": "Remote", "jobDescription": "<p>Build agents.</p>"}}
        if url.endswith("JR1"):
            raise HTTPError(url, 404, "Posting unavailable", None, None)
        raise TimeoutError("Posting timed out")

    checks = []

    def collect(source, **options):
        checks.append(source["url"])
        if outcome.endswith("_workday"):
            return collector.collect(source, **options)
        if outcome == "unavailable":
            raise OSError("Temporary failure")
        return postings if outcome == "open" else []

    monkeypatch.setattr(workday, "fetch_json", fetch_workday)
    monkeypatch.setattr(discovery_leads, "collect", collect)
    monkeypatch.setattr(worker, "collect", collect)
    run_id = enqueue_run(conn, "live")
    worker.process_run(screening_runs.claim_run(conn, uuid4()))
    assert checks == [board["url"]]
    if not watched:
        assert client.get("/api/companies").json()["watched"] == []
        leads = conn.execute("SELECT url,state FROM discovery_leads WHERE run_id=%s", (run_id,)).fetchall()
        assert {row["url"]: row["state"] for row in leads} == {
            posting["url"]: state for posting, state in zip(postings, states, strict=True)
        }
    run = conn.execute("SELECT state,error FROM runs WHERE id=%s", (run_id,)).fetchone()
    assert run == ({"state": "partial", "error": "Some sources or assessments failed."}
                   if "board_unavailable" in states else {"state": "complete", "error": None})
    for job_id, state in zip(job_ids, states, strict=True):
        detail = client.get(f"/api/jobs/{job_id}").json()
        assert (detail["status"], detail["posting_status"], detail["has_live_source"]) == (
            "Submitted", "Closed" if state == "not_listed" else None, previously_seen and state != "not_listed",
        )
    if "not_listed" in states:
        params = {"queue": "applications", "status": "Closed"}
        status_facets = client.get("/api/jobs/metadata", params=params).json()["facets"]["status"]
        assert {"value": "Closed", "count": 1} in status_facets
        jobs = client.get("/api/jobs/browse", params=params).json()["jobs"]
        assert [(job["id"], job["posting_status"]) for job in jobs] == [(job_ids[0], "Closed")]


@pytest.mark.parametrize("same_board", [False, True], ids=["alternate-board", "same-board-repost"])
def test_tracked_application_waits_for_all_known_listings_to_close(search_stack, monkeypatch, conn, profile, same_board):
    from rolewatch.collector import PartialBoardRead

    client, _ = search_stack
    if same_board:
        primary, alternate = [
            {**repost_fixture(), "key": f"workday:repostfixture.wd1.myworkdayjobs.com:Careers:jr{n}",
             "url": f"https://repostfixture.wd1.myworkdayjobs.com/en-US/Careers/job/Engineer_JR{n}"}
            for n in (1, 2)
        ]
    else:
        primary = {**POSTING, "application_url": "https://employer.example/apply/exact"}
        alternate = {**primary, "key": "ashby:api.ashbyhq.com:alternate:copy",
                     "url": "https://jobs.ashbyhq.com/alternate/copy", "raw": {"id": "copy"}}
    primary_board, _ = ats_lead(primary["url"])
    alternate_board, _ = ats_lead(alternate["url"])
    prior = enqueue_run(conn, "live")
    job_id, _, _ = ingest_posting(conn, primary, profile, prior)
    keys = conn.execute("SELECT identity_keys FROM jobs WHERE id=%s", (job_id,)).fetchone()["identity_keys"]
    record_presence(conn, digest(primary_board["url"])[:20], [job_id])
    path = f"/api/jobs/{job_id}"
    event_id = client.patch(f"{path}/application", json={"status": "Submitted"}).json()["event_id"]
    conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (prior,))
    expire_claims(conn)

    if same_board:
        # A complete refresh can link a replacement. A detail-only lookup can then confirm it.
        assert ingest_posting(conn, alternate, profile, prior, listed_urls={alternate["url"]}) == (
            job_id, False, "tracked",
        )
    alternate_state = "known"

    def collect(board, *, exact_urls=()):
        if board["url"] != alternate_board["url"] or (exact_urls and alternate["url"] not in exact_urls):
            return []
        if alternate_state == "board_unavailable":
            error = TimeoutError("Posting timed out")
            if same_board:
                raise PartialBoardRead([], error, closed_requisitions={"jr1"})
            raise error
        return [alternate] if alternate_state == "known" else []

    monkeypatch.setattr(discovery_leads, "collect", collect)
    discovery_run = verify_discovery_leads(conn, alternate["url"])
    assert conn.execute("SELECT job_id,state FROM discovery_leads WHERE run_id=%s", (discovery_run,)).fetchone() == {
        "job_id": job_id, "state": "known",
    }
    if same_board:
        # Earlier releases saved the replacement in discovery history only.
        conn.execute("UPDATE jobs SET identity_keys=%s WHERE id=%s", (keys, job_id))
        alternate["description"] += " Document weekly releases."
    for alternate_state in ("known", "board_unavailable", "not_listed"):
        run_id = enqueue_run(conn, "live")
        worker.process_run(screening_runs.claim_run(conn, uuid4()))
        states = conn.execute("SELECT url,state FROM discovery_leads WHERE run_id=%s", (run_id,)).fetchall()
        assert {row["url"]: row["state"] for row in states} == {
            primary["url"]: "not_listed", alternate["url"]: alternate_state,
        }
        detail = client.get(path).json()
        assert detail["posting_status"] == ("Closed" if alternate_state == "not_listed" else None)
        assert (detail["status"], detail["application_event_id"], detail["url"]) == (
            "Submitted", event_id, primary["url"],
        )


def test_surviving_alternate_source_refreshes_the_canonical_unapplied_record(conn, profile):
    from rolewatch.store import ingest_posting, posting_id

    first = {"key": "ashby:api.ashbyhq.com:survivor:req1", "company": "Employer", "title": "Data Engineer",
             "url": "https://jobs.ashbyhq.com/survivor/req1", "location": "Brazil remote",
             "description": "Own the ingestion platform.", "application_url": "https://apply.test/req1"}
    # A different ATS lists the same opening (shared application link) with changed content.
    second = {**first, "key": "greenhouse:boards-api.greenhouse.io:survivor:900001",
              "url": "https://job-boards.greenhouse.io/survivor/jobs/900001",
              "description": "Own the ingestion platform and on-call rotation."}
    run = enqueue_run(conn, "live")
    canonical, queued, _ = ingest_posting(conn, first, profile, run)
    assert queued and canonical == posting_id(first)
    job_id, requeued, disposition = ingest_posting(conn, second, profile, run)
    # Same record, but the changed content from the surviving source re-screens it.
    assert (job_id, requeued, disposition) == (canonical, True, "verified")
    stored = conn.execute("SELECT url,posting->>'description' AS description FROM jobs WHERE id=%s",
                          (canonical,)).fetchone()
    assert stored["url"] == second["url"] and stored["description"] == second["description"]


def test_rescreen_preserves_mixed_workday_locations_for_the_assessment(conn):
    from rolewatch.graph import facts_gate

    labels = ["Hybrid, United States", "Remote, Brazil"]
    posting = {**POSTING, "key": "workday:fixture:mixed", "location": " | ".join(labels),
               "url": "https://fixture.wd1.myworkdayjobs.com/Careers/job/Engineer_JR1",
               "location_evidence": " | ".join(labels), "location_scope": "excluded",
               "raw": {"place_labels": labels, "screening_locations": [labels[1]], "jobPostingInfo": {
                   "location": labels[0], "country": {"alpha2Code": "US"},
                   "additionalLocations": [labels[1]], "remoteType": "Hybrid"}}}
    profile = {"criteria": {"residence": "US"}, "languages": [], "facts": []}
    run = enqueue_run(conn, "live")
    assert version_posting(conn, posting, profile, run)
    saved = conn.execute("SELECT input->'posting' AS posting FROM assessments WHERE run_id=%s", (run,)).fetchone()["posting"]
    assert saved["location"] == posting["location"]
    assert saved["location_evidence"] == "Remote, Brazil"
    assert saved["location_scope"] == "unknown"
    assert saved["source_facts"]["workplace"] == [
        {"source": "jobPostingInfo.remoteType", "value": "hybrid", "scope": "primary_worksite"},
    ]
    assert facts_gate(saved, profile) is None


def test_location_formatting_reuses_the_assessment_but_eligibility_changes_reopen_it(conn):
    posting = {"key": "fixture:version", "company": "Fixture", "title": "AI Engineer",
               "url": "https://example.test/job", "location": "Brazil | Remote",
               "countries": ["BR"], "location_scope": "eligible"}
    run_id = enqueue_run(conn, "live")
    profile = conn.execute("SELECT data FROM profile").fetchone()["data"]
    assert version_posting(conn, posting, profile, run_id)
    job_id = digest(posting["key"])[:24]
    conn.execute("UPDATE assessments SET state='complete' WHERE job_id=%s", (job_id,))
    visible = {**posting, "location": "Remote | Brazil | Brazil", "countries": ["AR", "BR"]}
    assert not version_posting(conn, visible, profile, run_id)
    assert conn.execute("SELECT posting->>'location' AS name FROM jobs WHERE id=%s",
                        (job_id,)).fetchone()["name"] == visible["location"]
    assert version_posting(conn, {**visible, "location": "Remote", "location_scope": "unknown"}, profile, run_id)


def test_board_team_change_updates_review_group_without_rescreening(conn, profile):
    posting = {**repost_fixture(), "url": "https://jobs.lever.co/example/first",
               "raw": {"categories": {"team": "Platform"}}}
    run = enqueue_run(conn, "live")
    assert version_posting(conn, posting, profile, run)
    job_id = posting_id(posting)
    conn.execute("UPDATE assessments SET state='complete' WHERE job_id=%s", (job_id,))
    revised = {**posting, "raw": {"categories": {"team": "Governance"}}}
    assert not version_posting(conn, revised, profile, run)
    saved = conn.execute("SELECT review_fingerprint,posting FROM jobs WHERE id=%s", (job_id,)).fetchone()
    assert saved["posting"]["raw"]["categories"]["team"] == "Governance"
    assert saved["review_fingerprint"] == review_fingerprint(saved["posting"])


@pytest.mark.parametrize("previous_state", ["queued", "cancelled", "error"])
def test_profile_edit_carries_a_grounded_preference_conflict_until_the_posting_changes(conn, profile, previous_state):
    from psycopg.types.json import Jsonb

    quote = "This role requires experience running Cloud Platform pipelines."
    posting = {**POSTING, "description": quote}
    profile = {**profile, "missing_skills": ["Cloud Platform"]}
    run = enqueue_run(conn, "search")
    assert version_posting(conn, posting, profile, run)
    job_id = posting_id(posting)
    conflict = {"kind": "missing_skill", "preference": "Cloud Platform", "quote": quote}
    conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s",
                 (Jsonb({"outcome": "excluded", "exclusion_basis": "profile", "preference_conflict": conflict}), job_id))

    refresh = enqueue_run(conn, "live")
    assert version_posting(conn, posting, {**profile, "languages": ["english"]}, refresh)
    assert conn.execute("SELECT input->'preference_conflict' AS conflict FROM assessments WHERE run_id=%s",
                        (refresh,)).fetchone()["conflict"] == conflict
    if previous_state == "cancelled":
        screening_runs.cancel_run(conn, refresh)
    elif previous_state == "error":
        conn.execute("UPDATE assessments SET state='error' WHERE run_id=%s", (refresh,))
    refresh = enqueue_run(conn, "live")
    assert version_posting(conn, posting, {**profile, "languages": ["english", "spanish"]}, refresh)
    assert conn.execute("""SELECT a.input->'preference_conflict' AS conflict
                           FROM assessments a JOIN jobs j ON j.current_version=a.version WHERE j.id=%s""",
                        (job_id,)).fetchone()["conflict"] == conflict
    assert version_posting(conn, {**posting, "description": "Cloud Platform experience is optional."}, profile, refresh)
    assert conn.execute("""SELECT a.input->'preference_conflict' AS conflict
                           FROM assessments a JOIN jobs j ON j.current_version=a.version WHERE j.id=%s""",
                        (job_id,)).fetchone()["conflict"] is None


def test_screened_out_opening_keeps_its_queue_until_reassessment_finishes(api_client, monkeypatch, conn, profile):
    from rolewatch import store

    run = enqueue_run(conn, "live")
    with monkeypatch.context() as previous:
        previous.setattr(store, "POLICY", "previous-screening-policy")
        assert version_posting(conn, POSTING, profile, run)
    conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"excluded"}'
                    WHERE run_id=%s""", (run,))
    job_id = posting_id(POSTING)
    record_presence(conn, "recheck-source", [job_id])

    refresh = enqueue_run(conn, "live")
    assert version_posting(conn, POSTING, profile, refresh)
    assert not version_posting(conn, POSTING, profile, refresh)
    screening_runs.settle_run(conn, refresh, collected=True)

    def assert_screened_out():
        totals = api_client.get("/api/jobs/metadata?scope=queues").json()["totals"]
        assert (totals["review"], totals["screened_out"]) == (0, 1)

    question = "Have you led an engineering team?"
    review = {"outcome": "needs_review", "review_question": question}
    task, = claim_test_assessments(conn)
    conn.execute("UPDATE assessments SET state='review',result=%s WHERE version=%s",
                 (Jsonb(review), task["version"]))
    assert_screened_out()
    detail = api_client.get(f"/api/jobs/{job_id}").json()
    assert detail["review_pending"] and detail["review_question"] == question

    revised = {**POSTING, "description": "Lead an engineering team."}
    revised_run = enqueue_run(conn, "live")
    assert version_posting(conn, revised, profile, revised_run)
    screening_runs.settle_run(conn, revised_run, collected=True)
    assert_screened_out()
    task, = claim_test_assessments(conn)
    conn.execute("UPDATE assessments SET state='review',result=%s WHERE version=%s",
                 (Jsonb(review), task["version"]))
    response = api_client.post(f"/api/jobs/{job_id}/review", json={"decision": "accept", "version": task["version"]})
    assert response.status_code == 200
    job, = api_client.get("/api/jobs/browse?queue=review").json()["jobs"]
    assert (job["id"], job["outcome"]) == (job_id, "plausible")
    assert api_client.get("/api/jobs/browse?queue=screened_out").json()["jobs"] == []


def test_new_jobs_are_claimed_before_updates_and_run_counts_deduplicate(conn):
    old = {"key": "fixture:incremental-existing", "company": "Fixture", "title": "AI Engineer",
           "url": "https://example.test/work", "description": "Build agent runtimes.",
           "location": "Brazil remote", "location_scope": "eligible"}
    new = {**old, "key": "fixture:incremental-new", "url": "https://example.test/new"}
    old_id, new_id = (digest(p["key"])[:24] for p in (old, new))
    profile = {"facts": [], "languages": [], "criteria": {"skills": ["RAG", "Evaluation"]}}
    first, repeat = (enqueue_run(conn, "live") for _ in range(2))
    assert version_posting(conn, old, profile, first)
    assert not version_posting(conn, old, profile, repeat)
    assert conn.execute("SELECT disposition FROM run_postings WHERE run_id=%s", (repeat,)).fetchall() == []
    conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"strong"}'
                    WHERE job_id=%s""", (old_id,))
    cosmetic = {**old, "url": old["url"] + "?utm_source=board",
                "application_url": "https://example.test/work/apply-temporary"}
    reordered = {**profile, "criteria": {"skills": ["Evaluation", "RAG"]}}
    assert not version_posting(conn, cosmetic, reordered, repeat)
    assert conn.execute("SELECT url FROM jobs WHERE id=%s", (old_id,)).fetchone()["url"] == cosmetic["url"]
    assert not version_posting(conn, old, profile, repeat)
    restored = conn.execute("SELECT url,posting->>'application_url' AS apply FROM jobs WHERE id=%s",
                            (old_id,)).fetchone()
    assert restored == {"url": old["url"], "apply": None}
    assert conn.execute("SELECT disposition FROM run_postings WHERE run_id=%s", (repeat,)).fetchall() == [
        {"disposition": "reused"},
    ]
    changed = {**profile, "criteria": {"skills": ["Agent runtimes"]}}
    assert version_posting(conn, old, changed, repeat)
    assert version_posting(conn, new, changed, repeat)
    assert not version_posting(conn, new, changed, repeat)
    assert conn.execute("""SELECT disposition FROM run_postings WHERE run_id=%s
        ORDER BY disposition""", (repeat,)).fetchall() == [{"disposition": "new"}, {"disposition": "updated"}]
    screening_runs.settle_run(conn, repeat, collected=True)
    new_task, = claim_test_assessments(conn)
    assert new_task["job_id"] == new_id
    recheck, = claim_test_assessments(conn)
    assert recheck["job_id"] == old_id


@pytest.mark.parametrize(("central_duty", "outcome", "role_fit", "quota", "refusal"), [
    pytest.param(POSTING["description"], "strong", "target", None, None, id="verified-duty"),
    pytest.param("Build billing systems.", "needs_review", "unclear", None, None, id="unverified-duty"),
    pytest.param(None, "needs_review", "unclear", None, "model", id="model-refusal"),
    pytest.param(None, "needs_review", "unclear", None, "content_filter", id="content-filter"),
    pytest.param(POSTING["description"], "strong", "target", "workspace", None, id="workspace-limit"),
    pytest.param(POSTING["description"], "strong", "target", "shared", None, id="shared-limit"),
])
def test_worker_keeps_unknown_eligibility_in_the_inbox(
    api_client, search_connections, conn, monkeypatch, capsys, record_provider_replies,
    central_duty, outcome, role_fit, quota, refusal,
):
    import json
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import nullcontext
    from hashlib import sha256
    from unittest.mock import Mock

    from langchain_openai import ChatOpenAI
    from rolewatch import graph, paid_usage, store

    monkeypatch.delenv("EXA_API_KEY", raising=False)
    if quota:
        monkeypatch.setenv("EXA_API_KEY", "stub")
        research = Mock(return_value=(({"url": "https://example.test/careers", "text": "We hire in Brazil."},), None))
        monkeypatch.setattr(graph, "research_employer", research)
        if quota == "workspace":
            monkeypatch.setattr(screening_runs, "DAILY_SCREENING_CALLS", 1)
        else:
            limit = paid_usage.PaidUsageLimit("Daily OpenAI limit reached.", date(2026, 1, 1))
            monkeypatch.setattr(paid_usage, "reserve_call", Mock(side_effect=[None, limit]))
    assert api_client.put("/api/criteria", json={
        "residence": "BR", "salary_minimum": 110_000, "skills": ["Build production agent systems"],
    }).status_code == 200
    assert api_client.put("/api/profile", json={
        "facts": [{"id": "agents", "text": "Built production agent systems."}], "languages": [],
    }).status_code == 200
    posting = {**POSTING, "location": "Remote", "workplace": "remote",
               "countries": [], "location_scope": "unknown"}
    run = enqueue_run(conn, "live")
    assert version_posting(conn, posting, store.profile_data(conn), run)
    conn.execute("UPDATE runs SET state='screening' WHERE id=%s", (run,))
    job_id = posting_id(posting)
    record_presence(conn, "worker-fixture", [job_id])

    parsed = {
        "outcome": "strong", "reason": "The work matches.", "uncertainties": [],
        "evidence": [{"quote": posting["description"], "fact_ids": ["agents"]}], "central_duty": central_duty,
        "primary_work": "target", "requirements_fit": "met",
        "eligibility": {
                        "employer": {"country": None, "quote": None, "source": None}},
    }
    message = {"role": "assistant", "content": None if refusal else json.dumps(parsed)}
    if refusal == "model":
        message["refusal"] = "Private refusal detail"
    if refusal:
        call = ("fixture-workspace", date(2026, 1, 1), "openai", Decimal("0.10"))
        record = Mock()
        monkeypatch.setattr(paid_usage, "reserve_call", Mock(return_value=call))
        monkeypatch.setattr(paid_usage, "record_usage", record)
    respond = Mock(return_value=httpx.Response(200, json={
        "id": "chatcmpl-test", "object": "chat.completion", "created": 0, "model": "gpt-6.1-terra",
        "choices": [{"index": 0, "finish_reason": "content_filter" if refusal == "content_filter" else "stop",
                     "message": message}],
        "usage": {"prompt_tokens": 1600, "completion_tokens": 10, "total_tokens": 1610},
    }))
    recorded = central_duty == POSTING["description"] and quota is None
    context = record_provider_replies() if recorded else nullcontext((None, None))
    with (httpx.Client(transport=httpx.MockTransport(respond)) as http,
          ThreadPoolExecutor(max_workers=1) as pool, context as (records, replay)):
        model = ChatOpenAI(model="gpt-6.1-terra", api_key="fixture", max_retries=0, http_client=http)
        monkeypatch.setattr(paid_usage, "init_chat_model", lambda *_args, **_options: model)
        monkeypatch.setattr(graph, "structured_model", paid_usage.structured_model.__wrapped__)
        assert process_next(pool)

    if recorded:
        saved, = conn.execute("SELECT input FROM assessments WHERE job_id=%s", (job_id,)).fetchall()
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        with paid_usage.replay_provider_calls(replay, providers={"openai"}):
            output = worker.SCREENING_GRAPH.invoke(saved)
        assert output["result"]["outcome"] == outcome
        assert (output["input_tokens"], output["output_tokens"]) == (1600, 10)
        (provider, step, identity), (maximum, reply) = next(iter(records.items()))
        assert (provider, step) == ("openai", "screening_assessment")
        assert maximum > reply["dollars"] > 0 and reply["latency_ms"] >= 0
    respond.assert_called_once()
    if quota:
        research.assert_called_once()
    request = json.loads(respond.call_args.args[0].content)
    assert request.get("max_completion_tokens") == (paid_usage.OPENAI_OUTPUT_TOKEN_LIMIT if refusal or recorded else None)
    assert request.get("service_tier") == ("default" if refusal or recorded else None)
    if recorded:
        identity = json.loads(identity)
        for option in ("max_completion_tokens", "service_tier"):
            assert identity[option] == request[option]
    system, user = request["messages"]
    assert request["prompt_cache_key"] == "rolewatch-" + sha256(system["content"].encode()).hexdigest()[:24]
    payload = json.loads(user["content"])
    assert payload["residence_country"] == "Brazil"
    assert payload["search_criteria"]["salary_minimum"] == 110_000
    if refusal:
        record.assert_called_once_with(call, input_tokens=1600, output_tokens=10, estimated_dollars=Decimal("0.00165"))
        saved = conn.execute("SELECT state,attempts,retry_at,result,error FROM assessments WHERE job_id=%s", (job_id,)).fetchone()
        assert (saved["state"], saved["attempts"], saved["result"]) == ("queued", 1, None)
        assert saved["retry_at"] is not None
        assert "Private refusal detail" not in saved["error"]
        assert "Private refusal detail" not in capsys.readouterr().out
        issue = conn.execute("SELECT category FROM run_steps WHERE run_id=%s AND stage='screening'", (run,)).fetchone()
        assert issue["category"] == "model_refusal"
        from langchain_core.messages import AIMessage

        monkeypatch.setattr(graph, "invoke_screening", Mock(side_effect=graph.ModelRefusalError(
            raw_message=AIMessage(content=""),
        )))
        matcher = graph.build_graph()
        for _ in range(screening_runs.MAX_ATTEMPTS - 1):
            conn.execute("UPDATE assessments SET retry_at=now() WHERE job_id=%s", (job_id,))
            task, = claim_test_assessments(conn)
            worker.assess(task, matcher)
        opening, = api_client.get("/api/jobs/browse", params={"queue": "review"}).json()["jobs"]
        assert (opening["id"], opening["outcome"]) == (job_id, "needs_review")
        return
    response = api_client.get("/api/jobs/browse", params={"queue": "review"})
    assert response.status_code == 200
    opening, = response.json()["jobs"]
    assert opening["id"] == job_id
    assert (opening["outcome"], opening["fit"]["role"]) == (outcome, role_fit)
    assert opening["fit"]["location"] == "unknown"
    assert opening["screening_stage"] == "assessment"
    detail = api_client.get(f"/api/jobs/{job_id}").json()
    assert "Eligibility from your country of residence is unconfirmed." in detail["uncertainties"]


@pytest.mark.parametrize("failure", ["daily", "lifetime", "lifetime_with_location_conflict", "missing_answer", "remote_after_switch"])
def test_worker_recovers_from_an_unavailable_confirmation(monkeypatch, conn, profile, failure):
    from rolewatch import graph, jev, store
    from rolewatch.paid_usage import ACCOUNT_SCREENING, PaidUsageLimit

    duty = POSTING["description"]
    restriction = "U.S. citizenship is required for this role."
    alternative = "Applicants must already hold a Canadian work permit."
    remote = "Hiring remotely from Brazil."
    posting = {**POSTING, "description": f"{duty}\n{alternative}\n{restriction}\n{remote}"}
    if failure in ("lifetime_with_location_conflict", "remote_after_switch"):
        posting["source_facts"] = {"applicant_locations": [
            {"source": "applicantLocation", "value": {"country": "US", "label": "United States"}},
        ]}
    fact = {"id": "context", "text": "Built production agent systems."}
    experience = "production agent monitoring"
    uncertainty = "The exact work remains unclear."
    profile = {**profile, "criteria": {"residence": "BR", "skills": ["Build production systems"], "authorized": ["BR"]}}
    profile["facts"] = [fact]
    run = enqueue_run(conn, "live")
    assert version_posting(conn, posting, profile, run)
    record_presence(conn, "requirements-board", [posting_id(posting)])
    if failure == "remote_after_switch":
        monkeypatch.setenv("ROLEWATCH_SCREENING_ENGINE", "luna")
        old_draft = {"route": "jev", "draft": {"card": graph.result("needs_review", "Older Jev draft.")}}
        provisional = {**old_draft["draft"]["card"], "screening_model": jev.MODEL, "screening_route": "jev",
                       "screening_completion_pending": True, "location_scope": "eligible"}
        conn.execute("""UPDATE assessments SET input=jsonb_set(input, '{screening_confirmation_checkpoint}', %s),result=%s
                      WHERE run_id=%s""", (Jsonb(old_draft), Jsonb(provisional), run))
    limit = PaidUsageLimit("Screening allowance reached", date(2050, 1, 1), reason=ACCOUNT_SCREENING)
    if failure.startswith("lifetime"):
        limit = PaidUsageLimit("Lifetime allowance used", None, reason="account_lifetime")
    checks = []

    def invoke(schema, _prompt, payload, *, step):
        if schema is graph.ModelAssessment:
            checks.append("assess")
            parsed = dict(outcome="strong", reason="The work matches.", uncertainties=[uncertainty],
                          evidence=[{"quote": duty, "fact_ids": [fact["id"]]}],
                          primary_work="target", requirements_fit="unknown", central_duty=duty,
                          eligibility={
                              "employer": {"country": None, "source": None, "quote": None},
                              "work_options": [{"arrangement": "remote", "status": "eligible", "source": 0, "quote": remote}],
                          },
                          requirement_conflicts=[
                              {"kind": "work_authorization", "country": "CA", "quote": alternative},
                              {"kind": "work_authorization", "country": "US", "quote": restriction},
                          ])
            if failure == "missing_answer":
                parsed.update(outcome="needs_review", profile_question={"experience": experience, "quote": duty})
            if failure == "remote_after_switch":
                parsed.update(requirements_fit="gaps", requirement_conflicts=[])
        elif step == "remote_option_confirmation":
            checks.append(step)
            parsed = None
        else:
            checks.append(payload["country"])
            if failure == "missing_answer":
                parsed = None
            elif checks.count("US") == 1 and payload["country"] == "US":
                raise limit
            else:
                parsed = {"confirmed": payload["country"] == "US"}
        return {"parsed": parsed}, {"model_calls": 1}

    monkeypatch.setattr(graph, "invoke_screening", invoke)
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    monkeypatch.setattr(screening_runs, "db", lambda: nullcontext(conn))
    matcher = graph.build_graph()
    screening_runs.settle_run(conn, run, collected=True)
    task, = claim_test_assessments(conn)
    worker.assess(task, matcher)
    read = "SELECT state,budget_deferred,retry_at,result FROM assessments WHERE version=%s"
    params = (task["version"],)
    if failure == "missing_answer":
        # Another opening supplied the answer while this assessment was pending.
        answer = {"id": graph.experience_fact_id(experience), "text": f"Experience with {experience}."}
        store.save_profile(conn, {**profile, "facts": [fact, answer]})
    if failure in ("missing_answer", "remote_after_switch"):
        for _ in range(screening_runs.MAX_ATTEMPTS - 1):
            conn.execute("UPDATE assessments SET retry_at=now() WHERE version=%s", params)
            retry, = claim_test_assessments(conn)
            worker.assess(retry, matcher)
    if failure != "daily":
        saved = conn.execute(read, params).fetchone()
        assert saved["state"] == "complete"
        result = saved["result"]
        assert result["evidence"] == [{"quote": duty, "fact_ids": [fact["id"]]}]
        assert uncertainty in result["uncertainties"]
        assert result["profile_facts"] == [fact]
        assert result["outcome"] == "needs_review"
        assert result["requirements_fit"] == "unknown"
        if failure == "missing_answer":
            assert result["screening_issues"] == ["screening_confirmation_unavailable"]
            recheck = conn.execute("""SELECT a.state,a.input FROM jobs j JOIN assessments a ON a.version=j.current_version
                                      WHERE j.id=%s AND a.version<>%s""", (posting_id(posting), task["version"])).fetchone()
            assert recheck["state"] == "queued" and answer in recheck["input"]["profile"]["facts"]
        elif failure == "remote_after_switch":
            assert checks == ["assess", "remote_option_confirmation"] * screening_runs.MAX_ATTEMPTS
            assert result["screening_issues"] == ["screening_confirmation_unavailable"]
            assert result["screening_route"] == "luna" and result["screening_model"] == graph.ASSESSMENT_MODEL
            assert result["location_scope"] == "unknown"
        else:
            expected_location = "unknown" if failure == "lifetime_with_location_conflict" else "eligible"
            assert result["location_scope"] == expected_location
        return
    assert conn.execute(read, params).fetchone() == {
        "state": "queued", "budget_deferred": True, "retry_at": limit.retry_at, "result": None,
    }
    checkpoint = conn.execute("SELECT input FROM assessments WHERE version=%s", params).fetchone()["input"]
    assert "screening_confirmation_checkpoint" in checkpoint and "jev_checkpoint" not in checkpoint
    conn.execute("UPDATE assessments SET retry_at=now() WHERE version=%s", params)
    task, = claim_test_assessments(conn)
    worker.assess(task, matcher)
    saved = conn.execute(read, params).fetchone()
    assert saved["state"] == "complete"
    assert saved["result"]["screening_criterion"] == "work_authorization"
    assert checks == ["assess", "CA", "US", "US"]


@pytest.mark.parametrize("legacy", [False, True], ids=["recorded-basis", "legacy"])
def test_refresh_reuses_grounded_exclusions_after_profile_edit(
    conn, api_client, search_connections, monkeypatch, legacy,
):
    from concurrent.futures import ThreadPoolExecutor

    from rolewatch import graph, store

    criteria = {"residence": "BR", "skills": ["Build agent systems"], "work_arrangements": ["remote"]}
    missing_experience = {"id": "no-clinical", "text": "I have never worked with clinical data."}
    profile = {"facts": [{"id": "agents", "text": "Built agent systems."}, missing_experience], "languages": []}
    assert api_client.put("/api/criteria", json=criteria).status_code == 200
    assert api_client.put("/api/profile", json=profile).status_code == 200

    duty = POSTING["description"]
    quote = "This role is on-site only."
    requirement = "Clinical data experience is required."
    profile_posting = {**POSTING, "description": f"{duty}\n{requirement}"}
    outside_role = {**POSTING, "key": "fixture:outside-role", "title": "Outside target"}
    onsite = {**POSTING, "key": "fixture:onsite", "title": "On-site engineer", "location": "São Paulo",
              "countries": [], "workplace": "onsite", "description": f"{duty} {quote}"}
    run = enqueue_run(conn, "live")
    original = store.profile_data(conn)
    for posting in (profile_posting, outside_role, onsite):
        assert version_posting(conn, posting, original, run)
    record_presence(conn, "worker-fixture", [posting_id(job) for job in (POSTING, outside_role, onsite)])
    conn.execute("UPDATE runs SET state='screening' WHERE id=%s", (run,))

    def screen(_schema, _prompt, data, *, step):
        if _schema is graph.PreferenceConflictConfirmation:
            assert data["quote"] == requirement
            assert data["profile_facts"] == [missing_experience]
            return {"parsed": {"confirmed": True}}, {"model_calls": 1}
        title = data["title"]
        reply = {
            "outcome": "excluded" if title == POSTING["title"] else "strong",
            "primary_work": "other" if title == outside_role["title"] else "target",
            "reason": "The candidate lacks required experience.", "central_duty": duty,
            "requirements_fit": "conflict" if title == POSTING["title"] else "met",
            "evidence": [{"quote": duty, "fact_ids": ["agents"]}], "uncertainties": [],
            "eligibility": {
                            "employer": {"country": None, "quote": None, "source": None}},
        }
        if title == onsite["title"]:
            reply["eligibility"]["work_options"] = [
                {"arrangement": "remote", "status": "unavailable", "quote": quote, "source": 0},
            ]
        if title == profile_posting["title"]:
            reply["qualification_conflict"] = {"quote": requirement, "fact_ids": [missing_experience["id"]]}
        return {"parsed": reply}, {"model_calls": 1}

    monkeypatch.setattr(graph, "invoke_screening", screen)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert process_next(pool)

    assert {row["job_id"]: row["basis"] for row in conn.execute(
        "SELECT job_id,result->>'exclusion_basis' AS basis FROM assessments"
    )} == {posting_id(POSTING): "profile", posting_id(outside_role): "criteria", posting_id(onsite): "criteria"}
    if legacy:
        conn.execute("UPDATE assessments SET result=result-'exclusion_basis'")
        # Older results could label the role as off-target while citing the candidate's experience.
        conn.execute("UPDATE assessments SET result=jsonb_set(result,'{evidence,0,fact_ids}','[\"agents\"]') WHERE job_id=%s",
                     (posting_id(outside_role),))

    profile["facts"][0]["text"] = "Built and operated agent systems."
    assert api_client.put("/api/profile", json=profile).status_code == 200
    updated = store.profile_data(conn)
    refresh = enqueue_run(conn, "live")
    assert version_posting(conn, profile_posting, updated, refresh)
    assert version_posting(conn, outside_role, updated, refresh) == legacy
    assert not version_posting(conn, onsite, updated, refresh)
    openings = api_client.get("/api/jobs/browse", params={"queue": "screened_out"}).json()["jobs"]
    arrangement = next(job for job in openings if job["id"] == posting_id(onsite))
    assert (arrangement["screening_stage"], arrangement["reason"]) == ("geography", graph.ARRANGEMENT_CONFLICT_REASON)
    assert version_posting(conn, {**outside_role, "description": "Own something new."}, updated, refresh)


def test_screening_allowances_are_atomic_and_scoped_to_the_workspace(disposable_database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from rolewatch import store

    monkeypatch.setattr(screening_runs, "DAILY_SCREENING_CALLS", 2)
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    monkeypatch.setenv("ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT", "3")
    store.allow_workspace_email("alice@example.test")
    store.allow_workspace_email("bob@example.test")
    alice, _ = store.provision_workspace("user_alice", "alice@example.test")
    bob, _ = store.provision_workspace("user_bob", "bob@example.test")

    with store.connection_pool() as connections, ThreadPoolExecutor(max_workers=6) as threads:
        def try_reserving(workspace):
            with store.bind_connection_pool(connections), store.bind_workspace(workspace):
                try:
                    screening_runs.reserve_screening_call()
                except worker.PaidUsageLimit:
                    return False
                return True

        assert sum(threads.map(try_reserving, [alice] * 6)) == 3
        assert sum(threads.map(try_reserving, [bob] * 6)) == 2


def test_jev_provider_limit_does_not_spend_screening_allowance(workspace_database, monkeypatch):
    from rolewatch import graph, jev, paid_usage, store

    monkeypatch.setenv("ROLEWATCH_JEV_DAILY_CALL_LIMIT", "1")
    assert paid_usage.reserve_call("jev", Decimal("0.01"))
    monkeypatch.setattr(jev, "read_response", lambda *_: pytest.fail("Jev request passed the provider limit"))
    token = graph.screening_call_guard.set(screening_runs.reserve_screening_call)
    try:
        with pytest.raises(paid_usage.PaidUsageLimit, match="daily jev call limit"):
            jev.evaluate({}, {"match": {"type": "boolean"}}, "fixture", step="early_exclusion")
    finally:
        graph.screening_call_guard.reset(token)
    with store.db() as conn:
        assert conn.execute("SELECT used FROM screening_usage").fetchone() is None


@pytest.mark.parametrize("transition", ["stays_obsolete", "becomes_obsolete", "becomes_current"])
def test_assessment_start_rechecks_versions_during_collection(monkeypatch, conn, profile, transition):
    from types import SimpleNamespace

    old = {**POSTING, "key": "fixture:overlap"}
    changed = {**old, "description": "Updated agent runtime work."}
    morning = enqueue_run(conn, "live")
    assert version_posting(conn, old, profile, morning)
    record_presence(conn, "overlap-test", [posting_id(old)])
    screening_runs.settle_run(conn, morning, collected=True)
    evening = enqueue_run(conn, "live")
    assert screening_runs.claim_run(conn, uuid4())["id"] == evening
    if transition == "becomes_obsolete":
        (task,) = claim_test_assessments(conn)
    assert version_posting(conn, changed, profile, evening)
    if transition != "becomes_obsolete":
        (task,) = claim_test_assessments(conn)
    assert task["run_id"] == morning and not task["recheck"]
    assert not claim_test_assessments(conn)
    if transition == "becomes_current":
        assert not version_posting(conn, old, profile, evening)
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    model = SimpleNamespace(invoke=lambda _, **_config: {"result": {"outcome": "strong"}})
    worker.assess(task, model)
    expected = "complete" if transition == "becomes_current" else "superseded"
    assert conn.execute("SELECT state FROM assessments WHERE version=%s", (task["version"],)).fetchone()["state"] == expected
    screening_runs.settle_run(conn, evening, collected=True)
    (current,) = claim_test_assessments(conn)
    assert current["run_id"] == evening and current["recheck"] == (expected == "complete")
    if expected == "superseded":
        assert version_posting(conn, old, profile, evening)
        (reclaimed,) = claim_test_assessments(conn)
        assert reclaimed["version"] == task["version"]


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


@pytest.mark.parametrize("status", ["Submitted", "Decided not to apply"])
@pytest.mark.parametrize(("field", "change"), [
    ("raw", {"screening_locations": ["Canada"]}), ("raw", {"employmentType": "PartTime"}),
    ("salary_cap", {"currency": "CAD"}),
], ids=["hiring-area", "employment-type", "pay-currency"])
def test_reposts_share_application_history_only_when_terms_match(conn, profile, status, field, change):
    posting = {**repost_fixture(), "salary": "$120k per year",
               "salary_cap": {"currency": "USD", "annual_maximum": 120000}}
    posting["raw"]["employmentType"] = "FullTime"
    main = {**posting, "key": "repost-first", "url": "https://jobs.ashbyhq.com/repostfixture/first"}
    duplicate = {**posting, "key": "repost-copy", "url": "https://jobs.ashbyhq.com/repostfixture/copy",
                 "raw": {**posting["raw"], "employmentType": "Full-time"}}
    run = enqueue_run(conn, "search")
    job_id, queued, _ = ingest_posting(conn, main, profile, run)
    assert queued
    record_status(conn, job_id, status)
    assert ingest_posting(conn, duplicate, profile, run, listed_urls={duplicate["url"]}) == (job_id, False, "tracked")
    changed = {**duplicate, "key": "repost-different", "url": "https://jobs.ashbyhq.com/repostfixture/different",
               field: {**duplicate[field], **change}}
    other = posting_id(changed)
    assert ingest_posting(conn, changed, profile, run, listed_urls={changed["url"]}) == (other, True, "verified")
    rows = conn.execute("SELECT id, status FROM jobs WHERE id = ANY(%s)", ([job_id, other],))
    assert {row["id"]: row["status"] for row in rows} == {job_id: status, other: "Not applied yet"}


def test_teamtailor_reposts_with_different_locations_stay_separate(search_stack, conn):
    from rolewatch.store import ingest_posting, profile_data

    run = enqueue_run(conn, "live")
    jobs = []
    for req, location in [(81231, "New York, United States"), (81232, "São Paulo, Brazil")]:
        posting = {**repost_fixture(), "key": f"teamtailor:regionalfixture:{req}", "location": location,
                   "url": f"https://regionalfixture.teamtailor.com/jobs/{req}-data-engineer",
                   "raw": {"screening_locations": [], "place_labels": [location], "workplaceType": "Remote"}}
        jobs.append(ingest_posting(conn, posting, profile_data(conn), run, listed_urls={posting["url"]})[0])
    assert len(set(jobs)) == 2


@pytest.mark.parametrize(("kind", "refresh_path"), [("greenhouse", "watch"), ("greenhouse", "verify"), ("teamtailor", "verify")])
def test_expired_repost_link_does_not_hide_live_replacement(search_stack, monkeypatch, kind, refresh_path, conn):
    from rolewatch.collector import _normalize
    from rolewatch.store import add_source

    tenant = f"replacement{kind}{refresh_path}"
    if kind == "greenhouse":
        board_url = f"https://boards-api.greenhouse.io/v1/boards/{tenant}/jobs"
        posting_urls = [f"https://job-boards.greenhouse.io/{tenant}/jobs/{req}" for req in (82411, 82412)]
    else:
        board_url = f"https://{tenant}.teamtailor.com/jobs"
        posting_urls = [f"{board_url}/{req}-data-engineer" for req in (82411, 82412)]
    board = add_source(conn, "Replacement Fixture", kind, board_url)
    original, replacement = [
        _normalize(board, {"id": req, "title": "Data Engineer", "content": repost_fixture()["description"],
                           "absolute_url": url, "applyUrl": url + "/apply",
                           "location": {"name": "Remote Brazil"}, "place_labels": ["Remote Brazil"]})
        for req, url in zip((82411, 82412), posting_urls, strict=True)
    ]
    monkeypatch.setattr(discovery_leads, "collect", lambda _board, **_kwargs: [original])
    first_run = verify_discovery_leads(conn, original["url"])
    job_id = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s", (first_run,)).fetchone()["job_id"]
    monkeypatch.setattr(discovery_leads, "collect", lambda _board, **kwargs: [replacement] if
                        not kwargs.get("exact_urls") or replacement["url"] in kwargs["exact_urls"] else [])
    if refresh_path == "verify":
        verify_discovery_leads(conn, replacement["url"])
    else:
        refresh = enqueue_run(conn, "live")
        run = conn.execute("SELECT * FROM runs WHERE id=%s", (refresh,)).fetchone()
        monkeypatch.setattr(worker, "collect", lambda source: [replacement] if source["id"] == board["id"] else [])
        worker.process_run(run)

    verify_discovery_leads(conn, original["url"])
    visible, = conn.execute("""SELECT j.id,j.url,j.posting->>'application_url' AS apply_url
                               FROM jobs j JOIN job_sources s ON s.job_id=j.id
                               WHERE s.source_id=%s AND s.on_board""", (board["id"],)).fetchall()
    # Per-requisition verification can confirm each link but cannot infer a replacement.
    expected_id = posting_id(replacement) if kind == "teamtailor" else job_id
    assert visible == {"id": expected_id, "url": replacement["url"], "apply_url": replacement["application_url"]}
    monkeypatch.setattr(discovery_leads, "collect", lambda _board, **_kwargs: [])
    verify_discovery_leads(conn, replacement["url"])
    assert not conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s AND source_id=%s",
                            (expected_id, board["id"])).fetchone()["on_board"]


def test_shared_application_link_preserves_copies_with_saved_decisions(conn, profile):
    copy = {**POSTING, "key": "ashby:api.ashbyhq.com:alternate:copy", "url": "https://jobs.ashbyhq.com/alternate/copy"}
    run = enqueue_run(conn, "live")
    applied_id, _, _ = ingest_posting(conn, POSTING, profile, run)
    copy_id, _, _ = ingest_posting(conn, copy, profile, run)
    record_status(conn, applied_id, "Submitted")
    record_status(conn, copy_id, "Submitted")
    event_id = record_status(conn, copy_id, "Not applied yet")

    ingest_posting(conn, {**copy, "application_url": POSTING["url"]}, profile, run)
    assert conn.execute("SELECT duplicate_of FROM jobs WHERE id=%s", (copy_id,)).fetchone()["duplicate_of"] is None
    assert conn.execute("SELECT job_id FROM application_events WHERE id=%s", (event_id,)).fetchone()["job_id"] == copy_id


def test_web_duplicate_keeps_active_native_and_tracked_status(conn):
    from rolewatch.store import ingest_posting
    uid = '990a102e-3596-49ac-b527-9addc25771c4'
    ats = {'company': 'TRM Labs', 'title': 'Data Engineer', 'key': 'ashby:test:' + uid,
           'url': 'https://jobs.ashbyhq.com/trm-labs/' + uid, 'description': 'Native content'}
    web = {**ats, 'key': 'web:example', 'url': 'https://trmlabs.com/careers/' + uid, 'description': 'Web content'}
    run = enqueue_run(conn, 'live')
    assert ingest_posting(conn, ats, {'facts': [], 'languages': []}, run)[1]
    record_presence(conn, 'native-board', [posting_id(ats)])
    resolved, queued, _ = ingest_posting(conn, web, {'facts': [], 'languages': []}, run)
    assert resolved == posting_id(ats) and not queued
    assert conn.execute('SELECT posting FROM jobs WHERE id=%s', (resolved,)).fetchone()['posting']['description'] == 'Native content'
    conn.execute("UPDATE jobs SET status='Submitted' WHERE id=%s", (resolved,))
    assert ingest_posting(conn, web, {'facts': [], 'languages': []}, run) == (resolved, False, 'tracked')


def test_web_first_then_active_board_does_not_thrash(conn, profile):
    from rolewatch.collector import _normalize
    from rolewatch.graph import posting_sources

    uid = '4ab47068-65ee-4f77-bf67-e930f9e29498'
    web = {'company': 'Example', 'title': 'Engineer', 'key': 'web:example-2',
           'url': 'https://example.com/careers/' + uid, 'description': 'Web content'}
    board = {'kind': 'ashby', 'name': 'Example', 'url': 'https://api.ashbyhq.com/posting-api/job-board/example'}
    ats = _normalize(board, {'id': uid, 'title': 'Engineer', 'jobUrl': 'https://jobs.ashbyhq.com/example/' + uid,
                             'descriptionPlain': 'Native content', 'workplaceType': 'Remote', 'location': 'Canada'})
    run = enqueue_run(conn, 'live')
    canonical, _, _ = ingest_posting(conn, web, profile, run)
    assert ingest_posting(conn, ats, profile, run)[0] == canonical
    record_presence(conn, 'native-board', [canonical])
    assert ingest_posting(conn, web, profile, run)[:2] == (canonical, False)
    saved = conn.execute('''SELECT a.input->'posting' AS posting FROM jobs j
                            JOIN assessments a ON a.version=j.current_version WHERE j.id=%s''',
                         (canonical,)).fetchone()['posting']
    assert saved['key'] == web['key']
    assert saved['description'] == ats['description']
    assert posting_sources(saved)[0]['remote_posting_locations'] == 'Canada'


@pytest.fixture
def web_posting():
    def opening(url, home):
        return {"key": "web:" + url, "url": url, "company": "Fixture Employer", "title": "Data Engineer",
                "description": "Build and maintain data pipelines.",
                "application_url": "https://jobs.ashbyhq.com/fixture-employer/req",
                "raw": {"publisher": {"homepage": home}}}
    return opening


@pytest.mark.parametrize("same_publisher", [True, False], ids=["same-publisher", "different-publishers"])
def test_web_requisition_matches_respect_publisher_domain(conn, profile, web_posting, same_publisher):
    original = web_posting("https://fixture-employer.com/jobs/engineer", "https://fixture-employer.com/")
    new_home = "https://www.fixture-employer.com/" if same_publisher else "https://other-fixture.com/"
    incoming = web_posting("https://fixture-careers.com/jobs/engineer", new_home)
    run = enqueue_run(conn, "search")
    original_id, _, _ = ingest_posting(conn, original, profile, run)
    incoming_id, _, _ = ingest_posting(conn, incoming, profile, run)

    if same_publisher:
        assert incoming_id == original_id
        expected = {original_id: incoming["url"]}
    else:
        assert incoming_id != original_id
        expected = {original_id: original["url"], incoming_id: incoming["url"]}
    assert {row["id"]: row["url"] for row in conn.execute("SELECT id,url FROM jobs")} == expected


def test_web_refresh_keeps_publisher_evidence_for_the_same_posting_url(conn, profile, web_posting):
    url = "https://fixture-careers.com/jobs/engineer"
    original = web_posting(url, "https://fixture-employer.com/")
    incoming = web_posting(url, "https://other-fixture.com/")
    incoming["description"] = "Build data pipelines and monitor their reliability."
    run = enqueue_run(conn, "search")
    job_id, _, _ = ingest_posting(conn, original, profile, run)
    assert ingest_posting(conn, incoming, profile, run)[0] == job_id
    saved = conn.execute("SELECT posting FROM jobs WHERE id=%s", (job_id,)).fetchone()["posting"]
    assert saved["description"] == incoming["description"]
    assert saved["raw"]["publisher"] == original["raw"]["publisher"]


def test_old_web_key_cannot_reclaim_opening_after_publisher_redirect(conn, profile, web_posting):
    original = web_posting("https://fixture-employer.com/jobs/engineer", "https://fixture-employer.com/")
    moved = web_posting("https://fixture-careers.com/jobs/engineer", "https://fixture-careers.com/")
    run = enqueue_run(conn, "search")
    job_id, _, _ = ingest_posting(conn, original, profile, run)
    source = "web:" + digest(original["url"])[:20]
    record_presence(conn, source, [job_id])
    assert ingest_posting(conn, moved, profile, run, redirect_sources=[source])[0] == job_id

    assert ingest_posting(conn, original, profile, run) == (None, False, "unverified")
    assert conn.execute("SELECT id,url FROM jobs").fetchall() == [{"id": job_id, "url": moved["url"]}]


def test_status_events_are_recorded_only_for_a_change_to_a_known_job(conn):
    conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                    VALUES ('job','Engineer','Example','https://example.test/job','v1','{}')""")
    assert record_status(conn, "missing", "Submitted") is None
    assert record_status(conn, "job", "Not applied yet") is None
    assert not conn.execute("SELECT 1 FROM application_events").fetchone()
    event_id = record_status(conn, "job", "Submitted")
    assert isinstance(event_id, int)
    assert record_status(conn, "job", "Submitted") is None
    assert conn.execute("SELECT id,job_id,status FROM application_events").fetchall() == [
        {"id": event_id, "job_id": "job", "status": "Submitted"},
    ]


@pytest.mark.parametrize(("state", "source_states", "pending", "expected"), [
    ("screening", ["error"], True, "screening"),
    ("screening", ["error"], False, "partial"),
    ("screening", ["ok"], False, "complete"),
    ("queued", ["ok"], False, "queued"),
    ("screening", [], False, "partial"),
])
def test_settle_run_waits_for_assessments_and_reports_collection_failures(
    conn, profile, state, source_states, pending, expected,
):
    run_id = enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET state=%s WHERE id=%s", (state, run_id))
    for index, source_state in enumerate(source_states):
        screening_runs.save_run_step(conn, run_id, f"board:{index}", "Board", state=source_state)
    if pending:
        assert version_posting(conn, POSTING, profile, run_id)
    screening_runs.settle_run(conn, run_id)
    row = conn.execute("SELECT state,finished_at FROM runs WHERE id=%s", (run_id,)).fetchone()
    assert row["state"] == expected
    assert (row["finished_at"] is not None) == (expected in ("complete", "partial"))


def test_exact_employer_or_domain_exclusions_suppress_without_blocking_tracked_refresh(conn):
    from rolewatch.store import employer_suppression, lead_suppression, posting_id

    posting = {"key": "feed:role", "company": "Acme", "url": "https://jobs.example.org/role"}
    job_id = posting_id(posting)
    conn.execute("INSERT INTO employer_exclusions(name) VALUES ('acme'), ('domain:example.org')")
    assert employer_suppression(conn, {**posting, "url": "https://somewhere.test"}) == "excluded"
    assert lead_suppression(conn, "https://careers.example.org/role") == "excluded"
    assert lead_suppression(conn, "https://notexample.org/role") is None
    conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,status)
                    VALUES (%s,'Engineer','Acme',%s,'v1','{}','Submitted')""", (job_id, posting["url"]))
    assert employer_suppression(conn, posting) == "tracked"


def test_worker_recovery_requeues_interrupted_work_only(conn):
    from psycopg.types.json import Jsonb
    from rolewatch.store import posting_id

    posting = {**POSTING, "key": "fixture:recovery", "url": "https://example.test/recovery", "location": "Hong Kong"}
    job_id = posting_id(posting)
    conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                    VALUES (%s,%s,%s,%s,'saved-result',%s)""",
                 (job_id, posting["title"], posting["company"], posting["url"], Jsonb(posting)))
    record_presence(conn, "recovery-fixture", [job_id])
    data = Jsonb({"posting": posting, "profile": {}, "mode": "model", "policy": "old-policy"})
    conn.execute("""INSERT INTO assessments(version,job_id,state,input,result) VALUES
                    ('saved-result',%s,'complete',%s,%s), ('interrupted',%s,'running',%s,NULL)""",
                 (job_id, data, Jsonb({"outcome": "strong"}), job_id, data))

    expire_claims(conn)

    assert conn.execute("SELECT current_version FROM jobs WHERE id=%s", (job_id,)).fetchone() == {
        "current_version": "saved-result",
    }
    assert conn.execute("SELECT version,state FROM assessments WHERE job_id=%s ORDER BY version",
                        (job_id,)).fetchall() == [
        {"version": "interrupted", "state": "queued"},
        {"version": "saved-result", "state": "complete"},
    ]


def test_watched_greenhouse_reuses_pay_on_the_same_revision_after_web_discovery(search_stack, monkeypatch, conn):
    from rolewatch import collector, source_http
    from rolewatch.store import add_source, profile_data

    board = add_source(conn, "Fixture", "greenhouse", "https://boards-api.greenhouse.io/v1/boards/fixture/jobs")
    raw = {"id": 100, "title": "AI Engineer", "absolute_url": "https://job-boards.greenhouse.io/fixture/jobs/100",
           "content": "Build production AI systems.", "updated_at": "2026-12-02T00:00:00Z",
           "metadata": [{"name": "Workplace Type", "value": "Remote"}]}
    other = {**raw, "id": 101, "title": "Sales Manager",
             "absolute_url": "https://job-boards.greenhouse.io/fixture/jobs/101"}
    web = {**POSTING, "key": "web:pay-fixture", "url": "https://fixture.com/careers/100",
           "application_url": raw["absolute_url"]}
    prior = enqueue_run(conn, "live")
    canonical, _, _ = ingest_posting(conn, web, profile_data(conn), prior)
    ranges = [{"min_cents": 10000000, "max_cents": 12000000, "currency_type": "USD"}]
    calls = []

    def fetch(url, **options):
        if url == board["url"] + "?content=true":
            return {"jobs": [raw, other]}
        assert options == {"timeout": 5, "max_bytes": 2_000_000}
        calls.append(url)
        if len(calls) > 1:
            raise TimeoutError("detail unavailable")
        return {"id": raw["id"], "title": "Detail title", "pay_input_ranges": ranges}

    monkeypatch.setattr(worker, "collect", collector.collect)
    monkeypatch.setattr(worker, "triage_titles", lambda *_: ({"Sales Manager"}, {}))
    monkeypatch.setattr(source_http, "fetch_json", fetch)

    versions = []
    for revision in ("2026-12-02T00:00:00Z", "2026-12-02T00:00:00Z", "2026-12-03T00:00:00Z"):
        raw["updated_at"] = revision
        run_id = enqueue_run(conn, "live")
        worker.process_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
        saved = conn.execute("""SELECT j.posting, a.input, a.version FROM jobs j JOIN assessments a ON j.current_version=a.version
                                WHERE j.id=%s""", (canonical,)).fetchone()
        versions.append(saved["version"])
        posting = saved["input"]["posting"]
        assert posting["url"] == raw["absolute_url"]
        assert posting["title"] == raw["title"]
        assert posting["workplace"] == "remote" and posting["salary_cap"] is None
        assert "raw" not in posting
        if revision.startswith("2026-12-02"):
            assert posting["salary"] == "USD 100,000–120,000"
            assert posting["source_facts"]["pay"] == [{"source": "pay_input_ranges", "value": ranges}]
        else:
            assert posting["salary"] == "Not disclosed"
            assert "pay_input_ranges" not in saved["posting"]["raw"]
            assert "pay" not in posting["source_facts"]

    assert versions[0] == versions[1] != versions[2]
    assert calls == [board["url"] + "/100?pay_transparency=true"] * 2


def test_greenhouse_pay_read_limit_spans_boards_and_worker_restart(search_stack, monkeypatch, conn):
    from rolewatch import collector
    from rolewatch.store import add_source

    for name in ("alpha", "beta", "gamma"):
        add_source(conn, name, "greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{name}/jobs")

    def collect(source, **_):
        return [collector._normalize(source, {
            "id": 100, "title": "AI Engineer",
            "absolute_url": f"https://job-boards.greenhouse.io/{source['name']}/jobs/100",
            "content": "Build production AI systems.", "updated_at": "2026-12-02T00:00:00Z",
        })]

    reads = []

    def read_pay(source, posting):
        reads.append(source["id"])
        if len(reads) == 1:
            raise KeyboardInterrupt
        return posting

    monkeypatch.setattr(worker, "collect", collect)
    monkeypatch.setattr(worker, "enrich_greenhouse_pay", read_pay)
    monkeypatch.setattr(worker, "GREENHOUSE_PAY_DETAILS_PER_RUN", 2)
    run_id = enqueue_run(conn, "live")
    with pytest.raises(KeyboardInterrupt):
        worker.process_run(screening_runs.claim_run(conn, uuid4()))
    expire_claims(conn)
    worker.process_run(screening_runs.claim_run(conn, uuid4()))

    assert len(reads) == 2
    run = conn.execute("SELECT seen,greenhouse_pay_reads FROM runs WHERE id=%s", (run_id,)).fetchone()
    assert run == {"seen": 3, "greenhouse_pay_reads": 2}


@pytest.mark.parametrize("failed_read", ["listing", "detail", "retry"])
def test_failed_board_read_preserves_unseen_postings(search_stack, monkeypatch, conn, failed_read):
    from rolewatch import collector
    from rolewatch.store import add_source, profile_data

    client, _ = search_stack
    board = add_source(conn, "Partial Fixture", "workday",
                       "https://partial.wd1.myworkdayjobs.com/wday/cxs/partial/Careers/jobs")
    old_url = "https://partial.wd1.myworkdayjobs.com/Careers/job/Engineer_JR2"
    old = {**POSTING, "key": "workday:partial:jr2", "url": old_url}
    closed = {**old, "key": "workday:partial:jr3", "url": old_url.replace("JR2", "JR3")}
    prior = enqueue_run(conn, "search")
    profile = profile_data(conn)
    assert version_posting(conn, old, profile, prior)
    assert version_posting(conn, closed, profile, prior)
    record_presence(conn, board["id"], [posting_id(old), posting_id(closed)])
    conn.execute("DELETE FROM sources WHERE id<>%s", (board["id"],))
    listing_checks = 0
    rate_limited = failed_read == "retry"

    def fetch(url, payload=None):
        nonlocal listing_checks
        if payload is not None:
            listing_checks += 1
            if failed_read == "listing":
                raise TimeoutError("board timed out")
            if failed_read == "detail":
                return {"total": 0, "jobPostings": []}
            if listing_checks > 1:
                raise workday.WorkdayRateLimited(url, 60, attempted=True)
            return {"total": 2, "jobPostings": [{"externalPath": "/job/Engineer_JR1"},
                                                {"externalPath": "/job/Engineer_JR2"}]}
        if url.endswith("JR2"):
            if rate_limited:
                raise workday.WorkdayRateLimited(url, 60, attempted=True)
            raise TimeoutError("posting timed out")
        if url.endswith("JR3"):
            raise HTTPError(url, 410, "Posting gone", None, None)
        return {"jobPostingInfo": {"jobReqId": "JR1", "title": "Engineer", "canApply": True,
                                   "jobDescription": "Build systems."}}

    monkeypatch.setattr(workday, "fetch_json", fetch)
    monkeypatch.setattr(worker, "collect", collector.collect)
    slot = datetime.now(UTC).replace(hour=19, minute=0, second=0, microsecond=0) + timedelta(days=1)
    conn.execute("UPDATE runs SET state='complete',created_at=%s WHERE id=%s",
                 (slot.replace(hour=8), prior))
    assert client.put("/api/schedule", json={"mode": "daily", "times": ["19:00"], "timezone": "UTC"}).status_code == 200
    assert worker.queue_scheduled_run(slot, now=slot)
    run = screening_runs.claim_run(conn, uuid4())
    assert run["kind"] == "live"
    worker.process_run(run)
    run_id = run["id"]
    run = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()
    assert run["seen"] == int(rate_limited)
    step, = conn.execute("SELECT state FROM run_steps WHERE run_id=%s", (run_id,)).fetchall()
    assert step["state"] == ("error" if failed_read == "listing" else "partial")
    assert listing_checks == (2 if rate_limited else 1)
    assert client.get(f"/api/jobs/{posting_id(old)}").json()["has_live_source"]
    assert client.get(f"/api/jobs/{posting_id(closed)}").json()["has_live_source"] is (failed_read == "listing")
    new_url = "https://partial.wd1.myworkdayjobs.com/Careers/job/Engineer_JR1"
    assert bool(conn.execute("SELECT 1 FROM jobs WHERE url=%s", (new_url,)).fetchone()) is rate_limited
    conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s", (run_id,))
    screening_runs.settle_run(conn, run_id)
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (run_id,)).fetchone()["state"] == "partial"
    result = next(row for row in client.get("/api/runs").json() if row["id"] == str(run_id))
    failure, = result["source_failures"]
    assert failure["category"] == ("rate_limited" if rate_limited else "temporarily_unavailable")
    assert failure["error"] == {"listing": "TimeoutError: board timed out", "detail": "TimeoutError: posting timed out",
                                "retry": None}[failed_read]


def test_partial_board_does_not_replace_an_unseen_matching_posting(search_stack, monkeypatch, conn):
    from rolewatch.collector import PartialBoardRead
    from rolewatch.store import add_source, profile_data

    board = add_source(conn, "Repostfixture", "teamtailor", "https://repostfixture.teamtailor.com/jobs")
    old = {**repost_fixture(), "key": "teamtailor:repostfixture:81231",
           "url": "https://repostfixture.teamtailor.com/jobs/81231-data-engineer"}
    replacement = {**old, "key": "teamtailor:repostfixture:81232",
                   "url": "https://repostfixture.teamtailor.com/jobs/81232-data-engineer"}
    prior = enqueue_run(conn, "live")
    version_posting(conn, old, profile_data(conn), prior)
    old_id = digest(old["key"])[:24]
    record_presence(conn, board["id"], [old_id])
    conn.execute("DELETE FROM sources WHERE id<>%s", (board["id"],))

    def partial(*args, **kwargs):
        raise PartialBoardRead([replacement], TimeoutError("posting timed out"))

    monkeypatch.setattr(worker, "collect", partial)
    run_id = enqueue_run(conn, "live")
    worker.process_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
    assert conn.execute("SELECT url FROM jobs WHERE id=%s", (old_id,)).fetchone()["url"] == old["url"]


def test_failed_board_lead_batch_preserves_old_listing_until_replacement_is_saved(search_stack, monkeypatch, conn):
    from rolewatch.store import add_source, profile_data

    board = add_source(conn, "Repostfixture", "teamtailor", "https://repostfixture.teamtailor.com/jobs")
    old = {**repost_fixture(), "key": "teamtailor:repostfixture:81231",
           "url": "https://repostfixture.teamtailor.com/jobs/81231-data-engineer", "raw": {"id": "81231"}}
    replacement = {**old, "key": "teamtailor:repostfixture:81232",
                   "url": "https://repostfixture.teamtailor.com/jobs/81232-data-engineer", "raw": {"id": "81232"}}
    other = {**replacement, "key": "teamtailor:repostfixture:81233", "title": "Other",
             "url": "https://repostfixture.teamtailor.com/jobs/81233-other", "raw": {"id": "81233"}}
    run_id = enqueue_run(conn, "live")
    assert version_posting(conn, old, profile_data(conn), run_id)
    old_id = posting_id(old)
    record_presence(conn, board["id"], [old_id])
    leads = [{"url": posting["url"], "requisition": posting["raw"]["id"]}
             for posting in (other, replacement, old)]
    original = discovery_leads._record_result
    calls = 0

    def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("Interrupted")
        return original(*args, **kwargs)

    monkeypatch.setattr(discovery_leads, "BOARD_LEAD_BATCH_SIZE", 1)
    monkeypatch.setattr(discovery_leads, "_record_result", fail_second)
    with pytest.raises(RuntimeError, match="Interrupted"):
        discovery_leads._record_board_results(run_id, board, leads, [other, replacement], failure=None, ats_redirects={})
    assert conn.execute("SELECT on_board FROM job_sources WHERE source_id=%s AND job_id=%s",
                        (board["id"], old_id)).fetchone()["on_board"]


@pytest.mark.parametrize("previously_closed", [False, True])
def test_workday_triages_new_titles_before_detail_reads(search_stack, monkeypatch, conn, previously_closed):
    import json
    from types import SimpleNamespace

    from psycopg.types.json import Jsonb

    from rolewatch import collector, graph, jev, store

    board = store.add_source(conn, "Title Fixture", "workday",
                             "https://title.wd1.myworkdayjobs.com/wday/cxs/title/Careers/jobs")
    conn.execute("DELETE FROM sources WHERE id<>%s", (board["id"],))
    listing = {"Old_Compliance_JR1": "Compliance Lead", "New_Compliance_JR2": "Compliance Lead",
               "Engineer_JR3": "Staff AI Engineer", "Specialist_JR4": "Senior Specialist"}
    criteria = store.screening_profile(store.profile_data(conn))["criteria"]
    brief = {key: criteria[key] for key in ("titles", "skills", "avoid")}
    previous = {"context": digest([worker.SEARCH_MODEL, brief]), "titles": {"Compliance Lead": False}}
    conn.execute("UPDATE sources SET title_triage=%s WHERE id=%s", (Jsonb(previous), board["id"]))
    old = {**POSTING, "key": posting_key("workday", board["url"], "jr1"),
           "title": "Compliance Lead", "url": "https://title.wd1.myworkdayjobs.com/Careers/job/Old_Compliance_JR1"}
    prior = enqueue_run(conn, "live")
    version_posting(conn, old, store.profile_data(conn), prior)
    conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (prior,))
    record_presence(conn, board["id"], [posting_id(old)])
    record_status(conn, posting_id(old), "Submitted")
    if previously_closed:
        record_absences(conn, board["id"])
    detail_reads = []
    triage_calls = []

    def fetch(url, payload=None):
        if payload is not None:
            return {"total": len(listing), "jobPostings": [
                {"externalPath": f"/job/{path}", "title": title} for path, title in listing.items()
            ]}
        path = url.rsplit("/", 1)[-1]
        detail_reads.append(path)
        return {"jobPostingInfo": {"jobReqId": path.split("_")[-1], "title": listing[path],
                                   "canApply": True, "jobDescription": "Build systems."}}

    def triage(messages, **_config):
        titles = json.loads(messages[-1][1])["titles"]
        triage_calls.append(titles)
        excluded = [int(title_id) for title_id, title in titles.items() if title == "Compliance Lead"]
        return {"raw": SimpleNamespace(usage_metadata={"input_tokens": 37, "output_tokens": 5}),
                "parsed": {"excluded": excluded}}

    monkeypatch.setattr(workday, "fetch_json", fetch)
    monkeypatch.setattr(worker, "collect", collector.collect)
    monkeypatch.setattr(graph, "structured_model", lambda *_a, **_kw: SimpleNamespace(invoke=triage))
    monkeypatch.setenv("ROLEWATCH_JEV_SHADOW", "1")
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "fixture")
    monkeypatch.setattr(jev, "read_response", lambda *_: pytest.fail("Workday refresh called Jev"))
    runs = []
    for _ in range(2):
        runs.append(enqueue_run(conn, "live"))
        assert process_next(None)
    assert sorted(detail_reads) == sorted(["Old_Compliance_JR1", "Engineer_JR3", "Specialist_JR4"] * 2)
    client, _ = search_stack
    assert not client.get(f"/api/jobs/{posting_id(old)}").json()["posting_status"]
    assert triage_calls == [{"0": "Compliance Lead", "1": "Senior Specialist", "2": "Staff AI Engineer"}]
    payloads = [conn.execute("SELECT payload FROM run_steps WHERE run_id=%s", (run,)).fetchone()["payload"] for run in runs]
    assert payloads[0]["title_triage_usage"] == {
        "model_calls": 1, "input_tokens": 37, "output_tokens": 5, "failed_batches": 0,
    }
    assert payloads[0]["title_triage_sample"]["decisions"] == {
        "Compliance Lead": True, "Senior Specialist": False, "Staff AI Engineer": False,
    }
    assert "title_triage_sample" not in payloads[1]
    assert {row["title"] for row in conn.execute("SELECT title FROM jobs")} == set(listing.values())
    assert conn.execute("SELECT used FROM screening_usage").fetchone() == {"used": 1}


@pytest.mark.parametrize("quota", ["workspace", "shared", "shared-and-partial-read"])
def test_watched_board_triage_leaves_existing_openings_on_the_board(search_stack, monkeypatch, conn, quota):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from rolewatch import graph, paid_usage, store

    client, _ = search_stack
    board = store.add_source(conn, "Fixture", "ashby", "https://api.ashbyhq.com/posting-api/job-board/fixture")
    conn.execute("DELETE FROM sources WHERE id<>%s", (board["id"],))
    known = {**POSTING, "title": "Compliance Lead"}
    new = {**known, "key": known["key"] + "-new", "url": known["url"] + "-new", "title": "Tax Accountant"}
    prior = enqueue_run(conn, "live")
    version_posting(conn, known, store.profile_data(conn), prior)
    conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (prior,))
    record_presence(conn, board["id"], [posting_id(known)])
    postings = [known, new]
    monkeypatch.setattr(worker, "collect", lambda source: postings)
    reply = {"raw": SimpleNamespace(usage_metadata={}), "parsed": {"excluded": [0, 1]}}
    monkeypatch.setattr(graph, "structured_model", lambda *_a, **_kw: SimpleNamespace(invoke=lambda _, **_config: reply))
    def refresh():
        run = enqueue_run(conn, "live")
        assert process_next(None)
        return next(row for row in client.get("/api/runs").json() if row["id"] == str(run))

    with monkeypatch.context() as budget:
        if quota.startswith("shared"):
            budget.setattr(paid_usage, "reserve_call", Mock(side_effect=paid_usage.PaidUsageLimit(
                "Shared OpenAI allowance used", date(2026, 1, 1), reason="shared_openai")))
        else:
            budget.setattr(screening_runs, "DAILY_SCREENING_CALLS", 1)
            screening_runs.reserve_screening_call()
        if quota == "shared-and-partial-read":
            from rolewatch.collector import PartialBoardRead
            budget.setattr(worker, "collect", Mock(side_effect=PartialBoardRead(postings, TimeoutError())))
        capped = refresh()
    assert capped["phase"] == "partial" and capped["seen"] == len(postings)
    expected = {"shared_openai" if quota.startswith("shared") else "account_screening"}
    if quota == "shared-and-partial-read":
        expected.add("temporarily_unavailable")
    assert {failure["category"] for failure in capped["source_failures"]} == expected
    assert conn.execute("SELECT id FROM jobs").fetchall() == [{"id": posting_id(known)}]

    conn.execute("UPDATE screening_usage SET day=day-1")
    assert refresh()["phase"] == "ready"
    assert conn.execute("SELECT title_triage->'titles' AS titles FROM sources").fetchone()["titles"] == {
        "Compliance Lead": True, "Tax Accountant": True,
    }
    postings.remove(new)
    refresh()
    assert conn.execute("SELECT title_triage->'titles' AS titles FROM sources").fetchone()["titles"] == {"Compliance Lead": True}

    assert conn.execute("SELECT job_id,on_board FROM job_sources").fetchall() == [
        {"job_id": posting_id(known), "on_board": True},
    ]
    assert conn.execute("SELECT id FROM jobs").fetchall() == [{"id": posting_id(known)}]


def test_jev_full_replay_uses_saved_settings_and_grounded_posting_evidence(monkeypatch, conn, capsys):
    import json
    import sys

    from psycopg.types.json import Jsonb
    from rolewatch import graph, jev

    run_id = enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (run_id,))
    duty = "Build production data pipelines."
    remote = "Remote hiring is limited to the United States."
    hybrid = "Hybrid work is available in São Paulo, Brazil."
    hybrid_canada = "Hybrid work is limited to Canada."
    onsite_unavailable = "This opening does not offer on-site work."
    travel = "Attend quarterly team weeks in the United States."
    on_call = "Participate in the on-call rotation."
    azure = "Proficiency in using Azure Synapse Analytics is required."
    pay = "Analytics Engineer Level 2: USD 7,500 to USD 8,500 per month. Equity is available."
    mixed_pay = "Analytics Engineer Level 3: USD 8,000 to 9,000 GBP per month."
    reversed_pay = "Analytics Engineer Level 1: USD 8,000 to 7,000 per month."
    unclear_hq = "We support customers based in the United States."
    profile = {"facts": ["private candidate evidence"], "languages": [],
               "missing_skills": ["Azure"],
               "criteria": {"residence": "BR", "authorized": ["CA"], "work_arrangements": ["remote"],
                            "employment_types": ["contract"], "excluded_posting_languages": ["es"],
                            "employer_locations": ["BR"], "salary_minimum": 108000, "pay_currency": "USD",
                            "avoid": ["Platform operations"], "avoid_required_duties": ["on-call"]}}
    for name, evidence in {"remote-scope": f"{remote} {hybrid}", "mandatory-duty": on_call,
                           "all-arrangements": f"{remote}\n{hybrid_canada}\n{onsite_unavailable}",
                           "missing-skill": azure, "below-pay": f"{pay}\n{mixed_pay}\n{reversed_pay}",
                           "travel": travel, "unclear-hq": unclear_hq}.items():
        posting = {**POSTING, "key": f"fixture:jev:{name}", "url": f"https://jobs.example.com/{name}",
                   "company": name, "description": f"{duty}\n{evidence}"}
        assert version_posting(conn, posting, profile, run_id)
        conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s",
                     (Jsonb({"outcome": "plausible", "location_scope": "unknown",
                             "reason": "private candidate evidence",
                             "profile_facts": [{"id": "private", "text": "private candidate evidence"}],
                             "evidence": [{"quote": duty, "fact_ids": ["private"]}]}), posting_id(posting)))
    # Older assessments can predate the arrangement setting.
    conn.execute("""UPDATE assessments SET input=input #- '{profile,criteria,work_arrangements}'
                    WHERE input#>>'{posting,company}' IN ('mandatory-duty', 'all-arrangements')""")
    conn.execute("INSERT INTO employer_exclusions(name) VALUES ('unclear-hq')")

    def respond(request, _timeout):
        payload = json.loads(request.data)
        state = json.loads(payload["state"])
        if "restrictions" in state:
            assert state["residence_country"] == "Brazil"
            return json.dumps({"answers": {key: {"probability": int(restriction["quote"] == travel)}
                                           for key, restriction in state["restrictions"].items()},
                               "usage": {"inputTokens": 100}})
        saved = state["search_criteria"]
        assert {k: saved[k] for k in ("authorized", "employment_types", "avoid_required_duties")} == {
            "authorized": ["CA"], "employment_types": ["contract"], "avoid_required_duties": ["on-call"],
        }
        assert state["candidate_missing_skills"] == ["Azure"]
        assert "private candidate evidence" not in payload["state"]
        name = state["sources"][0]["url"].rsplit("/", 1)[1]
        assert saved["work_arrangements"] == ([] if name in ("mandatory-duty", "all-arrangements") else ["remote"])
        questions = payload["questions"]
        assert {"employment_type", "work_authorization"} <= questions.keys()
        passages = {text: key for key, text in state["passages"].items()}
        choices = {"work": "target_work", "work_quote": passages[duty]}
        if name == "remote-scope":
            choices.update(option_remote="excluded", option_remote_quote=passages[remote])
        elif name == "travel":
            choices.update(option_remote="excluded", option_remote_quote=passages[travel])
        elif name == "all-arrangements":
            assert {"option_remote", "option_hybrid", "option_onsite"} <= questions.keys()
            choices.update(option_remote="excluded", option_remote_quote=passages[remote],
                           option_hybrid="excluded", option_hybrid_quote=passages[hybrid_canada],
                           option_onsite="unavailable", option_onsite_quote=passages[onsite_unavailable])
        elif name == "mandatory-duty":
            choices.update(work="ambiguous", required_duty="0", required_duty_quote=passages[on_call])
        elif name == "missing-skill":
            assert set(questions["missing_skill_0_quote"]["criteria"]) == {passages[azure], "no_evidence"}
            choices.update(missing_skill_0_quote=passages[azure])
        elif name == "below-pay":
            assert set(questions["applicable_pay"]["criteria"]) == {passages[pay], "no_evidence"}
            choices.update(applicable_pay=passages[pay])
        else:
            choices.update(employer="US", employer_quote=passages[unclear_hq])
        answers = {}
        for key, question in questions.items():
            if question["type"] == "boolean":
                answers[key] = {"probability": int((key, name) in {
                        ("missing_skill_0", "missing-skill"),
                })}
            else:
                selected = choices.get(key, "no_evidence")
                scores = {option: int(option == selected) for option in question["criteria"]}
                if name == "unclear-hq" and key == "employer":
                    scores.update(US=0.51, no_evidence=0.49)
                answers[key] = {"choice": selected, "probabilities": scores}
        return json.dumps({"answers": answers, "usage": {"inputTokens": 100}})

    monkeypatch.setenv("AI_GATEWAY_API_KEY", "fixture")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(jev, "db", lambda: nullcontext(conn))
    monkeypatch.setattr(jev, "read_response", respond)
    def verify(_schema, _prompt, evidence, *, step):
        assert step in ("preference_confirmation", "pay_confirmation")
        assert evidence["quote"] in (on_call, azure, pay)
        return {"parsed": {"confirmed": step == "preference_confirmation"}}, {}

    monkeypatch.setattr(graph, "invoke_screening", verify)
    monkeypatch.setattr(sys, "argv", ["jev", str(run_id), "--postings"])
    jev.main()

    output = capsys.readouterr().out
    assert "private candidate evidence" not in output
    report = json.loads(output)["postings"]
    assert (report["sampled"], report["scored"], report["failures"]) == (7, 7, [])
    assert report["disagreements"]["screened_out"] == 4
    below_pay, = [row["jev"] for row in report["decisions"]
                  if row["job_id"] == posting_id({"key": "fixture:jev:below-pay"})]
    assert below_pay["outcome"] == "needs_review"
    assert {item["quote"] for row in report["decisions"] for item in row["jev"]["evidence"]} == {
        remote, hybrid_canada, onsite_unavailable, on_call, azure,
    }
    assert all([evidence["quote"] for evidence in row["current"]["evidence"]] == [duty] for row in report["decisions"])
    usage = conn.execute("SELECT calls,input_tokens FROM rolewatch_control.provider_usage WHERE provider='jev'").fetchone()
    assert usage == {"calls": 10, "input_tokens": 1000}


def test_separate_listed_reposts_stay_separate_across_board_batches(search_stack, monkeypatch, conn):
    from rolewatch.collector import _normalize
    from rolewatch.store import add_source

    board = add_source(conn, "Batch repost fixture", "greenhouse",
                       "https://boards-api.greenhouse.io/v1/boards/batch-reposts/jobs")
    postings = [
        _normalize(board, {"id": req, "title": "Data Engineer", "content": repost_fixture()["description"],
                           "absolute_url": f"https://job-boards.greenhouse.io/batch-reposts/jobs/{req}",
                           "location": {"name": "Remote Brazil"}})
        for req in (82411, 82412)
    ]
    monkeypatch.setattr(worker, "BOARD_WRITE_BATCH_SIZE", 1)
    monkeypatch.setattr(worker, "collect", lambda source: postings if source["id"] == board["id"] else [])
    monkeypatch.setattr(worker, "board_title_filter", lambda *_: lambda *_args, **_kwargs: set())
    monkeypatch.setattr(worker, "enrich_board_pay", lambda _run, _board, values, _skipped: values)
    run = enqueue_run(conn, "live")
    worker.source_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run,)).fetchone())
    listed = conn.execute("""SELECT j.id,j.url FROM jobs j JOIN job_sources s ON s.job_id=j.id
                             WHERE s.source_id=%s AND s.on_board ORDER BY j.url""", (board["id"],)).fetchall()
    assert [row["url"] for row in listed] == [posting["url"] for posting in postings]
    assert len({row["id"] for row in listed}) == 2


def test_oversized_posting_description_is_truncated_before_screening(conn, profile):
    run_id = enqueue_run(conn, "live")
    posting = {**POSTING, "description": "Own production agent workflows. " + "x" * 200_000}
    assert version_posting(conn, posting, profile, run_id)
    stored = conn.execute("SELECT current_version, posting->>'description' AS description FROM jobs WHERE id=%s",
                          (posting_id(posting),)).fetchone()
    assert len(stored["description"]) == MAX_POSTING_DESCRIPTION_CHARS
    envelope = conn.execute("SELECT input FROM assessments WHERE version=%s",
                            (stored["current_version"],)).fetchone()["input"]
    assert len(envelope["posting"]["description"]) == MAX_POSTING_DESCRIPTION_CHARS
