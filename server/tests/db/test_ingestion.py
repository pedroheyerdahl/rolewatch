from contextlib import nullcontext

import httpx
import pytest
from openai import RateLimitError

from rolewatch import exa, worker
from rolewatch.store import digest, enqueue_run, posting_id, record_presence, record_status, settle_run, version_posting
from rolewatch.worker import claim

from tests.search_fixtures import POSTING, run_exact_links


@pytest.mark.parametrize(("headers", "delay"), [
    ({"Retry-After": "120"}, 120),
    ({"Retry-After": "120", "Retry-After-Ms": "30000"}, 30),
    ({"Retry-After": "120", "Retry-After-Ms": "NaN"}, 120),
    ({}, 15),
])
def test_rate_limited_assessment_allows_other_work_until_retry_is_due(monkeypatch, conn, profile, headers, delay):
    run_id = enqueue_run(conn, "live")
    assert version_posting(conn, POSTING, profile, "manual", run_id)
    record_presence(conn, "retry-test", [posting_id(POSTING)])
    first = claim(conn, "assessments")
    assert first["actionable"]
    response = httpx.Response(429, headers=headers, request=httpx.Request("POST", "https://model.example"))

    def rate_limited(*_):
        raise RateLimitError("Provider rate limit", response=response, body=None)

    monkeypatch.setattr(worker, "process_assessment", rate_limited)
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    worker.assess(first, None)

    other = {**POSTING, "key": "fixture:unrelated", "title": "Data Engineer", "url": "https://example.test/another-posting"}
    assert version_posting(conn, other, profile, "manual", run_id)
    assert claim(conn, "assessments")["job_id"] == posting_id(other)
    assert claim(conn, "assessments") is None
    saved = conn.execute("SELECT extract(epoch FROM retry_at-now()) AS delay FROM assessments WHERE version=%s",
                         (first["version"],)).fetchone()
    assert saved["delay"] == delay
    conn.execute("UPDATE assessments SET retry_at=now() WHERE version=%s", (first["version"],))
    retried = claim(conn, "assessments")
    assert retried["version"] == first["version"]
    assert retried["attempts"] == 2
    assert retried["retry_at"] is None

def test_cross_source_opening_preserves_existing_application(conn, api_client, profile):
    from rolewatch.collector import _normalize
    from rolewatch.store import backfill_job_identities, ingest_posting, posting_id, record_status

    direct = {"key": "tracker:turing-application-fixture", "company": "Turing", "title": "Data Engineer",
              "url": "https://careers.turing.com/job/apply/6123400004"}
    board = {"id": "turing-fixture", "kind": "greenhouse", "name": "Turing",
             "url": "https://boards-api.greenhouse.io/v1/boards/turing/jobs"}
    ats = _normalize(board, {"id": 6123400004, "title": "Data Engineer",
                             "absolute_url": "https://job-boards.greenhouse.io/turing/jobs/6123400004"})
    distinct = _normalize(board, {"id": 6123401004, "title": "Data Engineer",
                                  "absolute_url": "https://job-boards.greenhouse.io/turing/jobs/6123401004"})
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
    jobs = api_client.get("/api/jobs/browse?title=Data+Engineer").json()["jobs"]
    turing = [job for job in jobs if job["company"] == "Turing"]
    assert [(job["id"], job["status"], job["next_action"]) for job in turing] == [
        (posting_id(direct), "Submitted", "Await reply"),
    ]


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
    canonical, queued, _ = ingest_posting(conn, first, profile, "manual", run)
    assert queued and canonical == posting_id(first)
    job_id, requeued, disposition = ingest_posting(conn, second, profile, "manual", run)
    # Same record, but the changed content from the surviving source re-screens it.
    assert (job_id, requeued, disposition) == (canonical, True, "verified")
    stored = conn.execute("SELECT url,posting->>'description' AS description FROM jobs WHERE id=%s",
                          (canonical,)).fetchone()
    assert stored["url"] == second["url"] and stored["description"] == second["description"]


