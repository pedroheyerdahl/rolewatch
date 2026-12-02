from unittest.mock import Mock

import httpx
import pytest
from openai import APITimeoutError

from rolewatch import config, discovery, discovery_leads, exa, exa_client, jobgether, source_http, worker
from rolewatch.store import digest, enqueue_run, settle_run, version_posting
from rolewatch.worker import claim

from tests.search_fixtures import LEADS, POSTING, run_exact_links, start_search


def test_hacker_news_lead_retries_after_a_transient_board_failure(search_connections, monkeypatch, conn):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    url = "https://jobs.ashbyhq.com/retry-fixture/req"
    posting = {"key": "ashby:api.ashbyhq.com:retry-fixture:req", "title": "AI Engineer", "company": "Retry",
               "url": url, "location": "Brazil remote", "description": "Own agent workflows.",
               "countries": ["BR"], "location_scope": "eligible", "raw": {"id": "req"}}
    monkeypatch.setattr(discovery, "hacker_news",
                        lambda previous: ([55], 1, [] if 55 in previous
                                          else [{"url": url, "title": "AI Engineer", "highlight": "", "hn_id": 55}]))
    boards = []
    monkeypatch.setattr(discovery_leads, "collect", lambda board, **_: boards.append(board["url"]) or _raise(OSError("HTTP 503")))

    def lead_state(run_id):
        return conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s", (run_id,)).fetchone()

    def fresh_run():
        run_id = enqueue_run(conn, "search")
        return conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()

    first = fresh_run()
    discovery.discovery_run(first)
    assert lead_state(first["id"])["state"] == "board_unavailable"

    # The failed story is re-checked next run instead of being skipped as already seen.
    monkeypatch.setattr(discovery_leads, "collect", lambda board, **_: boards.append(board["url"]) or [posting])
    second = fresh_run()
    discovery.discovery_run(second)
    assert lead_state(second["id"])["state"] == "verified"
    assert len(boards) == 2


def _raise(exc):
    raise exc


@pytest.fixture
def jobgether_search(search_stack, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    _, calls = search_stack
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
                raise exa_client.ExaError("Temporary lookup failure")
            return [
                {"title": "Staff AI Engineer at Discovery Fixture", "url": "https://jobs.lever.co/jobgether/repost"},
                {"title": "Staff AI Engineer at Other Company", "url": "https://jobs.ashbyhq.com/other-company/req"},
                {"title": "Data Engineer at Discovery Fixture", "url": "https://jobs.ashbyhq.com/discovery-fixture/req2"},
                {"title": "Staff AI Engineer at Discovery Fixture", "url": direct, "highlight": ""},
            ]
        return []

    posting = {**POSTING, "key": "ashby:api.ashbyhq.com:discovery-fixture:req1",
               "url": direct, "title": offer["title"], "company": offer["company"], "raw": {"id": "req1"}}
    monkeypatch.setattr(discovery, "profile_data", lambda _conn: {
        "criteria": {"titles": ["Senior Applied AI Engineer"], "residence": "BR"},
        "facts": [], "languages": [],
    })
    monkeypatch.setattr(source_http, "fetch_json", jobgether_api)
    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(discovery_leads, "collect", lambda board: calls["boards"].append(board["url"]) or [posting])

    return offer, direct, queries


def test_jobgether_search_verifies_original_requisition(search_stack, jobgether_search, conn):
    client, calls = search_stack
    offer, direct, queries = jobgether_search
    run = start_search(client, conn)
    worker.process_run(run)
    assert {q["locations"][0] for q in queries if q["keyword"] == ["Senior Applied AI Engineer"]} == {"brazil", "south-america"}
    assert {row["title"] for row in calls["steps"][0]["jobgether_offers"]} == {offer["title"], "Finance Researcher"}
    assert calls["steps"][0]["brief"]["residence_country"] == "Brazil"
    assert {"employer_locations", "employment_types", "excluded_posting_languages",
            "exclude_local_payroll"} <= calls["steps"][0]["brief"].keys()
    assert calls["boards"] == ["https://api.ashbyhq.com/posting-api/job-board/discovery-fixture"]
    assert sum(q.startswith("Engineer, Applied AI") for q in calls["searches"]) == 2
    saved = conn.execute("SELECT * FROM runs WHERE id=%s", (run["id"],)).fetchone()
    lead = conn.execute("SELECT url,state FROM discovery_leads WHERE run_id=%s AND state='verified'",
                        (run["id"],)).fetchone()
    assert lead == {"url": direct, "state": "verified"}
    receipt = next(r for r in saved["sources"] if r["id"] == "jobgether:jobs")
    assert (receipt["state"], receipt["seen"], receipt["error"]) == (
        "error", 2, "Senior Applied AI Engineer / brazil: timed out")
    assert receipt["category"] == "temporarily_unavailable"
    assert [r["id"] for r in saved["sources"] if r["state"] == "error"] == ["jobgether:jobs"]
    assert conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s AND state='queued'",
                        (run["id"],)).rowcount == 1
    worker.process_run(saved)
    assert sum(q.startswith("Engineer, Applied AI") for q in calls["searches"]) == 2


