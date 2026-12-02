from contextlib import nullcontext
from io import BytesIO
import json
from urllib.error import HTTPError

import pytest
from psycopg.types.json import Jsonb

from rolewatch import collector, exa, worker
from rolewatch.store import add_source, digest, enqueue_run, record_presence, record_status, version_posting

from tests.search_fixtures import POSTING, run_exact_links


def test_synthetic_run_requires_replay_to_be_enabled(api_client, monkeypatch):
    monkeypatch.delenv("ROLEWATCH_ENABLE_REPLAY", raising=False)
    assert api_client.post("/api/runs", json={"kind": "demo"}).status_code == 403


@pytest.fixture
def preset_jobs(conn, profile):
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
        assert version_posting(conn, posting, profile, "fixture", run_id)
        job_id = digest(posting["key"])[:24]
        record_presence(conn, "preset-fixture", [job_id])
        state = "review" if name == "review" else "complete"
        conn.execute("UPDATE assessments SET state=%s,result=%s WHERE job_id=%s",
                     (state, Jsonb(result), job_id))
        record_status(conn, job_id, status)
    return locations


def test_job_presets_keep_status_filters_combinable_and_skip_history_out_of_applications(api_client, preset_jobs):
    def total(queue, **filters):
        browse = api_client.get("/api/jobs/browse", params={"workspace": "demo", "queue": queue, **filters})
        assert browse.status_code == 200, browse.text
        assert browse.json().keys() == {"jobs", "total"}
        return browse.json()["total"]

    assert total("review") == 2
    assert total("review", status="Needs review", title="AI Engineer", place="Remote · Location unclear") == 1
    assert total("applications") == 1
    assert total("all") == 4
    assert total("skipped", q="Preset test", pay="undisclosed") == 1
    assert total("review", pay="published") == 0
    assert total("review", eligibility="eligible") == 2
    assert total("review", eligibility="unknown") == 0
    applications = api_client.get("/api/jobs/metadata", params={"workspace": "demo", "queue": "applications"}).json()
    assert applications["facets"]["status"] == [{"value": "Submitted", "count": 1}]
    filtered = api_client.get("/api/jobs/metadata", params={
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
    stale = api_client.put(path, json={"status": "Decided not to apply", "expected_status": "Not applied yet"})
    assert stale.status_code == 409
    assert total("applications") == 1
    retry = api_client.put(path, json={"status": "Submitted", "expected_status": "Not applied yet"})
    assert retry.status_code == 200


def test_application_undo_requires_the_latest_submission_event(api_client, preset_jobs):
    job_id = digest("fixture:preset:open")[:24]
    path = f"/api/jobs/{job_id}/application?workspace=demo"
    submit = {"status": "Submitted", "expected_status": "Not applied yet"}
    first = api_client.put(path, json=submit).json()["event_id"]
    repeated = api_client.put(path, json=submit)
    assert repeated.status_code == 200 and repeated.json()["event_id"] is None
    assert api_client.put(path, json={"status": "Not applied yet"}).status_code == 200
    latest = api_client.put(path, json=submit).json()["event_id"]
    assert latest > first

    undo = {"status": "Not applied yet", "expected_status": "Submitted"}
    assert api_client.put(path, json={**undo, "expected_event_id": first}).status_code == 409
    assert api_client.put(path, json={**undo, "expected_event_id": latest}).status_code == 200
    assert api_client.get(f"/api/jobs/{job_id}?workspace=demo").json()["status"] == "Not applied yet"


def test_browse_and_detail_show_the_saved_work_location(api_client, preset_jobs):
    for name, location in preset_jobs.items():
        job_id = digest(f"fixture:preset:{name}")[:24]
        detail = api_client.get(f"/api/jobs/{job_id}?workspace=demo").json()
        assert detail["location"] == location
        if name == "review":
            assert detail["location_source"] is None
        if name == "submitted":
            assert detail["location_source"] == "https://example.test/remote-cities"
        place = "Remote · Rio de Janeiro" if name == "submitted" else location
        browse = api_client.get("/api/jobs/browse", params={"workspace": "demo", "place": place}).json()
        assert {job["id"]: job["location"] for job in browse["jobs"]} == {job_id: location}


def test_remove_watched_board_clears_only_its_presence_and_allows_manual_rewatch(api_client, conn, profile, monkeypatch):
    board_url = "https://api.lever.co/v0/postings/fixture"
    job_url = "https://jobs.lever.co/fixture/first"
    board = add_source(conn, "Fixture", "lever", board_url)
    other = add_source(conn, "Other", "lever", "https://api.lever.co/v0/postings/other")
    run_id = enqueue_run(conn, "live")
    first = {**POSTING, "key": "fixture:removed", "url": job_url}
    second = {**POSTING, "key": "fixture:both", "url": "https://jobs.lever.co/fixture/second"}
    for posting in (first, second):
        assert version_posting(conn, posting, profile, "manual", run_id)
    first_id, second_id = (digest(posting["key"])[:24] for posting in (first, second))
    record_presence(conn, board["id"], [first_id, second_id])
    record_presence(conn, other["id"], [second_id])
    record_status(conn, first_id, "Submitted")

    assert api_client.delete(f"/api/sources/{board['id']}").json() == {"removed": True}
    worker.recover_work(conn)
    assert api_client.get("/api/companies").json()["watched"] == [other]
    first_detail = api_client.get(f"/api/jobs/{first_id}").json()
    assert first_detail["status"] == "Submitted" and not first_detail["has_live_source"]
    assert api_client.get(f"/api/jobs/{second_id}").json()["has_live_source"]

    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    checks = []

    def collect(source):
        checks.append(source["id"])
        return [first, second] if source["id"] == board["id"] else [second]

    monkeypatch.setattr(worker, "collect", collect)
    worker.source_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
    assert checks == [other["id"]]

    assert api_client.post("/api/companies/watch", json={"name": "Fixture", "url": job_url}).json() == board
    assert not api_client.get(f"/api/jobs/{first_id}").json()["has_live_source"]
    worker.source_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
    assert checks == [other["id"], board["id"]]
    assert api_client.get(f"/api/jobs/{first_id}").json()["has_live_source"]


@pytest.mark.parametrize("kind", ["live", "links"])
def test_board_fetch_cannot_publish_after_removal(api_client, search_connections, conn, monkeypatch, kind):
    url = "https://jobs.lever.co/fixture/first"
    board = add_source(conn, "Fixture", "lever", "https://api.lever.co/v0/postings/fixture")
    reads = []

    def collect(source):
        reads.append(source["id"])
        assert api_client.delete(f"/api/sources/{board['id']}").status_code == 200
        return [collector._normalize(source, {"id": "first", "text": "Data Engineer", "hostedUrl": url})]

    monkeypatch.setattr(exa if kind == "links" else worker, "collect", collect)
    for _ in range(2):
        if kind == "links":
            run_id = run_exact_links(conn, url)
            lead = conn.execute("SELECT state,job_id FROM discovery_leads WHERE run_id=%s", (run_id,)).fetchone()
            assert lead == {"state": "unverified", "job_id": None}
        else:
            run_id = enqueue_run(conn, kind)
            worker.process_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
            assert conn.execute("SELECT seen FROM runs WHERE id=%s", (run_id,)).fetchone()["seen"] == 0
    assert reads == [board["id"]]
    assert api_client.get("/api/companies").json()["watched"] == []
    assert not conn.execute("SELECT 1 FROM jobs WHERE url=%s", (url,)).fetchone()


@pytest.mark.parametrize(("application_url", "expected"), [
    ("https://example.test/posting/apply", "https://example.test/posting/apply"),
    (None, "https://example.test/posting/apply"),
    ("https://example.test/forms/saved", None),
])
def test_job_detail_returns_an_explicit_posting_url(api_client, conn, profile, application_url, expected):
    url = "https://example.test/posting/apply" if expected else application_url
    posting = {**POSTING, "url": url, "application_url": application_url, "tracker_import": expected is None}
    run_id = enqueue_run(conn, "live")
    assert version_posting(conn, posting, profile, "manual", run_id)
    row = api_client.get(f"/api/jobs/{digest(posting['key'])[:24]}").json()
    assert row["posting_url"] == expected


def test_exact_links_use_normal_verification_without_running_a_broad_search(search_stack, monkeypatch, conn):
    _, calls = search_stack
    url = "https://www.phdata.io/jobs?gh_jid=8084122&utm_source=example"
    canonical = "https://job-boards.greenhouse.io/phdata/jobs/8084122"
    from rolewatch.collector import _normalize

    monkeypatch.setattr(exa, "collect", lambda source: [_normalize(source, {
        "id": 8084122, "title": "Machine Learning Solutions Architect", "absolute_url": canonical,
        "location": {"name": "LATAM - Remote"}, "content": "Build production AI systems.",
    })])
    for ordinal in range(2):
        run_id = exa.enqueue_link_run(conn, [url, canonical])
        run = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()
        worker.process_run(run)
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


def test_a_board_read_failure_only_marks_the_requested_leads(search_stack, monkeypatch, conn):
    first, second = (f"https://jobs.lever.co/partial-verification/job-{index}" for index in (1, 2))
    run_id = exa.enqueue_link_run(conn, [first, second])

    def unavailable(_):
        raise TimeoutError("Temporary connection failure")

    monkeypatch.setattr(exa, "collect", unavailable)
    exa.verify_leads(run_id, urls=[first])
    rows = conn.execute("SELECT url,state,failure_category FROM discovery_leads WHERE run_id=%s", (run_id,)).fetchall()
    assert {row["url"]: (row["state"], row["failure_category"]) for row in rows} == {
        first: ("board_unavailable", "temporarily_unavailable"), second: ("pending", None),
    }


@pytest.mark.parametrize("matching_copy", [False, True])
def test_a_timed_out_requisition_keeps_other_results_and_existing_presence(
        search_connections, monkeypatch, conn, matching_copy):
    first = "https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1"
    second = first.replace("JR1", "JR2")
    timeout = False
    description = " ".join(f"responsibility-{index}" for index in range(30))

    def fetch(url):
        requisition = url.rsplit("_", 1)[-1]
        if timeout and requisition == "JR2":
            raise TimeoutError("posting timed out")
        title = "Engineer" if matching_copy else f"Engineer {requisition}"
        return {"jobPostingInfo": {"jobReqId": requisition, "title": title, "canApply": True,
                                   "jobDescription": description}}

    monkeypatch.setattr(collector, "_fetch_json", fetch)
    initial = run_exact_links(conn, second)
    job_id = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s", (initial,)).fetchone()["job_id"]
    timeout = True
    run_id = run_exact_links(conn, first, second)
    rows = conn.execute("SELECT url,state,failure_category FROM discovery_leads WHERE run_id=%s", (run_id,)).fetchall()
    assert {row["url"]: (row["state"], row["failure_category"]) for row in rows} == {
        first: ("verified", None), second: ("board_unavailable", "temporarily_unavailable"),
    }
    assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job_id,)).fetchone()["on_board"]
    assert conn.execute("SELECT url FROM jobs WHERE id=%s", (job_id,)).fetchone()["url"] == second