def test_rescreen_preserves_mixed_workday_locations_for_the_assessment(conn):
    from rolewatch.graph import facts_gate

    labels = ["Hybrid, United States", "Remote, Brazil"]
    posting = {**POSTING, "key": "workday:fixture:mixed", "location": " | ".join(labels),
               "location_evidence": " | ".join(labels), "location_scope": "excluded",
               "raw": {"place_labels": labels, "screening_locations": [labels[1]]}}
    profile = {"criteria": {"residence": "US"}, "languages": [], "facts": []}
    run = enqueue_run(conn, "live")
    assert version_posting(conn, posting, profile, "manual", run)
    saved = conn.execute("SELECT input->'posting' AS posting FROM assessments WHERE run_id=%s", (run,)).fetchone()["posting"]
    assert saved["location"] == posting["location"]
    assert saved["location_evidence"] == "Remote, Brazil"
    assert saved["location_scope"] == "unknown"
    assert facts_gate(saved, profile) is None


def test_location_formatting_reuses_the_assessment_but_eligibility_changes_reopen_it(conn):
    posting = {"key": "fixture:version", "company": "Fixture", "title": "AI Engineer",
               "url": "https://example.test/job", "location": "Brazil | Remote",
               "countries": ["BR"], "location_scope": "brazil"}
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


@pytest.mark.parametrize("old_workplace_gate", [False, True])
def test_screening_upgrade_revisits_old_workplace_gate_without_reprocessing_other_archives(monkeypatch, old_workplace_gate, conn):
    from psycopg.types.json import Jsonb
    from rolewatch import store

    posting = {"key": "fixture:archived-geography-policy", "title": "Data Engineer", "company": "Example",
               "url": "https://example.test/archived-geography-policy", "location": "India - Bengaluru"}
    result = {"outcome": "excluded"}
    if old_workplace_gate:
        posting["raw"] = {"workplaceType": "Hybrid"}
        result.update(location_scope="excluded", screening_stage="eligibility", remote_evidence={"quote": "hybrid"})
    profile = {"criteria": {"residence": "BR"}, "facts": [], "languages": []}
    run_id = enqueue_run(conn, "live")
    with monkeypatch.context() as old_policy:
        old_policy.setattr(store, "POLICY", "older-deployed-policy")
        assert version_posting(conn, posting, profile, "manual", run_id)
    conn.execute("UPDATE assessments SET state='complete',result=%s WHERE run_id=%s",
                 (Jsonb(result), run_id))
    refresh = enqueue_run(conn, "live")
    assert version_posting(conn, posting, profile, "manual", refresh) is old_workplace_gate
    assert version_posting(conn, {**posting, "location": "Remote, Brazil"}, profile, "manual", refresh)


@pytest.mark.parametrize(("salary", "quote", "reuse"), [
    ("USD 80,000 per year", "USD 80,000 per year", True),
    ("Not disclosed", "Not disclosed", False),
    ("USD 80,000 per year", "USD 75,000 per year", False),
])
def test_retired_embedding_field_does_not_invalidate_a_grounded_structured_pay_exclusion(
        conn, monkeypatch, salary, quote, reuse):
    from psycopg.types.json import Jsonb
    from rolewatch import store

    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    profile = {"facts": [], "languages": [], "criteria": {"residence": "US", "salary_minimum": 100000}}
    posting = {"key": "fixture:legacy-pay", "title": "Engineer", "company": "Example",
               "url": "https://example.test/engineer", "location": "Remote",
               "description": "Build production systems.", "salary": salary, "salary_usd_max": 80000}
    run = enqueue_run(conn, "live")
    assert version_posting(conn, posting, profile, "model", run)
    original = conn.execute("SELECT version,input FROM assessments WHERE run_id=%s", (run,)).fetchone()
    saved = original["input"]
    legacy_policy = "2026-12-grounded-workplace-and-pay"
    legacy_version = store.digest([saved["posting"], saved["profile"], legacy_policy, "model", "fixture", ""])
    result = {"outcome": "excluded", "reason": "The published comparable annual maximum is below your minimum.",
              "evidence": [{"quote": quote, "fact_ids": [], "source_url": posting["url"]}]}
    conn.execute("UPDATE jobs SET current_version=%s WHERE current_version=%s", (legacy_version, original["version"]))
    conn.execute("UPDATE assessments SET version=%s,state='complete',input=%s,result=%s WHERE version=%s",
                 (legacy_version, Jsonb({**saved, "policy": legacy_policy}), Jsonb(result), original["version"]))

    refresh = enqueue_run(conn, "live")
    assert version_posting(conn, posting, profile, "model", refresh) is not reuse
    current = conn.execute("SELECT current_version FROM jobs WHERE id=%s",
                           (store.posting_id(posting),)).fetchone()["current_version"]
    assert (current == legacy_version) is reuse