def test_jobgether_lookup_failure_keeps_its_category_after_resume(search_stack, jobgether_search, monkeypatch, conn):
    from types import SimpleNamespace

    client, _ = search_stack
    offer, _, _ = jobgether_search
    attempts = []

    def unavailable(candidate):
        attempts.append(candidate["title"])
        raise exa_client.ExaError("Exa search timed out") from TimeoutError()

    monkeypatch.setattr(jobgether, "employer_leads", unavailable)
    model = discovery.init_chat_model().with_structured_output(discovery.DiscoveryStep)
    decide = model.invoke

    def interrupt_after_first_lookup(messages):
        if attempts:
            raise RuntimeError("Worker interrupted")
        return decide(messages)

    run = start_search(client, conn)
    model_factory = SimpleNamespace(with_structured_output=lambda _: SimpleNamespace(invoke=interrupt_after_first_lookup))
    with monkeypatch.context() as interrupted:
        interrupted.setattr(discovery, "init_chat_model", lambda *args, **kwargs: model_factory)
        with pytest.raises(RuntimeError, match="Worker interrupted"):
            worker.process_run(run)

    saved = conn.execute("SELECT * FROM runs WHERE id=%s", (run["id"],)).fetchone()
    checkpoint = next(receipt["jobgether_lookups"] for receipt in saved["sources"] if receipt.get("jobgether_lookups"))
    assert list(checkpoint.values()) == [{"error": "Exa search timed out", "category": "temporarily_unavailable"}]
    worker.process_run(saved)
    assert attempts == [offer["title"], offer["title"]]
    failures = client.get("/api/runs").json()[0]["source_failures"]
    assert {"name": "Discovery agent", "error": "Exa search timed out", "category": "temporarily_unavailable"} in failures


def test_discovery_model_timeout_keeps_board_results_and_reports_failure(search_stack, monkeypatch, conn):
    client, _ = search_stack
    model = Mock()
    decide = model.with_structured_output.return_value.invoke
    decide.side_effect = [
        discovery.DiscoveryStep(queries=[discovery.DiscoveryQuery(scope="boards", query="Remote AI jobs")], inspect=[]),
        APITimeoutError(httpx.Request("POST", "https://api.openai.com/v1/responses")),
    ]
    monkeypatch.setattr(discovery, "init_chat_model", lambda *_a, **_k: model)
    run = start_search(client, conn)

    worker.process_run(run)

    result = client.get("/api/runs").json()[0]
    assert result["phase"] == "screening"
    assert result["postings"] == {"new": 1}
    assert result["source_failures"] == [{"name": "Discovery agent", "error": "Discovery model timed out.",
                                          "category": "temporarily_unavailable"}]


def test_discovery_stops_when_model_repeats_a_query(search_stack, monkeypatch, conn):
    client, _ = search_stack
    query = discovery.DiscoveryQuery(scope="boards", query="Remote AI jobs")
    model = Mock()
    decide = model.with_structured_output.return_value.invoke
    decide.return_value = discovery.DiscoveryStep(queries=[query], inspect=[])
    monkeypatch.setattr(discovery, "init_chat_model", lambda *_a, **_k: model)
    run = start_search(client, conn)

    worker.process_run(run)

    assert decide.call_count == 2
    sources = conn.execute("SELECT sources FROM runs WHERE id=%s", (run["id"],)).fetchone()["sources"]
    assert [r["id"] for r in sources if r["id"].startswith("agent:")] == ["agent:step:00", "agent:done"]