@pytest.mark.parametrize("kind", ["live", "links"])
def test_workday_cooldown_recovers_the_opening_in_the_same_run(api_client, search_connections, conn, monkeypatch, kind):
    url = "https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1"
    board, _ = collector.ats_lead(url)
    add_source(conn, board["name"], board["kind"], board["url"])
    now, detail_checks = 100.0, []

    def sleep(seconds):
        nonlocal now
        now += seconds

    def open_request(request, *, timeout):
        if request.get_method() == "POST":
            return BytesIO(json.dumps({"total": 1, "jobPostings": [{"externalPath": "/job/Engineer_JR1"}]}).encode())
        detail_checks.append(now)
        if len(detail_checks) <= 2:
            raise HTTPError(request.full_url, 429, "Too Many Requests", {}, BytesIO())
        return BytesIO(json.dumps({"jobPostingInfo": {"jobReqId": "JR1", "title": "Data Engineer",
                            "canApply": True, "jobDescription": "Build and maintain data pipelines."}}).encode())

    monkeypatch.setattr(collector.OPENER, "open", open_request)
    monkeypatch.setattr(collector, "monotonic", lambda: now)
    monkeypatch.setattr(collector, "sleep", sleep)
    monkeypatch.setattr(collector, "_workday_ready_at", 0.0)

    if kind == "links":
        run_id = run_exact_links(conn, url)
    else:
        run_id = enqueue_run(conn, kind)
        worker.process_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
    run = next(row for row in api_client.get("/api/runs").json() if row["id"] == str(run_id))
    assert [when - detail_checks[0] for when in detail_checks] == [0, 5, 65.5 if kind == "live" else 65]
    assert run["source_failures"] == []
    assert run["phase"] == "screening"
    assert conn.execute("SELECT 1 FROM jobs WHERE url=%s", (url,)).fetchone()


