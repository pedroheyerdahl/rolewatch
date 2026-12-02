import pytest

from rolewatch import exa, worker
from rolewatch.store import digest, enqueue_run, record_presence, record_status, version_posting

from tests.search_fixtures import POSTING, run_exact_links

@pytest.fixture
def preset_jobs(conn, profile):
    from psycopg.types.json import Jsonb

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
    def statuses(queue, **filters):
        params = {"workspace": "demo", "queue": queue, **filters}
        browse = api_client.get("/api/jobs/browse", params=params)
        metadata = api_client.get("/api/jobs/metadata", params=params)
        assert browse.status_code == metadata.status_code == 200, (browse.text, metadata.text)
        assert browse.json().keys() == {"jobs", "total"}
        return browse.json()["total"], [row["value"] for row in metadata.json()["facets"]["status"]]

    assert statuses("review") == (2, ["Needs review", "Ready to review"])
    assert statuses("review", status="Needs review", title="AI Engineer", place="Remote · Location unclear")[0] == 1
    assert statuses("applications") == (1, ["Submitted"])
    assert statuses("all")[0] == 4
    assert statuses("skipped", q="Preset test", pay="undisclosed")[0] == 1
    assert statuses("review", pay="published")[0] == 0
    assert statuses("review", eligibility="eligible")[0] == 2
    assert statuses("review", eligibility="unknown")[0] == 0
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
    assert statuses("applications") == (1, ["Submitted"])
    retry = api_client.put(path, json={"status": "Submitted", "expected_status": "Not applied yet"})
    assert retry.status_code == 200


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
    monkeypatch.setattr(exa, "get_live_pages", lambda _: {})
    monkeypatch.setattr(exa, "collect", lambda _: [])
    run_id = run_exact_links(conn, web, ats)
    result = next(row for row in client.get("/api/runs").json() if row["id"] == str(run_id))
    assert result["phase"] == "partial"
    assert result["link_results"] == [
        {"url": ats, "state": "not_listed", "error": "The opening was not listed on the employer board."},
        {"url": web, "state": "unverified", "error": "Fresh page content was unavailable."},
    ]