def test_resumed_discovery_stops_work_already_over_budget(search_stack, monkeypatch, conn):
    client, _ = search_stack
    run_id = start_search(client, conn)["id"]
    receipts = [
        {"id": "jobgether:jobs", "offers": [{"title": f"Role {i}"} for i in range(1, 5)]},
        {"id": "agent:step:00", "inspected": 2, "jobgether_lookups": {"1": None, "2": None}},
    ]
    for i in (1, 2):
        conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,state)
                        VALUES (%s,%s,'Engineer','','agent:step:00','candidate')""",
                     (run_id, f"https://employer.example/roles/{i}"))
    model = Mock()
    decide = model.with_structured_output.return_value.invoke
    decide.return_value = discovery.DiscoveryStep(queries=[], inspect=[1, 2], resolve_jobgether=[3, 4])
    monkeypatch.setattr(discovery, "init_chat_model", lambda *args, **kwargs: model)
    monkeypatch.setattr(discovery, "DISCOVERY_MAX_INSPECTIONS", 1)
    monkeypatch.setattr(discovery, "DISCOVERY_MAX_JOBGETHER_LOOKUPS", 1)
    calls = []
    monkeypatch.setattr(jobgether, "employer_leads", lambda offer: calls.append(offer["title"]) or [])
    monkeypatch.setattr(discovery_leads, "verify_leads", lambda *args, urls, **kwargs: calls.extend(urls))

    discovery.run_search_agent(run_id, receipts)

    assert calls == []
    decide.assert_called_once()


def test_search_verifies_leads_resumes_from_receipts_and_keeps_application_history(search_stack, conn):
    client, calls = search_stack
    run = start_search(client, conn)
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
    assert {(lead["title"], lead["state"]) for lead in calls["steps"][1]["leads"]} == {
        ("Exact opening", "pending"), ("Stale opening", "pending"),
    }
    assert client.get("/api/runs").json()[0]["postings"] == {"new": 1}
    job_id = digest(POSTING["key"])[:24]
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
    assert client.put(f"/api/jobs/{job_id}/application", json={"status": "Submitted"}).json()["status"] == "Submitted"
    conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s", (run["id"],))
    settle_run(conn, run["id"])
    repeat = start_search(client, conn)
    worker.process_run(repeat)
    assert len(calls["searches"]) == 4
    assert any(lead["state"] == "known" for step in calls["steps"] for lead in step["leads"])
    result = next(row for row in client.get("/api/runs").json() if row["id"] == str(repeat["id"]))
    assert result["new_versions"] == 0
    assert client.get("/api/jobs/" + job_id).json()["status"] == "Submitted"
    listed = client.get("/api/jobs/browse", params={"status": "Submitted"}).json()
    assert job_id in {job["id"] for job in listed["jobs"]}


def test_recent_board_results_reach_the_agent_with_a_full_web_backlog(search_stack, monkeypatch, conn):
    client, calls = search_stack
    run = start_search(client, conn)
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda _urls: {})
    conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,state)
        SELECT %s,'https://example.test/jobs/' || number,'Older lead','','agent:step:00','candidate'
        FROM generate_series(1, 66) AS number""", (run["id"],))
    conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,state)
        VALUES (%s,%s,'Latest board opening','','agent:step:01','pending')""", (run["id"], POSTING["url"]))

    discovery.run_search_agent(run["id"], [])
    leads = calls["steps"][0]["leads"]
    assert len(leads) == 64
    assert any(lead["title"] == "Latest board opening" and lead["state"] == "pending" for lead in leads)


def test_failed_boards_make_the_run_partial_and_a_new_run_retries_failed_assessments(search_stack, monkeypatch, conn):
    from urllib.error import HTTPError

    client, _ = search_stack

    def unavailable(_board):
        raise HTTPError("https://example.test/jobs", 503, "Service Unavailable", None, None)

    monkeypatch.setattr(discovery_leads, "collect", unavailable)
    run = start_search(client, conn)
    worker.process_run(run)
    result = client.get("/api/runs").json()[0]
    assert result["phase"] == "partial"
    assert {"name": "fixture", "error": "HTTP Error 503: Service Unavailable",
            "category": "temporarily_unavailable"} in result["source_failures"]
    assert client.get("/api/runs/latest").json()["latest"]["source_failure_count"] == len(result["source_failures"])

    posting = {**POSTING, "key": "fixture:retry", "url": "https://example.test/retry"}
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


def test_hacker_news_and_search_board_leads_share_a_read_outside_the_web_budget(search_stack, monkeypatch, conn):
    client, calls = search_stack
    board_leads = LEADS + [
        {"url": f"https://jobs.ashbyhq.com/fixture/stale-{i}", "title": "Stale opening", "highlight": ""}
        for i in range(20)
    ]
    web_leads = [
        {"url": f"https://acme.com/jobs/{i}", "title": "Engineer", "highlight": ""} for i in range(3)
    ]
    hn_url = "https://jobs.ashbyhq.com/fixture/hn-opening"
    monkeypatch.setattr(discovery, "hacker_news", lambda _previous: ([55], 1, [
        {"url": hn_url, "title": "HN opening", "highlight": "", "hn_id": 55},
    ]))
    monkeypatch.setattr(discovery, "DISCOVERY_MAX_INSPECTIONS", 1)
    monkeypatch.setattr(exa, "search", lambda *args, **kwargs: [*board_leads, *web_leads])
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls: {})
    run = start_search(client, conn)
    worker.process_run(run)

    states = {row["url"]: row["state"] for row in conn.execute(
        "SELECT url,state FROM discovery_leads WHERE run_id=%s", (run["id"],))}
    assert states[hn_url] == "not_listed"
    assert states[POSTING["url"]] == "verified"
    assert all(states[lead["url"]] == "not_listed" for lead in board_leads if lead["url"] != POSTING["url"])
    assert sorted(states[lead["url"]] for lead in web_leads) == ["candidate", "candidate", "unverified"]
    assert calls["boards"] == ["https://api.ashbyhq.com/posting-api/job-board/fixture"]


def test_automatic_board_verification_resumes_from_pending_leads(search_stack, monkeypatch, conn):
    client, calls = search_stack
    collect = discovery_leads.collect
    monkeypatch.setattr(discovery_leads, "collect", lambda _board: _raise(RuntimeError("Worker interrupted")))
    run = start_search(client, conn)
    with pytest.raises(RuntimeError, match="Worker interrupted"):
        worker.process_run(run)

    saved = conn.execute("SELECT * FROM runs WHERE id=%s", (run["id"],)).fetchone()
    assert any(receipt["id"] == "agent:done" for receipt in saved["sources"])
    assert conn.execute("SELECT count(*) AS count FROM discovery_leads WHERE run_id=%s AND state='pending'",
                        (run["id"],)).fetchone()["count"] == len(LEADS)
    monkeypatch.setattr(discovery_leads, "collect", collect)
    worker.process_run(saved)
    assert len(calls["searches"]) == 2
    assert calls["boards"] == ["https://api.ashbyhq.com/posting-api/job-board/fixture"]
    assert conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (run["id"], POSTING["url"])).fetchone()["state"] == "verified"


def test_discovery_checkpoints_concurrent_searches_and_keeps_partial_results(search_stack, monkeypatch, conn):
    import json
    from threading import Barrier
    from types import SimpleNamespace

    client, _ = search_stack
    run = start_search(client, conn)
    barrier = Barrier(2, timeout=5)
    calls = []

    def search(query, *, open_web, **_):
        calls.append((query, open_web))
        barrier.wait()
        if open_web:
            raise exa_client.ExaError("Exa search timed out")
        return LEADS

    def decide(messages):
        data = json.loads(messages[-1][1])
        if len(data["previous_searches"]) > 1:
            raise RuntimeError("Worker interrupted")
        return discovery.DiscoveryStep(queries=[
            discovery.DiscoveryQuery(scope="boards", query="Remote data platform roles"),
            discovery.DiscoveryQuery(scope="web", query="Remote data infrastructure roles"),
        ], inspect=[])

    def set_agent(decide):
        monkeypatch.setattr(discovery, "init_chat_model", lambda *_a, **_k:
                            SimpleNamespace(with_structured_output=lambda _: SimpleNamespace(invoke=decide)))

    monkeypatch.setattr(exa, "search", search)
    set_agent(decide)
    previous = {"id": "agent:step:00", "state": "ok",
                "searches": [{"query": "Previous search", "domains": [], "seen": 0}]}
    with pytest.raises(RuntimeError, match="Worker interrupted"):
        discovery.run_search_agent(run["id"], [previous])

    saved = conn.execute("SELECT sources FROM runs WHERE id=%s", (run["id"],)).fetchone()["sources"]
    assert sorted(calls) == [("Remote data infrastructure roles", True), ("Remote data platform roles", False)]
    assert conn.execute("SELECT count(*) AS n FROM discovery_leads WHERE run_id=%s",
                        (run["id"],)).fetchone()["n"] == 2

    def finish(messages):
        data = json.loads(messages[-1][1])
        assert data["searches_left"] == 5
        assert [(s["query"], s["seen"], s["error"]) for s in data["previous_searches"]] == [
            ("Previous search", 0, None),
            ("Remote data platform roles", 2, None),
            ("Remote data infrastructure roles", 0, "Exa search timed out"),
        ]
        return discovery.DiscoveryStep(queries=[], inspect=[])

    set_agent(finish)
    discovery.run_search_agent(run["id"], saved)
    assert len(calls) == 2


def test_open_web_discovery_requires_employer_host_before_screening(search_stack, monkeypatch, conn):
    client, _ = search_stack
    monkeypatch.setitem(config.TRUSTED_EMPLOYER_DOMAINS, "tulipsoftware.com", {"tulipsoftware"})
    url = "https://tulipsoftware.com/careers/engineer"
    index = "https://tulipsoftware.com/careers"
    copy = "https://tulipsoftware.example.com/careers/engineer"
    pages = {url: ("# Data Engineer\nCompany: Tulip Software\nLocation: Remote, Brazil\n"
                   "## Responsibilities\n- Build and operate data pipelines.\n"
                   "[Apply now](https://tulipsoftware.com/apply/engineer)", "Data Engineer | Tulip Software"),
             index: ("# Careers\nBrowse our open positions.", "Careers | Tulip Software")}
    pages[copy] = pages[url]
    def search(query, *, open_web, **kwargs):
        assert open_web and "tulip" not in query.lower()
        return [{"url": u, "title": "Search result", "highlight": ""} for u in pages]
    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls: {u: pages[u] for u in urls})
    run = start_search(client, conn)
    worker.process_run(run)
    leads = {r["url"]: r for r in conn.execute("SELECT * FROM discovery_leads WHERE run_id=%s", (run["id"],))}
    assert leads[index]["state"] == "unverified" and leads[index]["job_id"] is None
    assert leads[copy]["state"] == "unverified" and leads[copy]["job_id"] is None
    job = leads[url]["job_id"]
    assert job and leads[url]["state"] == "verified" and leads[url]["board"] is None
    assert conn.execute("SELECT 1 FROM job_sources WHERE job_id=%s AND on_board", (job,)).fetchone()
    assert conn.execute("SELECT 1 FROM assessments WHERE job_id=%s", (job,)).fetchone()
    receipt = next(r for r in conn.execute("SELECT sources FROM runs WHERE id=%s", (run["id"],)).fetchone()["sources"]
                   if r["id"].startswith("agent:step:") and r.get("searches"))
    assert receipt["searches"][0]["domains"] == []
    # Absence from future search results cannot close a role. A weekly page
    # recheck can, once the employer explicitly marks the opening closed.
    conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s", (run["id"],))
    settle_run(conn, run["id"])
    conn.execute("UPDATE runs SET created_at=now()-interval '8 days' WHERE id=%s", (run["id"],))
    monkeypatch.setattr(exa, "search", lambda *args, **kwargs: [])
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls: {u: ("This position is closed.", "Data Engineer") for u in urls})
    later = start_search(client, conn)
    worker.process_run(later)
    lead = conn.execute("SELECT query,state FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (later["id"], url)).fetchone()
    assert lead == {"query": "Open web recheck", "state": "not_listed"}
    assert not conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job,)).fetchone()["on_board"]


@pytest.mark.parametrize('stop_at_search', [False, True])
def test_exa_stop_skips_remaining_web_requests_and_still_checks_boards(search_stack, monkeypatch, stop_at_search, conn):
    from urllib.error import HTTPError

    client, calls = search_stack
    web = [{'url': f'https://acme.com/jobs/{i}', 'title': 'Engineer', 'highlight': ''} for i in range(11)]
    rate_limit = HTTPError('https://api.exa.ai/contents', 429, 'Too Many Requests', None, None)

    def search(query, **kwargs):
        if stop_at_search and query.endswith("two"):
            raise exa_client.ExaError('Rate limited', stop=True) from rate_limit
        return [*web, *LEADS]

    contents_calls = []
    def contents(urls):
        contents_calls.append(urls)
        raise exa_client.ContentsError('Rate limited', stop=True) from rate_limit

    monkeypatch.setattr(exa, 'search', search)
    monkeypatch.setattr(discovery_leads, 'get_live_pages', contents)
    run = start_search(client, conn)
    worker.process_run(run)
    assert len(contents_calls) == (0 if stop_at_search else 1)
    assert calls["boards"] == ["https://api.ashbyhq.com/posting-api/job-board/fixture"]
    states = conn.execute("SELECT state,error,failure_category FROM discovery_leads WHERE run_id=%s AND board IS NULL",
                          (run['id'],)).fetchall()
    inspected = [row for row in states if row["state"] != "candidate"]
    assert len(states) == 11 and inspected
    assert all(row == {"state": "board_unavailable", "error": "Rate limited", "failure_category": "rate_limited"}
               for row in inspected)


def test_web_rechecks_prioritize_oldest_attempt_over_url_order(search_stack, monkeypatch, conn):
    client, _ = search_stack
    monkeypatch.setitem(config.TRUSTED_EMPLOYER_DOMAINS, "fairnessfixture.com", {"fairnessfixture"})
    earlier = "https://fairnessfixture.com/jobs/z"
    later = [f"https://fairnessfixture.com/jobs/a{i}" for i in range(10)]
    page = ("# Data Engineer\nCompany: FairnessFixture\nLocation: Remote, Brazil\n"
            "## Responsibilities\nBuild pipelines.\n[Apply now](/apply)", "Data Engineer | FairnessFixture")
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls: dict.fromkeys(urls, page))
    older_run = run_exact_links(conn, earlier)
    newer_run = run_exact_links(conn, *later)
    conn.execute("UPDATE runs SET created_at=now()-interval '30 days',state='complete' WHERE id=%s", (older_run,))
    conn.execute("UPDATE runs SET created_at=now()-interval '8 days',state='complete' WHERE id=%s", (newer_run,))
    sighting = enqueue_run(conn, "search")
    conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,state)
                   VALUES (%s,%s,'Data Engineer','','agent:step:00','known')""", (sighting, earlier))
    conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (sighting,))
    monkeypatch.setattr(exa, "search", lambda *args, **kwargs: [])
    run = start_search(client, conn)
    worker.process_run(run)
    urls = {row["url"] for row in conn.execute(
        "SELECT url FROM discovery_leads WHERE run_id=%s AND query='Open web recheck'", (run["id"],))}
    assert urls == {earlier, *later[:9]}