@pytest.mark.parametrize("kind", ["live", "links"])
@pytest.mark.parametrize("persistent", [False, True], ids=["recovers", "one-board-stays-throttled"])
def test_workday_cooldown_defers_other_boards_without_delaying_lever(
        api_client, search_connections, conn, monkeypatch, kind, persistent):
    workday = [
        f"https://fixture{i}.wd3.myworkdayjobs.com/Careers/job/Engineer_JR{i}"
        for i in range(4)
    ]
    lever = "https://jobs.lever.co/z-fixture/engineer"
    for url in [*workday, lever]:
        board, _ = collector.ats_lead(url)
        add_source(conn, board["name"], board["kind"], board["url"])

    now = 100.0
    lever_at = []
    workday_checks = []
    first_host = None

    def sleep(seconds):
        nonlocal now
        now += seconds

    def open_request(request, *, timeout):
        nonlocal first_host
        if request.host == "api.lever.co":
            lever_at.append(now)
            return BytesIO(b'[{"id":"engineer","text":"Platform Engineer","hostedUrl":"https://jobs.lever.co/z-fixture/engineer"}]')
        workday_checks.append(now)
        if len(workday_checks) == 1:
            first_host = request.host
        if len(workday_checks) == 1 or (persistent and request.host == first_host):
            raise HTTPError(request.full_url, 429, "Too Many Requests", {"Retry-After": "60"}, BytesIO())
        req = request.host.split(".")[0][-1]
        payload = ({"total": 1, "jobPostings": [{"externalPath": f"/job/Engineer_JR{req}"}]}
                   if request.get_method() == "POST" else
                   {"jobPostingInfo": {"jobReqId": f"JR{req}", "title": "Data Engineer", "canApply": True,
                                       "jobDescription": "Build and maintain data pipelines."}})
        return BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(collector.OPENER, "open", open_request)
    monkeypatch.setattr(collector, "monotonic", lambda: now)
    monkeypatch.setattr(collector, "sleep", sleep)
    monkeypatch.setattr(collector, "_workday_ready_at", 0.0)

    if kind == "links":
        run_id = run_exact_links(conn, *workday, lever)
    else:
        run_id = enqueue_run(conn, kind)
        worker.process_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
    run = next(row for row in api_client.get("/api/runs").json() if row["id"] == str(run_id))
    assert lever_at == [100]
    assert workday_checks[:2] == [100, 160]
    expected = {*workday, lever}
    if persistent:
        unavailable = next(url for url in workday if first_host in url)
        expected.remove(unavailable)
        board, _ = collector.ats_lead(unavailable)
        assert run["source_failures"] == [{"name": board["name"], "category": "rate_limited", "error": None}]
    else:
        assert run["source_failures"] == []
    assert {row["url"] for row in conn.execute("SELECT url FROM jobs")} == expected