def test_new_jobs_are_claimed_before_updates_and_run_counts_deduplicate(conn):
    old = {"key": "fixture:incremental-existing", "company": "Fixture", "title": "AI Engineer",
           "url": "https://example.test/work", "description": "Build agent runtimes.",
           "location": "Brazil remote", "location_scope": "brazil"}
    new = {**old, "key": "fixture:incremental-new", "url": "https://example.test/new"}
    old_id, new_id = (digest(p["key"])[:24] for p in (old, new))
    profile = {"facts": [], "languages": [], "criteria": {"skills": ["RAG", "Evaluation"]}}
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


def test_worker_passes_saved_residence_and_pay_to_the_model(disposable_database, monkeypatch):
    import json
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from rolewatch import api, graph, store

    monkeypatch.setenv("ROLEWATCH_MODEL", "worker-test")
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    store.initialize()
    client = TestClient(api.app)
    assert client.put("/api/criteria", json={
        "residence": "BR", "salary_minimum": 110_000, "skills": ["Build production agent systems"],
    }).status_code == 200
    assert client.put("/api/profile", json={
        "facts": [{"id": "agents", "text": "Built production agent systems."}], "languages": [],
    }).status_code == 200
    with store.db() as conn:
        store.add_source(conn, "Fixture", "ashby", "https://api.ashbyhq.com/posting-api/job-board/fixture")
        enqueue_run(conn, "live")

    duty = POSTING["description"]
    salary = "Base salary is up to USD 100,000 per year."
    monkeypatch.setattr(worker, "collect", lambda _board: [{**POSTING, "description": f"{duty}\n{salary}"}])
    sent = {}

    def structured_output(schema, *, include_raw):
        assert include_raw

        def invoke(messages):
            sent[schema] = json.loads(messages[-1][1])
            if schema is graph.PayConfirmation:
                parsed = {"maximum": "100,000", "period": "year"}
            else:
                parsed = {
                    "outcome": "strong", "reason": "The work matches.", "uncertainties": [],
                    "evidence": [{"quote": duty, "fact_ids": ["agents"]}], "central_duty": duty,
                    "primary_work": "target", "requirements_fit": "met", "review_question": None,
                    "eligibility": {"remote": {"status": "unknown", "quote": None, "source": None},
                                    "employer": {"country": None, "quote": None, "source": None}},
                    "pay": {"quote": salary, "maximum": "100,000", "period": "year", "period_quote": "per year"},
                }
            return {"raw": SimpleNamespace(usage_metadata={}), "parsed": parsed}

        return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(graph, "init_chat_model", lambda *_args, **_kwargs:
                        SimpleNamespace(with_structured_output=structured_output))
    with worker.PostgresSaver.from_conn_string(store.database_url()) as saver:
        saver.setup()
    try:
        with ThreadPoolExecutor() as pool:
            assert worker.work_once(pool)
            assert worker.work_once(pool)
    finally:
        graph.reviewer.cache_clear()

    assessment = sent[graph.ModelAssessment]
    assert assessment["residence_country"] == "Brazil"
    assert assessment["search_criteria"]["salary_minimum"] == 110_000
    assert sent[graph.PayConfirmation] == {"quote": salary, "residence_country": "Brazil"}
    response = client.get(f"/api/jobs/{store.posting_id(POSTING)}")
    assert response.status_code == 200
    opening = response.json()
    assert opening["outcome"] == "excluded"
    assert opening["fit"]["pay"] == "below_minimum"
    assert opening["screening_stage"] == "assessment"