def test_discovery_reverifies_a_reopened_employer_page(search_stack, monkeypatch, conn):
    client, _ = search_stack
    monkeypatch.setitem(config.TRUSTED_EMPLOYER_DOMAINS, "reopenfixture.com", {"reopenfixture"})
    url = "https://reopenfixture.com/jobs/engineer"
    page = ("# Data Engineer\nCompany: ReopenFixture\nLocation: Remote, Brazil\n"
            "## Responsibilities\nBuild pipelines.\n[Apply now](/apply)", "Data Engineer | ReopenFixture")
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls: dict.fromkeys(urls, page))
    original = run_exact_links(conn, url)
    job_id = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s", (original,)).fetchone()["job_id"]
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda _urls: {})
    run_exact_links(conn, url)
    assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job_id,)).fetchone()["on_board"]

    # A confirmed HTTP absence survives a failed model call for another page.
    other = "https://reopenfixture.com/jobs/other"
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda _urls: {url: None, other: page})
    with monkeypatch.context() as patch:
        patch.setattr(discovery_leads, "verify_pages", lambda _pages: _raise(RuntimeError("Model unavailable")))
        run_exact_links(conn, url, other)
    assert not conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job_id,)).fetchone()["on_board"]

    lead = {"url": url, "title": "Data Engineer", "highlight": "Updated posting"}
    monkeypatch.setattr(exa, "search", lambda *_a, **_k: [lead])
    updated = (page[0].replace("Build pipelines.", "Build and operate warehouse pipelines."), page[1])
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls: dict.fromkeys(urls, updated))
    run = start_search(client, conn)
    worker.process_run(run)
    assert conn.execute("SELECT state,job_id FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (run["id"], url)).fetchone() == {"state": "verified", "job_id": job_id}
    assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job_id,)).fetchone()["on_board"]
    assert conn.execute("SELECT count(*) AS n FROM assessments WHERE job_id=%s", (job_id,)).fetchone()["n"] == 2