def test_run_history_summarizes_legacy_workday_rate_limits(api_client, conn):
    run_id = enqueue_run(conn, "live")
    saved = [
        {"name": "ABB", "state": "error", "error": "OSError: Workday rate limited requests (HTTP 429). Retry in 60 seconds."},
        {"name": "BP", "state": "partial", "error": "HTTPError: HTTP Error 429: Workday rate limited requests. Retry in 42 seconds."},
        {"name": "Other", "state": "error", "error": "Unexpected response for a log entry about HTTP 429"},
    ]
    conn.execute("UPDATE runs SET state='partial',sources=%s WHERE id=%s", (Jsonb(saved), run_id))
    url = "https://abb.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1"
    links_id = exa.enqueue_link_run(conn, [url])
    conn.execute("""UPDATE discovery_leads SET state='board_unavailable',
        error='Workday rate limited requests (HTTP 429). Retry in 60 seconds.' WHERE run_id=%s""", (links_id,))
    runs = {row["id"]: row for row in api_client.get("/api/runs").json()}
    run = runs[str(run_id)]
    assert {row["name"]: (row["category"], row["error"]) for row in run["source_failures"]} == {
        "ABB": ("rate_limited", None), "BP": ("rate_limited", None), "Other": ("failed", saved[-1]["error"]),
    }
    assert runs[str(links_id)]["link_results"] == [{"url": url, "state": "board_unavailable", "error": None}]