def test_worker_collects_between_batches_and_skips_obsolete_versions(monkeypatch, conn, profile):
    old = {**POSTING, "key": "fixture:overlap"}
    changed = {**old, "description": "Updated agent runtime work."}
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


def test_exact_reposts_share_the_existing_history_and_distinct_hiring_areas_do_not(search_stack, conn):
    from rolewatch.store import ingest_posting, profile_data

    posting = repost_fixture()
    main = {**posting, "key": "repost-first", "url": "https://job-boards.greenhouse.io/repostfixture/jobs/81231"}
    duplicate = {**posting, "key": "repost-copy", "url": "https://job-boards.greenhouse.io/repostfixture/jobs/81232"}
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


def test_reposted_skipped_opening_keeps_its_decision(search_stack, conn):
    from rolewatch.store import ingest_posting, profile_data

    client, _ = search_stack
    posting = repost_fixture()
    first = {**posting, "key": "repost-skip-first", "url": "https://job-boards.greenhouse.io/repostfixture/jobs/81241"}
    repost = {**posting, "key": "repost-skip-second", "url": "https://job-boards.greenhouse.io/repostfixture/jobs/81242"}
    profile = profile_data(conn)
    job_id, queued, _ = ingest_posting(conn, first, profile, "manual", enqueue_run(conn, "live"))
    assert queued
    version = conn.execute("SELECT current_version FROM jobs WHERE id=%s", (job_id,)).fetchone()["current_version"]
    assert client.post(f"/api/jobs/{job_id}/skip", json={"version": version, "reason": "work-mismatch"}).status_code == 200

    assert ingest_posting(conn, repost, profile, "manual", enqueue_run(conn, "live")) == (job_id, False, "tracked")
    assert conn.execute("SELECT status,current_version FROM jobs WHERE id=%s", (job_id,)).fetchone() == {
        "status": "Decided not to apply", "current_version": version,
    }
    assert conn.execute("SELECT count(*) AS count FROM jobs WHERE company=%s", (posting["company"],)).fetchone()["count"] == 1


def test_teamtailor_reposts_with_different_locations_stay_separate(search_stack, conn):
    from rolewatch.store import ingest_posting, profile_data

    run = enqueue_run(conn, "live")
    jobs = []
    for req, location in [(81231, "New York, United States"), (81232, "São Paulo, Brazil")]:
        posting = {**repost_fixture(), "key": f"teamtailor:regionalfixture:{req}", "location": location,
                   "url": f"https://regionalfixture.teamtailor.com/jobs/{req}-data-engineer",
                   "raw": {"screening_locations": [], "place_labels": [location], "workplaceType": "Remote"}}
        jobs.append(ingest_posting(conn, posting, profile_data(conn), "manual", run)[0])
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
    monkeypatch.setattr(exa, "collect", lambda _board, **_kwargs: [original])
    first_run = run_exact_links(conn, original["url"])
    job_id = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s", (first_run,)).fetchone()["job_id"]
    monkeypatch.setattr(exa, "collect", lambda _board, **kwargs: [replacement] if
                        not kwargs.get("exact_urls") or replacement["url"] in kwargs["exact_urls"] else [])
    if refresh_path == "verify":
        run_exact_links(conn, replacement["url"])
    else:
        refresh = enqueue_run(conn, "live")
        run = conn.execute("SELECT * FROM runs WHERE id=%s", (refresh,)).fetchone()
        monkeypatch.setattr(worker, "collect", lambda source: [replacement] if source["id"] == board["id"] else [])
        worker.process_run(run)

    run_exact_links(conn, original["url"])
    assert conn.execute("""SELECT j.url,j.posting->>'application_url' AS apply_url,s.on_board
                           FROM jobs j JOIN job_sources s ON s.job_id=j.id
                           WHERE j.id=%s AND s.source_id=%s""", (job_id, board["id"])).fetchone() == {
        "url": replacement["url"], "apply_url": replacement["application_url"], "on_board": True,
    }
    monkeypatch.setattr(exa, "collect", lambda _board, **_kwargs: [])
    run_exact_links(conn, replacement["url"])
    assert not conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s AND source_id=%s",
                            (job_id, board["id"])).fetchone()["on_board"]