def test_exact_ats_absence_clears_only_the_confirmed_source(search_stack, monkeypatch, conn):
    from rolewatch.collector import _normalize

    first = "https://jobs.lever.co/presencefixture/first"
    sibling = "https://jobs.lever.co/presencefixture/sibling"
    monkeypatch.setattr(exa, "collect", lambda source: [
        _normalize(source, {"id": req, "text": title, "hostedUrl": url})
        for req, title, url in [("first", "Data Engineer", first), ("sibling", "Support Engineer", sibling)]
    ])
    initial = run_exact_links(conn, first, sibling)
    job = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s AND url=%s", (initial, first)).fetchone()["job_id"]
    record_presence(conn, "other-source", [job])

    def unavailable(_):
        raise OSError("Temporary board outage")

    monkeypatch.setattr(exa, "collect", unavailable)
    run_exact_links(conn, first)
    assert all(r["on_board"] for r in conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job,)))

    monkeypatch.setattr(exa, "collect", lambda _: [])
    removed = run_exact_links(conn, first)
    assert conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s", (removed,)).fetchone()["state"] == "not_listed"
    presences = conn.execute("""SELECT j.url,s.source_id,s.on_board FROM job_sources s JOIN jobs j ON j.id=s.job_id
        WHERE j.url IN (%s,%s)""", (first, sibling)).fetchall()
    assert len(presences) == 3
    assert [r["url"] for r in presences if not r["on_board"]] == [first]
    assert next(r["on_board"] for r in presences if r["source_id"] == "other-source")


def test_exact_link_run_exposes_unverified_and_missing_results(search_stack, monkeypatch, conn):
    client, _ = search_stack
    web = "https://resultfixture.com/jobs/engineer"
    ats = "https://jobs.lever.co/resultfixture/removed"
    limited = "https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1"

    def collect(source, **_):
        if source["kind"] == "workday":
            raise HTTPError(source["url"], 429, "Retry in 60 seconds", {}, None)
        return []

    monkeypatch.setattr(exa, "get_live_pages", lambda _: {})
    monkeypatch.setattr(exa, "collect", collect)
    run_id = run_exact_links(conn, web, ats, limited)
    result = next(row for row in client.get("/api/runs").json() if row["id"] == str(run_id))
    assert result["phase"] == "partial"
    assert result["link_results"] == [
        {"url": ats, "state": "not_listed", "error": "The opening was not listed on the employer board."},
        {"url": web, "state": "unverified", "error": "Fresh page content was unavailable."},
        {"url": limited, "state": "board_unavailable", "error": None},
    ]
    assert result["source_failures"] == [{"name": "test", "category": "rate_limited", "error": None}]
    assert "429" in conn.execute("SELECT error FROM discovery_leads WHERE url=%s", (limited,)).fetchone()["error"]