def test_upgrade_reuses_archived_negatives_until_the_posting_changes(search_stack, conn):
    from rolewatch.store import profile_data

    posting = {**POSTING, "key": "upgrade-negative", "url": "https://example.test/upgrade"}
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


def test_refresh_reassesses_an_exclusion_based_on_a_retired_employment_label(conn):
    from rolewatch.graph import facts_gate

    posting = {**POSTING, "key": "fixture:old-employment-gate",
               "description": "Employment type: Full-time. Engaged as an independent contractor."}
    profile = {"facts": [], "languages": [], "criteria": {"employment_types": ["contract"]}}
    run = enqueue_run(conn, "search")
    assert version_posting(conn, posting, profile, "manual", run)
    job_id = digest(posting["key"])[:24]
    conn.execute("""UPDATE jobs SET current_version='legacy-employment' WHERE id=%s""", (job_id,))
    conn.execute("""UPDATE assessments SET version='legacy-employment', state='complete',
                 result='{"outcome":"excluded","reason":"The advertised employment type is outside your preferences."}',
                 input=jsonb_set(input, '{posting}', ((input->'posting') - 'workplace') ||
                     '{"employment":{"types":["full-time"],"quote":"Full-time"}}') WHERE job_id=%s""", (job_id,))

    assert version_posting(conn, posting, profile, "manual", run)
    current = conn.execute("""SELECT a.input FROM jobs j JOIN assessments a ON j.current_version=a.version
                              WHERE j.id=%s""", (job_id,)).fetchone()["input"]
    assert facts_gate(current["posting"], current["profile"]) is None


def test_web_duplicate_keeps_active_native_and_tracked_status(conn):
    from rolewatch.store import enqueue_run, ingest_posting, posting_id, record_presence, version_posting
    uid = '990a102e-3596-49ac-b527-9addc25771c4'
    ats = {'company': 'TRM Labs', 'title': 'Data Engineer', 'key': 'ashby:test:' + uid,
           'url': 'https://jobs.ashbyhq.com/trm-labs/' + uid, 'description': 'Native content'}
    web = {**ats, 'key': 'web:example', 'url': 'https://trmlabs.com/careers/' + uid, 'description': 'Web content'}
    run = enqueue_run(conn, 'live')
    version_posting(conn, ats, {'facts': [], 'languages': []}, 'manual', run)
    # Simulate the preexisting index, without the new UUID key.
    conn.execute('UPDATE jobs SET identity_keys=%s WHERE id=%s', (['old'], posting_id(ats)))
    record_presence(conn, 'native-board', [posting_id(ats)])
    resolved, queued, _ = ingest_posting(conn, web, {'facts': [], 'languages': []}, 'manual', run)
    assert resolved == posting_id(ats) and not queued
    assert conn.execute('SELECT posting FROM jobs WHERE id=%s', (resolved,)).fetchone()['posting']['description'] == 'Native content'
    conn.execute("UPDATE jobs SET status='Submitted' WHERE id=%s", (resolved,))
    assert ingest_posting(conn, web, {'facts': [], 'languages': []}, 'manual', run) == (resolved, False, 'tracked')


def test_web_first_then_active_board_does_not_thrash(conn, profile):
    from rolewatch.store import enqueue_run, ingest_posting, record_presence
    uid = '4ab47068-65ee-4f77-bf67-e930f9e29498'
    web = {'company': 'Example', 'title': 'Engineer', 'key': 'web:example-2',
           'url': 'https://example.com/careers/' + uid, 'description': 'Web content'}
    ats = {**web, 'key': 'ashby:test:' + uid, 'url': 'https://jobs.ashbyhq.com/example/' + uid,
           'description': 'Native content'}
    run = enqueue_run(conn, 'live')
    canonical, _, _ = ingest_posting(conn, web, profile, 'manual', run)
    assert ingest_posting(conn, ats, profile, 'manual', run)[0] == canonical
    record_presence(conn, 'native-board', [canonical])
    assert ingest_posting(conn, web, profile, 'manual', run)[:2] == (canonical, False)
    assert conn.execute('SELECT posting FROM jobs WHERE id=%s', (canonical,)).fetchone()['posting']['description'] == 'Native content'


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
    from psycopg.types.json import Jsonb

    run_id = enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET state=%s,sources=%s WHERE id=%s",
                 (state, Jsonb([{"state": state} for state in source_states]), run_id))
    if pending:
        assert version_posting(conn, POSTING, profile, "manual", run_id)
    settle_run(conn, run_id)
    row = conn.execute("SELECT state,finished_at FROM runs WHERE id=%s", (run_id,)).fetchone()
    assert row["state"] == expected
    assert (row["finished_at"] is not None) == (expected in ("complete", "partial"))


def test_known_jobs_and_exact_employer_or_domain_exclusions_suppress_without_blocking_tracked_refresh(conn):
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
    conn.execute("INSERT INTO known_jobs(id) VALUES (%s)", (job_id,))
    assert employer_suppression(conn, posting) == "known"
    conn.execute("DELETE FROM jobs WHERE id=%s", (job_id,))
    assert employer_suppression(conn, posting) == "known"


def test_location_backfill_preserves_the_saved_screening(monkeypatch, conn, api_client, profile):
    from psycopg.types.json import Jsonb
    from rolewatch import graph

    monkeypatch.setenv("ROLEWATCH_MODEL", "stub")
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    posting = {**POSTING, "key": "fixture:location-backfill", "url": "https://example.test/location-backfill",
               "location": "Mexico", "workplace": "remote", "description": "We hire remotely across Latin America."}
    job_id = digest(posting["key"])[:24]
    run_id = enqueue_run(conn, "live")
    assert version_posting(conn, posting, profile, "manual", run_id)
    record_presence(conn, "location-backfill-fixture", [job_id])
    original = {"outcome": "strong", "reason": "Saved recommendation", "location_scope": "brazil"}
    conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s", (Jsonb(original), job_id))
    location = {"arrangement": "remote", "places": ["Latin America"],
                "evidence": {"quote": posting["description"], "source_url": posting["url"], "fact_ids": []}}
    monkeypatch.setattr(graph, "reviewer", lambda *_: object())
    monkeypatch.setattr(graph, "invoke", lambda _model, _prompt, payload: ({"work_location": {
        "arrangement": "remote", "places": ["Latin America"], "quote": posting["description"], "source": 0,
    } if payload["sources"][0]["url"] == posting["url"] else None}, {}))
    assert api_client.get(f"/api/jobs/{job_id}").json()["location"] == "Remote · Location unclear"
    assert worker.backfill_work_locations() == 1
    assert worker.backfill_work_locations() == 0
    saved = conn.execute("SELECT state,result FROM assessments WHERE job_id=%s", (job_id,)).fetchone()
    assert saved == {"state": "complete", "result": {**original, "work_location": location}}
    detail = api_client.get(f"/api/jobs/{job_id}").json()
    assert (detail["location"], detail["location_source"]) == ("Remote · Latin America", posting["url"])


def test_worker_recovery_requeues_interrupted_work_only(monkeypatch, conn):
    from psycopg.types.json import Jsonb
    from rolewatch.store import posting_id

    monkeypatch.setenv("ROLEWATCH_MODEL", "stub")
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

    worker.recover_work(conn)

    assert conn.execute("SELECT current_version FROM jobs WHERE id=%s", (job_id,)).fetchone() == {
        "current_version": "saved-result",
    }
    assert conn.execute("SELECT version,state FROM assessments WHERE job_id=%s ORDER BY version",
                        (job_id,)).fetchall() == [
        {"version": "interrupted", "state": "queued"},
        {"version": "saved-result", "state": "complete"},
    ]


def test_partial_board_read_ingests_successes_and_preserves_unseen_presence(search_stack, monkeypatch, conn):
    from rolewatch import collector
    from rolewatch.store import add_source, profile_data

    board = add_source(conn, "Partial Fixture", "workday",
                       "https://partial.wd1.myworkdayjobs.com/wday/cxs/partial/Careers/jobs")
    old_url = "https://partial.wd1.myworkdayjobs.com/Careers/job/Engineer_JR2"
    old = {**POSTING, "key": "workday:partial:jr2", "url": old_url}
    prior = enqueue_run(conn, "live")
    assert version_posting(conn, old, profile_data(conn), "manual", prior)
    old_id = digest(old["key"])[:24]
    record_presence(conn, board["id"], [old_id])
    conn.execute("DELETE FROM sources WHERE id<>%s", (board["id"],))

    def fetch(url, payload=None):
        if payload is not None:
            return {"total": 2, "jobPostings": [{"externalPath": "/job/Engineer_JR1"},
                                                {"externalPath": "/job/Engineer_JR2"}]}
        if url.endswith("JR2"):
            raise TimeoutError("posting timed out")
        return {"jobPostingInfo": {"jobReqId": "JR1", "title": "Engineer", "canApply": True,
                                   "jobDescription": "Build systems."}}

    monkeypatch.setattr(collector, "_fetch_json", fetch)
    monkeypatch.setattr(worker, "collect", collector.collect)
    run_id = enqueue_run(conn, "live")
    worker.process_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
    run = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()
    assert run["seen"] == 1
    assert run["sources"][0]["state"] == "partial"
    assert "TimeoutError" in run["sources"][0]["error"]
    assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s AND source_id=%s",
                        (old_id, board["id"])).fetchone()["on_board"]
    assert conn.execute("SELECT 1 FROM jobs WHERE url=%s",
                        ("https://partial.wd1.myworkdayjobs.com/Careers/job/Engineer_JR1",)).fetchone()
    conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s", (run_id,))
    settle_run(conn, run_id)
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (run_id,)).fetchone()["state"] == "partial"
    result = next(row for row in search_stack[0].get("/api/runs").json() if row["id"] == str(run_id))
    assert [failure["category"] for failure in result["source_failures"]] == ["temporarily_unavailable"]


def test_failed_watched_board_read_preserves_posting_presence(search_stack, monkeypatch, conn):
    from rolewatch.store import add_source, profile_data

    board = add_source(conn, "Failure Fixture", "greenhouse", "https://boards-api.greenhouse.io/v1/boards/failure/jobs")
    prior = enqueue_run(conn, "live")
    assert version_posting(conn, POSTING, profile_data(conn), "manual", prior)
    job_id = digest(POSTING["key"])[:24]
    record_presence(conn, board["id"], [job_id])
    conn.execute("DELETE FROM sources WHERE id<>%s", (board["id"],))

    def fail(_source):
        raise TimeoutError("board timed out")

    monkeypatch.setattr(worker, "collect", fail)
    run_id = enqueue_run(conn, "live")
    worker.process_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
    assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s AND source_id=%s",
                        (job_id, board["id"])).fetchone()["on_board"]
    run = conn.execute("SELECT sources FROM runs WHERE id=%s", (run_id,)).fetchone()
    assert run["sources"][0]["state"] == "error"


def test_partial_board_does_not_replace_an_unseen_matching_posting(search_stack, monkeypatch, conn):
    from rolewatch.collector import PartialBoardRead
    from rolewatch.store import add_source, profile_data

    board = add_source(conn, "Repostfixture", "teamtailor", "https://repostfixture.teamtailor.com/jobs")
    old = {**repost_fixture(), "key": "teamtailor:repostfixture:81231",
           "url": "https://repostfixture.teamtailor.com/jobs/81231-data-engineer"}
    replacement = {**old, "key": "teamtailor:repostfixture:81232",
                   "url": "https://repostfixture.teamtailor.com/jobs/81232-data-engineer"}
    prior = enqueue_run(conn, "live")
    version_posting(conn, old, profile_data(conn), "manual", prior)
    old_id = digest(old["key"])[:24]
    record_presence(conn, board["id"], [old_id])
    conn.execute("DELETE FROM sources WHERE id<>%s", (board["id"],))

    def partial(*args, **kwargs):
        raise PartialBoardRead([replacement], TimeoutError("posting timed out"))

    monkeypatch.setattr(worker, "collect", partial)
    run_id = enqueue_run(conn, "live")
    worker.process_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
    assert conn.execute("SELECT url FROM jobs WHERE id=%s", (old_id,)).fetchone()["url"] == old["url"]
