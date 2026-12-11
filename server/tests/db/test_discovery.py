import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
from openai import APIConnectionError, APITimeoutError, InternalServerError

import pytest

from tests.search_fixtures import claim_test_assessments, expire_claims, process_next

from rolewatch import description_facts, screening_runs
from rolewatch import config, discovery, discovery_leads, exa, exa_client, graph, jobgether, source_http, web_postings, worker
from rolewatch.posting_facts import PostingFacts
from rolewatch.store import add_source, digest, enqueue_run, posting_id, profile_data, record_presence, version_posting

from tests.search_fixtures import LEADS, POSTING, employer_pages, queue_discovery_leads, verify_discovery_leads, start_search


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
    discovery.discovery_run(first["id"])
    assert lead_state(first["id"])["state"] == "board_unavailable"

    # The failed story is re-checked next run instead of being skipped as already seen.
    monkeypatch.setattr(discovery_leads, "collect", lambda board, **_: boards.append(board["url"]) or [posting])
    second = fresh_run()
    discovery.discovery_run(second["id"])
    assert lead_state(second["id"])["state"] == "verified"
    assert len(boards) == 2



@pytest.mark.parametrize(("redirect", "listed"), [
    (None, True), ("board", True), ("employer_page", True), (None, False),
])
def test_hacker_news_rechecks_a_verified_story_after_cancelled_screening(search_stack, monkeypatch, conn, redirect, listed):
    client, calls = search_stack
    lead = {**LEADS[0], "hn_id": 42}
    if redirect:
        lead["url"] = "https://fixture.com/careers/opening"
        target = POSTING["url"] if redirect == "board" else "https://fixture.com/careers/engineer"
        employer_page = employer_pages({target: ("Build data pipelines. [Apply now](/apply)", "Data Engineer | Fixture")})

        def live_pages(urls, *, step):
            redirects = {lead["url"]: web_postings.PageRedirect(target)} if lead["url"] in urls else {}
            return redirects | (employer_page(urls, step=step) if redirect == "employer_page" else {})

        def inspect_story(messages, **_config):
            leads = json.loads(messages[-1][1])["leads"]
            return discovery.DiscoveryStep(queries=[], inspect=[item["id"] for item in leads if item["state"] == "candidate"])

        monkeypatch.setattr(discovery, "structured_model", lambda *_a, **_k: SimpleNamespace(invoke=inspect_story))
        monkeypatch.setattr(discovery_leads, "get_live_pages", live_pages)
    else:
        monkeypatch.delenv("EXA_API_KEY")
    monkeypatch.setattr(discovery, "hacker_news", lambda seen: ([42], int(42 not in seen), [] if 42 in seen else [lead]))
    first = start_search(client, conn)
    worker.process_run(first)
    assert conn.execute("SELECT state FROM assessments WHERE run_id=%s", (first["id"],)).fetchall() == [{"state": "queued"}]
    assert client.post(f"/api/runs/{first['id']}/cancel").status_code == 200

    if not listed:
        monkeypatch.setattr(discovery_leads, "collect", lambda board: calls["boards"].append(board["url"]) or [])
    second = start_search(client, conn)
    worker.process_run(second)
    assert len(calls["boards"]) == (0 if redirect == "employer_page" else 2)
    assessments = conn.execute("SELECT state FROM assessments WHERE run_id=%s", (second["id"],)).fetchall()
    assert assessments == ([{"state": "queued"}] if listed else [])


def test_uninspected_hacker_news_lead_returns_on_the_next_search(search_stack, monkeypatch, conn):
    client, _ = search_stack
    url = "https://tulipsoftware.com/careers/engineer"
    seen = []

    def hacker_news(previous):
        seen.append(previous)
        return [42], int(42 not in previous), [
            {"url": url, "title": "Data Engineer", "highlight": "", "hn_id": 42}
        ] if 42 not in previous else []

    monkeypatch.setattr(discovery, "hacker_news", hacker_news)
    monkeypatch.setattr(discovery, "structured_model", lambda *_: SimpleNamespace(
        invoke=lambda _, **_config: discovery.DiscoveryStep(queries=[], inspect=[])))
    for _ in range(2):
        run = start_search(client, conn)
        worker.process_run(run)
        assert conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s AND url=%s",
                            (run["id"], url)).fetchone()["state"] == "candidate"
    assert seen == [set(), set()]


def test_employer_link_redirect_checks_the_exact_ats_requisition(search_stack, monkeypatch, conn):
    _, calls = search_stack
    redirect = "https://fixture-careers.com/engineering"
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls, *, step: {
        redirect: web_postings.PageRedirect(POSTING["url"]),
    } if redirect in urls else {})

    run_id = verify_discovery_leads(conn, redirect)
    leads = {row["url"]: row for row in conn.execute(
        "SELECT url,state,job_id FROM discovery_leads WHERE run_id=%s", (run_id,))}
    assert leads[redirect]["state"] == "resolved" and leads[redirect]["job_id"] is None
    assert leads[POSTING["url"]]["state"] == "verified" and leads[POSTING["url"]]["job_id"]
    assert calls["boards"] == ["https://api.ashbyhq.com/posting-api/job-board/fixture"]
    # The board of a live find joins the index for its next crawl.
    assert conn.execute("SELECT url,origin FROM rolewatch_index.sources").fetchall() == [
        {"url": "https://api.ashbyhq.com/posting-api/job-board/fixture", "origin": "workspace"}]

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
                "pagination": {"hasMore": True}}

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
        "criteria": {"titles": ["Senior Applied AI Engineer"], "residence": "BR",
                     "work_arrangements": ["remote", "hybrid"]},
        "facts": [], "languages": [],
    })
    monkeypatch.setattr(source_http, "fetch_json", jobgether_api)
    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(discovery_leads, "collect", lambda board: calls["boards"].append(board["url"]) or [posting])

    return offer, direct, queries


def test_jobgether_search_verifies_original_requisition(search_stack, jobgether_search, conn, monkeypatch):
    client, calls = search_stack
    offer, direct, queries = jobgether_search
    repost = "https://jobs.lever.co/jobgether/repost"
    add_source(conn, "Saved under another name", "lever", "https://api.lever.co/v0/postings/jobgether")
    monkeypatch.setattr(worker, "collect", lambda board: calls["boards"].append(board["url"]) or [])
    monkeypatch.setattr(discovery, "hacker_news", lambda _: ([42], 1, [{
        "url": repost, "title": "Repost", "highlight": "", "hn_id": 42,
    }]))
    run = start_search(client, conn)
    worker.process_run(run)
    assert {tuple(q["locations"]) for q in queries} == {("brazil",)}
    assert all("remoteType" not in query for query in queries)
    assert calls["steps"][0]["brief"]["work_arrangements"] == ["remote", "hybrid"]
    assert {row["title"] for row in calls["steps"][0]["jobgether_offers"]} == {offer["title"], "Finance Researcher"}
    assert calls["steps"][0]["brief"]["residence_country"] == "Brazil"
    assert {"employer_locations", "employment_types", "excluded_posting_languages"} <= calls["steps"][0]["brief"].keys()
    assert calls["boards"] == ["https://api.ashbyhq.com/posting-api/job-board/discovery-fixture"]
    assert sum(q.startswith("Engineer, Applied AI") for q in calls["searches"]) == 2
    steps = conn.execute("""SELECT step_id,state,seen,error,category FROM run_steps
        WHERE run_id=%s ORDER BY position""", (run["id"],)).fetchall()
    leads = conn.execute("SELECT url,state FROM discovery_leads WHERE run_id=%s", (run["id"],)).fetchall()
    assert {lead["url"]: lead["state"] for lead in leads if lead["url"] in (direct, repost)} == {
        direct: "verified", repost: "excluded",
    }
    step = next(s for s in steps if s["step_id"] == "jobgether:jobs")
    assert (step["state"], step["seen"], step["error"]) == (
        "error", 2, "Senior Applied AI Engineer / brazil: timed out")
    assert step["category"] == "temporarily_unavailable"
    assert [s["step_id"] for s in steps if s["state"] == "error"] == ["jobgether:jobs"]
    assert conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s AND state='queued'",
                        (run["id"],)).rowcount == 1
    worker.process_run(run)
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
    model = discovery.structured_model(config.OPENAI_MODEL, discovery.DiscoveryStep, discovery.PROMPT)
    decide = model.invoke

    def interrupt_after_first_lookup(messages, **_config):
        if attempts:
            raise RuntimeError("Worker interrupted")
        return decide(messages)

    run = start_search(client, conn)
    interrupted_model = SimpleNamespace(invoke=interrupt_after_first_lookup)
    with monkeypatch.context() as interrupted:
        interrupted.setattr(discovery, "structured_model", lambda *_: interrupted_model)
        with pytest.raises(RuntimeError, match="Worker interrupted"):
            worker.process_run(run)

    saved = conn.execute("SELECT * FROM runs WHERE id=%s", (run["id"],)).fetchone()
    checkpoint = conn.execute("""SELECT payload->'jobgether_lookups' AS lookups FROM run_steps
        WHERE run_id=%s AND payload ? 'jobgether_lookups'""", (run["id"],)).fetchone()["lookups"]
    assert list(checkpoint.values()) == [{"error": "Exa search timed out", "category": "temporarily_unavailable"}]
    worker.process_run(saved)
    assert attempts == [offer["title"], offer["title"]]
    failures = client.get("/api/runs").json()[0]["source_failures"]
    assert {"name": "Discovery agent", "error": "Exa search timed out", "category": "temporarily_unavailable"} in failures


@pytest.mark.parametrize("error_type", [APITimeoutError, APIConnectionError, InternalServerError])
def test_discovery_provider_failure_keeps_board_results_and_reports_source_issue(search_stack, monkeypatch, error_type):
    client, _ = search_stack
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    if error_type is InternalServerError:
        error = InternalServerError("Provider unavailable", response=httpx.Response(503, request=request), body=None)
    else:
        error = error_type(request=request)
    model = Mock()
    decide = model.invoke
    decide.side_effect = [
        discovery.DiscoveryStep(queries=[discovery.DiscoveryQuery(scope="boards", query="Remote AI jobs")], inspect=[]),
        error,
    ]
    monkeypatch.setattr(discovery, "structured_model", lambda *_a, **_k: model)
    client.post("/api/runs", json={"kind": "search"}).raise_for_status()

    assert process_next(None)

    result = client.get("/api/runs").json()[0]
    assert (result["phase"], result["pending_assessments"]) == ("screening", 1)
    assert result["postings"] == {"new": 1}
    message = "Discovery model timed out." if error_type is APITimeoutError else "Discovery model request failed."
    assert result["source_failures"] == [{"name": "Discovery agent", "error": message,
                                          "category": "temporarily_unavailable"}]


def test_discovery_stops_when_model_repeats_a_query(search_stack, monkeypatch, conn):
    client, _ = search_stack
    query = discovery.DiscoveryQuery(scope="boards", query="Remote AI jobs")
    model = Mock()
    decide = model.invoke
    decide.return_value = discovery.DiscoveryStep(queries=[query], inspect=[])
    monkeypatch.setattr(discovery, "structured_model", lambda *_a, **_k: model)
    run = start_search(client, conn)

    worker.process_run(run)

    assert decide.call_count == 2
    steps = conn.execute("""SELECT step_id,payload FROM run_steps
        WHERE run_id=%s AND step_id LIKE 'agent:%%' ORDER BY position""", (run["id"],)).fetchall()
    assert [step["step_id"] for step in steps] == ["agent:step:00", "agent:step:01", "agent:done"]
    assert steps[1]["payload"] == {"planner_stopped": True}


def test_discovery_does_not_start_searches_after_the_planning_deadline(search_stack, monkeypatch, conn):
    client, calls = search_stack
    deadline = config.DISCOVERY_MAX_SECONDS
    clock = iter((0, deadline - 1, deadline))
    monkeypatch.setattr(discovery, "monotonic", lambda: next(clock, deadline))

    run = start_search(client, conn)
    worker.process_run(run)

    assert len(calls["steps"]) == 1
    assert calls["searches"] == []
    terminal = conn.execute("SELECT payload FROM run_steps WHERE run_id=%s AND step_id='agent:step:00'",
                            (run["id"],)).fetchone()
    assert terminal["payload"] == {"planner_stopped": True}


@pytest.mark.parametrize("provider_stops", [False, True], ids=["budget-exhausted", "provider-stops"])
def test_resumed_discovery_stops_work_already_over_budget(search_stack, monkeypatch, conn, provider_stops):
    client, _ = search_stack
    run = start_search(client, conn)
    pending = "https://northshoredata.com/careers/1"
    for step_id, payload in [
        ("hn:jobs", {"items": []}),
        ("jobgether:jobs", {"offers": [{"title": f"Role {i}"} for i in range(1, 5)]}),
        ("agent:step:00", {"jobgether_lookups": {"1": None, "2": None}}),
        ("agent:pages", {"inspected": 1}),
    ]:
        screening_runs.save_run_step(conn, run["id"], step_id, step_id, payload=payload)
    conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,state) VALUES
                  (%s,%s,'Engineer','','agent:step:00','pending'),
                  (%s,'https://northshoredata.com/careers/2','Engineer','','agent:step:00','candidate'),
                  (%s,'https://northshoredata.com/careers/3','Engineer','','Open web recheck','pending')""",
                 (run["id"], pending, run["id"], run["id"]))
    model = Mock()
    decide = model.invoke
    decide.return_value = discovery.DiscoveryStep(queries=[], inspect=[1, 2], resolve_jobgether=[3, 4])
    monkeypatch.setattr(discovery, "structured_model", lambda *args, **kwargs: model)
    monkeypatch.setattr(discovery, "DISCOVERY_MAX_INSPECTIONS", 2)
    monkeypatch.setattr(discovery, "DISCOVERY_MAX_JOBGETHER_LOOKUPS", 1)
    calls = []
    page = web_postings.LivePage(pending, "Northshore Data", "Careers")

    def inspect(urls, *, step):
        calls.extend(urls)
        if provider_stops:
            raise exa_client.ContentsError("Rate limit", stop=True)
        return {pending: page} if pending in urls else {}

    monkeypatch.setattr(jobgether, "employer_leads", lambda offer: calls.append(offer["title"]) or [])
    monkeypatch.setattr(discovery_leads, "get_live_pages", inspect)

    worker.process_run(run)

    assert calls == [pending]
    assert decide.call_count == int(not provider_stops)
    state = conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s AND query='Open web recheck'",
                         (run["id"],)).fetchone()["state"]
    assert state == ("board_unavailable" if provider_stops else "pending")


@pytest.mark.parametrize(("limit", "recheck", "attempts"), [(1, False, 1), (2, False, 2), (2, True, 1)],
                         ids=["exhausted", "budget-for-retry", "scheduled-recheck"])
def test_resumed_inspection_consumes_a_new_slot(workspace_database, monkeypatch, limit, recheck, attempts):
    from rolewatch.store import db

    url = "https://example.test/careers/interrupted"
    query = "Open web recheck" if recheck else "agent:step:00"
    with db() as conn:
        run_id = enqueue_run(conn, "search")
        screening_runs.claim_run(conn, uuid4())
        if recheck:
            screening_runs.save_run_step(conn, run_id, "agent:rechecks", query, seen=1)
        conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,state)
            VALUES (%s,%s,'Engineer','',%s,'pending')""", (run_id, url, query))

    fetched = []

    def inspect(urls, *, step):
        fetched.extend(urls)
        if len(fetched) == 1:
            raise KeyboardInterrupt
        return dict.fromkeys(urls)

    monkeypatch.setattr(discovery_leads, "get_live_pages", inspect)
    with pytest.raises(KeyboardInterrupt):
        discovery_leads.verify_web_leads(run_id, inspection_limit=limit)
    with db() as conn:
        expire_claims(conn)
        assert screening_runs.claim_run(conn, uuid4())["id"] == run_id

    discovery_leads.verify_web_leads(run_id, inspection_limit=limit)

    assert fetched == [url] * attempts
    with db() as conn:
        assert discovery_leads.remaining_inspections(conn, run_id, limit) == (limit if recheck else limit - attempts)


def test_missing_employer_page_updates_inbox_revision_once(api_client, conn, profile, monkeypatch):
    monkeypatch.setattr(discovery_leads, "db", lambda: nullcontext(conn))
    url = "https://example.test/careers/data-engineer"
    posting = {**POSTING, "url": url, "key": "web:missing-page-fixture"}
    run_id = enqueue_run(conn, "search")
    assert version_posting(conn, posting, profile, run_id)
    record_presence(conn, discovery_leads.web_source_id(url), [posting_id(posting)])
    conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"strong"}'
                    WHERE run_id=%s""", (run_id,))
    assert len(api_client.get("/api/jobs/browse?queue=review").json()["jobs"]) == 1
    before = int(api_client.get("/api/runs/latest").json()["inbox_revision"])

    discovery_leads._record_missing_pages(run_id, [url])
    assert not api_client.get("/api/jobs/browse?queue=review").json()["jobs"]
    counts = api_client.get("/api/jobs/metadata?scope=queues").json()
    assert counts["totals"]["review"] == 0
    assert counts["inbox_revision"] == str(before + 1)
    assert api_client.get("/api/runs?active_only=true").json()[0]["inbox_revision"] == counts["inbox_revision"]

    discovery_leads._record_missing_pages(run_id, [url])
    assert int(api_client.get("/api/runs/latest").json()["inbox_revision"]) == before + 1


@pytest.mark.parametrize("feedback_outcome", ["query", "declined", "timeout"])
def test_search_verifies_leads_and_uses_saved_decisions_after_resume(search_stack, conn, monkeypatch, feedback_outcome):
    client, calls = search_stack
    adapt = feedback_outcome == "query"
    criteria = client.get("/api/criteria").json()
    targets = ["senior", "staff_principal"]
    assert client.put("/api/criteria", json={
        **criteria, "target_levels": targets, "employer_locations": ["CA"],
    }).status_code == 200
    run = start_search(client, conn)
    worker.process_run(run)
    assert calls["steps"][0]["brief"]["target_levels"] == targets
    first = client.get("/api/runs").json()[0]
    assert first["id"] == str(run["id"]) and first["kind"] == "search"
    assert (first["phase"], first["new_versions"], first["pending_assessments"]) == ("screening", 1, 1)
    summary = client.get("/api/runs/latest").json()
    assert summary == {
        "latest": {"created_at": first["created_at"], "finished_at": None, "phase": "screening", "source_failure_count": 0},
        "active_run_id": first["id"],
        "watching": True,
        "search_in_progress": True,
        "full_search_completed": False,
        "polling": True,
        "inbox_revision": summary["inbox_revision"],
    }
    assert int(summary["inbox_revision"]) > 0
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

    # A reclaimed run uses saved steps and never repeats searches or board verification.
    worker.process_run(stored)
    assert len(calls["searches"]) == 2 and len(calls["boards"]) == 1

    assert client.put("/api/jobs/missing/application", json={"status": "Submitted"}).status_code == 404
    assert client.put(f"/api/jobs/{job_id}/application", json={"status": "Nonsense"}).status_code == 422
    application = client.put(f"/api/jobs/{job_id}/application", json={"status": "Submitted"}).json()
    assert application["status"] == "Submitted"
    skipped, version = _feedback_job(conn, run["id"], "skipped", "ML Engineer at a German employer")
    skip = client.post(f"{skipped}/skip", json={
        "version": version, "reason": "employer-location-mismatch",
    }).json()
    conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s", (run["id"],))
    screening_runs.settle_run(conn, run["id"])

    original_decide = discovery.structured_model(config.OPENAI_MODEL, discovery.DiscoveryStep, discovery.PROMPT).invoke
    feedback_steps = []
    resumed_without_feedback = []
    alternatives = {**POSTING, "key": POSTING["key"].replace(":exact", ":platform"),
                    "url": POSTING["url"].replace("/exact", "/platform"),
                    "title": "ML Platform Engineer", "raw": {"id": "platform"}}
    guided_query = "ML infrastructure jobs at Canadian employers hiring remotely in Brazil"

    def decide(messages, **_config):
        data = json.loads(messages[-1][1])
        if len(feedback_steps) == 2 and len(resumed_without_feedback) < 2:
            assert "feedback_examples" not in data
            resumed_without_feedback.append(data)
            if len(resumed_without_feedback) == 1:
                raise InterruptedError("Stop after saving the feedback step")
        if "feedback_examples" not in data:
            return original_decide(messages)
        assert data["brief"]["target_levels"] == targets
        assert data["brief"]["employer_locations"] == ["Canada"]
        feedback_steps.append(data["feedback_examples"])
        if len(feedback_steps) == 1:
            raise InterruptedError("Stop after the first query checkpoint")
        if feedback_outcome == "timeout":
            raise APITimeoutError(request=httpx.Request("POST", "https://model.example.test"))
        ids = [f"application:{application['event_id']}", f"skip:{skip['decision_id']}"]
        queries = [discovery.DiscoveryQuery(scope="web", query=guided_query, feedback_ids=ids)] if adapt else []
        return discovery.DiscoveryStep(queries=queries, inspect=[])

    original_search = exa.search

    def search(query, **kwargs):
        if query != guided_query:
            return original_search(query, **kwargs)
        calls["searches"].append(query)
        return [{"url": alternatives["url"], "title": alternatives["title"], "highlight": alternatives["description"]}]

    def model_for_prompt(_model, _schema, prompt):
        def invoke(messages, **_config):
            assert messages[0] == ("system", prompt)
            return decide(messages)

        return SimpleNamespace(invoke=invoke)

    original_collect = discovery_leads.collect
    monkeypatch.setattr(discovery, "structured_model", model_for_prompt)
    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(discovery_leads, "collect", lambda board, **kwargs: [*original_collect(board, **kwargs), alternatives])
    monkeypatch.setattr(discovery, "_FEEDBACK_QUERY_LIMIT", 1)
    repeat = start_search(client, conn)
    with pytest.raises(InterruptedError):
        worker.process_run(repeat)
    assert client.post(f"{skipped}/restore", json={"version": version}).status_code == 200
    with pytest.raises(InterruptedError, match="Stop after saving the feedback step"):
        worker.process_run(repeat)
    steps = [row["payload"] for row in conn.execute("""SELECT payload FROM run_steps
        WHERE run_id=%s AND step_id LIKE 'agent:step:%%' ORDER BY position""", (repeat["id"],))]
    assert steps[0]["decision_examples"] == feedback_steps[0]
    assert any(step.get("feedback_exhausted") for step in steps) is (not adapt)
    worker.process_run(repeat)
    assert len(resumed_without_feedback) == 2
    for data in resumed_without_feedback:
        assert data["searches_left"] == config.DISCOVERY_MAX_SEARCHES - 1 - int(adapt)
    assert len(feedback_steps) == 2 and feedback_steps[0] == feedback_steps[1]
    assert [(row["title"], row["reason"]) for row in feedback_steps[0]] == [
        (POSTING["title"], None), ("ML Engineer at a German employer", "employer-location-mismatch"),
    ]
    assert (guided_query in calls["searches"]) == adapt
    assert len(calls["searches"]) == 4 + adapt
    if adapt:
        assert conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s AND url=%s",
                            (repeat["id"], alternatives["url"])).fetchone() == {"state": "verified"}
    tracked = conn.execute("SELECT state,job_id FROM discovery_leads WHERE run_id=%s AND query='tracked'",
                           (repeat["id"],)).fetchone()
    assert tracked == {"state": "known", "job_id": job_id}
    result = next(row for row in client.get("/api/runs").json() if row["id"] == str(repeat["id"]))
    assert (result["new_versions"], result["source_failures"]) == (int(adapt), [])
    assert client.get("/api/jobs/" + job_id).json()["status"] == "Submitted"
    listed = client.get("/api/jobs/browse", params={"status": "Submitted"}).json()
    assert job_id in {job["id"] for job in listed["jobs"]}


def test_interrupted_search_spends_its_reservation_before_resume(search_stack, conn, monkeypatch):
    client, _ = search_stack
    run = start_search(client, conn)
    query = "Data engineering work hiring in Brazil"
    decisions = []

    def decide(messages, **_config):
        decisions.append(json.loads(messages[-1][1]))
        return discovery.DiscoveryStep(queries=[discovery.DiscoveryQuery(scope="web", query=query)], inspect=[])

    def interrupt_search(*_args, **_kwargs):
        assert client.get("/api/runs").json()[0]["source_failures"] == []
        assert client.get("/api/runs/latest").json()["latest"]["source_failure_count"] == 0
        raise InterruptedError("Worker stopped during search")

    search = Mock(side_effect=interrupt_search)
    monkeypatch.setattr(discovery, "structured_model", lambda *_: SimpleNamespace(invoke=decide))
    monkeypatch.setattr(exa, "search", search)
    with pytest.raises(InterruptedError, match="Worker stopped during search"):
        worker.process_run(run)
    search.side_effect = None
    search.return_value = []
    assert client.get("/api/runs").json()[0]["source_failures"] == []

    expire_claims(conn)
    resumed = screening_runs.claim_run(conn, uuid4())
    assert resumed["id"] == run["id"]
    worker.process_run(resumed)

    search.assert_called_once()
    assert decisions[-1]["searches_left"] == decisions[0]["searches_left"] - 1
    assert decisions[-1]["previous_searches"][0]["query"] == query
    result = client.get("/api/runs").json()[0]
    assert result["phase"] == "partial"
    assert result["source_failures"][0]["category"] == "temporarily_unavailable"


def _feedback_job(conn, run_id, requisition, title):
    posting = {**POSTING, "key": POSTING["key"].replace(":exact", f":{requisition}"),
               "url": POSTING["url"].replace("/exact", f"/{requisition}"),
               "title": title, "raw": {"id": requisition}}
    version_posting(conn, posting, profile_data(conn), run_id)
    job_id = posting_id(posting)
    version = conn.execute("SELECT current_version FROM jobs WHERE id=%s", (job_id,)).fetchone()["current_version"]
    return f"/api/jobs/{job_id}", version


def test_search_filters_inapplicable_feedback_before_the_limit(search_stack, conn):
    client, calls = search_stack
    criteria = client.get("/api/criteria").json()
    assert client.put("/api/criteria", json={**criteria, "target_levels": ["senior"]}).status_code == 200
    run = start_search(client, conn)
    reasons = {
        "Restricted country": "country-restriction",
        "On-site role": "not-remote",
        "Level mismatch": "target-level-mismatch",
        "Local employer": "local-employer",
        **{f"Hybrid role {i}": "Hybrid role" for i in range(4)},
        "Private reason": "Private fixture note",
        "Duplicate": "possible-duplicate",
        "Employer mismatch without preferences": "employer-location-mismatch",
        "Pay mismatch": "below-minimum",
        "Wrong listed location": "location-error",
        "Unspecified missing skill": "missing-skills",
    }
    for i, (title, reason) in enumerate(reasons.items()):
        path, version = _feedback_job(conn, run["id"], f"reason-{i}", title)
        assert client.post(f"{path}/skip", json={"version": version, "reason": reason}).status_code == 200
    imported, _ = _feedback_job(conn, run["id"], "imported", "Imported tracker role")
    conn.execute("""UPDATE jobs SET posting=posting || '{"tracker_import":true}' WHERE title='Imported tracker role'""")
    assert client.put(f"{imported}/application", json={"status": "Submitted"}).status_code == 200

    worker.process_run(run)

    feedback = next(step["feedback_examples"] for step in calls["steps"] if "feedback_examples" in step)
    assert {item["title"]: item["reason"] for item in feedback} == {
        "Restricted country": "country-restriction", "Hybrid role 3": "not-remote",
        "Level mismatch": "target-level-mismatch", "Local employer": "local-employer",
    }
    assert conn.execute("SELECT reason FROM decision_feedback WHERE reason=%s",
                        ("Private fixture note",)).fetchone() == {"reason": "Private fixture note"}


def test_feedback_restores_the_effective_decision_after_undo(api_client, conn):
    run_id = enqueue_run(conn, "live")
    closed, version = _feedback_job(conn, run_id, "closed-application", "Closed application")
    submitted = api_client.put(f"{closed}/application", json={"status": "Submitted"}).json()["event_id"]
    assert api_client.put(f"{closed}/application", json={"status": "Rejected"}).status_code == 200
    skip = api_client.post(f"{closed}/skip", json={
        "version": version, "reason": "work-mismatch", "expected_status": "Rejected",
    }).json()["decision_id"]
    assert api_client.post(f"{closed}/undo", json={"version": version, "decision_id": skip}).status_code == 200

    skipped, version = _feedback_job(conn, run_id, "old-skip", "Skip without a current reason")
    old_skip = api_client.post(f"{skipped}/skip", json={
        "version": version, "reason": "work-mismatch",
    }).json()["decision_id"]
    assert api_client.post(f"{skipped}/undo", json={"version": version, "decision_id": old_skip}).status_code == 200
    assert api_client.put(f"{skipped}/application", json={"status": "Decided not to apply"}).status_code == 200
    restored = api_client.post(f"{skipped}/restore", json={"version": version}).json()["decision_id"]
    assert api_client.post(f"{skipped}/undo", json={
        "version": version, "decision_id": restored,
    }).status_code == 200

    feedback = discovery.search_feedback(conn, discovery._SKIP_REASON_CATEGORIES)
    assert [item["id"] for item in feedback] == [f"application:{submitted}"]


@pytest.mark.parametrize(("backlog", "backlog_step", "opening", "opening_step"), [
    ("candidate", "00", "pending", "01"),
    ("known", "01", "candidate", "00"),
], ids=["recent-board-opening", "uninspected-lead"])
def test_discovery_agent_prioritizes_actionable_leads_under_backlog(
    search_stack, monkeypatch, conn, backlog, backlog_step, opening, opening_step,
):
    client, calls = search_stack
    run = start_search(client, conn)
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda _urls, *, step: {})
    conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,state)
        SELECT %s,'https://example.test/jobs/' || number,'Backlog','','agent:step:' || %s,%s
        FROM generate_series(1, 66) AS number""", (run["id"], backlog_step, backlog))
    conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,state)
        VALUES (%s,%s,'Actionable opening','','agent:step:' || %s,%s)""",
        (run["id"], POSTING["url"], opening_step, opening))

    discovery.run_search_agent(run["id"])
    leads = calls["steps"][0]["leads"]
    assert len(leads) == 64
    assert any(lead["title"] == "Actionable opening" and lead["state"] == opening for lead in leads)


def test_preferred_inspection_debits_initial_pages_and_keeps_general_budget(search_stack, monkeypatch, conn):
    urls = [f"https://example.com/jobs/{number}" for number in range(4)]
    run_id = enqueue_run(conn, "search")
    step = {"step_id": "preferred:company", "name": "Exa", "seen": len(urls),
            "payload": {"company": "Example", "urls": urls}}
    discovery_leads.save_discovery(conn, run_id, step, [
        {"url": url, "title": "Opening", "highlight": ""} for url in urls
    ])
    assert conn.execute("SELECT seen FROM runs WHERE id=%s", (run_id,)).fetchone()["seen"] == len(urls)
    fetched = []

    def get_pages(batch, *, step):
        fetched.extend(batch)
        return {}

    monkeypatch.setattr(discovery_leads, "get_live_pages", get_pages)
    discovery_leads.verify_web_leads(run_id, inspection_limit=3, company_step_id=step["step_id"])

    saved, = conn.execute("SELECT step_id,name,seen,payload FROM run_steps WHERE run_id=%s", (run_id,)).fetchall()
    assert len(fetched) == 3
    assert saved == {**step, "payload": {**step["payload"], "inspected": 3}}
    assert discovery_leads.remaining_inspections(conn, run_id, 32) == 32
    discovery_leads.verify_web_leads(run_id)
    assert len(fetched) == 3
    assert conn.execute("SELECT count(*) AS n FROM discovery_leads WHERE run_id=%s AND state='pending'",
                        (run_id,)).fetchone()["n"] == 1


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
    assert version_posting(conn, posting, profile, run["id"])
    assert not version_posting(conn, posting, profile, run["id"])
    task, = claim_test_assessments(conn)
    assert task["attempts"] == 1
    conn.execute("UPDATE assessments SET state='error',error='boom' WHERE version=%s", (task["version"],))
    assert version_posting(conn, posting, profile, run["id"])
    retried = conn.execute("SELECT state,attempts,error FROM assessments WHERE version=%s", (task["version"],)).fetchone()
    assert retried == {"state": "queued", "attempts": 0, "error": None}
    conn.execute("DELETE FROM assessments WHERE version=%s", (task["version"],))
    conn.execute("DELETE FROM jobs WHERE id=%s", (task["job_id"],))


@pytest.mark.parametrize("watched", [False, True], ids=["unwatched", "watched"])
def test_board_counts_cancelled_screening_as_a_retry(search_stack, monkeypatch, conn, watched):
    client, calls = search_stack
    if watched:
        monkeypatch.delenv("EXA_API_KEY")
        add_source(conn, "Fixture", "ashby", "https://api.ashbyhq.com/posting-api/job-board/fixture")
        monkeypatch.setattr(worker, "collect", lambda _: [POSTING])
    first = start_search(client, conn)
    worker.process_run(first)
    assert len(calls["boards"]) == (0 if watched else 1)
    assert client.post(f"/api/runs/{first['id']}/cancel").status_code == 200

    second = start_search(client, conn)
    worker.process_run(second)
    assert len(calls["boards"]) == (0 if watched else 2)
    progress = next(run for run in client.get("/api/runs").json() if run["id"] == str(second["id"]))
    assert progress["postings"] == {"updated": 1}
    assert (progress["new_versions"], progress["pending_assessments"]) == (1, 1)


@pytest.mark.parametrize("edit_criteria", [False, True], ids=["saved-criteria", "edited-while-blocked"])
def test_search_recovers_a_web_opening_with_current_criteria(search_stack, monkeypatch, conn, edit_criteria):
    client, _ = search_stack
    url = "https://cancel-fixture.com/careers/data-engineer"
    page = ("Build data pipelines. [Apply now](/apply)", "Data Engineer | Cancel Fixture")
    monkeypatch.setattr(discovery_leads, "get_live_pages", employer_pages({url: page}))
    first_run = verify_discovery_leads(conn, url)
    original = conn.execute("SELECT version FROM assessments WHERE run_id=%s", (first_run,)).fetchone()
    assert client.post(f"/api/runs/{first_run}/cancel").status_code == 200

    monkeypatch.setattr(exa, "search", lambda *_args, **_kwargs: [])
    minimum = 90000
    if edit_criteria:
        employer = {"name": "Cancel Fixture"}
        assert client.put("/api/companies/block", json={**employer, "blocked": True}).status_code == 200
        minimum = 120000
        criteria = {"residence": "BR", "salary_minimum": minimum, "skills": ["Build production AI systems"]}
        assert client.put("/api/criteria", json=criteria).status_code == 200
        worker.process_run(start_search(client, conn))
        assert not claim_test_assessments(conn)
        assert client.put("/api/companies/block", json={**employer, "blocked": False}).status_code == 200

    second = start_search(client, conn)
    worker.process_run(second)

    progress = next(run for run in client.get("/api/runs").json() if run["id"] == str(second["id"]))
    assert (progress["phase"], progress["new_versions"], progress["pending_assessments"]) == ("screening", 1, 1)
    task, = claim_test_assessments(conn)
    assert task["run_id"] == second["id"]
    assert task["input"]["profile"]["criteria"]["salary_minimum"] == minimum
    assert (task["version"] != original["version"]) == edit_criteria


def test_discovery_paths_share_one_read_per_board(search_stack, configure_preferred, monkeypatch, conn):
    client, calls = search_stack
    configure_preferred(["Fixture"])
    closed_url = "https://jobs.ashbyhq.com/fixture/closed"
    closed = dict(POSTING, url=closed_url, key="ashby:api.ashbyhq.com:fixture:closed", raw={"id": "closed"})
    with monkeypatch.context() as seed:
        seed.setattr(discovery_leads, "collect", lambda _: [closed])
        original = verify_discovery_leads(conn, closed_url)
    conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"strong"}' WHERE run_id=%s""",
                 (original,))
    screening_runs.settle_run(conn, original)
    conn.execute("UPDATE job_sources SET last_seen_at=now()-interval '8 days'")
    assert client.get("/api/jobs/browse", params={"queue": "review"}).json()["jobs"]

    board_leads = [dict(LEADS[0], url=closed_url), *LEADS[1:]] + [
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
    monkeypatch.setattr(exa, "search", lambda query, **_: LEADS[:1] if '"Fixture"' in query else [
        *board_leads, *web_leads])
    linked = "https://jobs.ashbyhq.com/fixture/linked"
    page = web_postings.LivePage(web_leads[0]["url"], f"[Open role]({linked})", "Careers")
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls, *, step: {page.url: page} if page.url in urls else {})
    findings = web_postings.Openings(openings=[], follow=[web_postings.PageLink(page=0, link=0)])
    monkeypatch.setattr(web_postings, "structured_model", lambda *_a: Mock(invoke=Mock(return_value=findings)))
    run = start_search(client, conn)
    worker.process_run(run)

    states = {row["url"]: row["state"] for row in conn.execute(
        "SELECT url,state FROM discovery_leads WHERE run_id=%s", (run["id"],))}
    assert states[hn_url] == states[linked] == "not_listed"
    assert states[POSTING["url"]] == "verified"
    assert all(states[lead["url"]] == "not_listed" for lead in board_leads)
    assert sorted(states[lead["url"]] for lead in web_leads) == ["candidate", "candidate", "unverified"]
    assert not client.get("/api/jobs/browse", params={"queue": "review"}).json()["jobs"]
    assert calls["boards"] == ["https://api.ashbyhq.com/posting-api/job-board/fixture"]


def test_automatic_board_verification_resumes_from_pending_leads(search_stack, monkeypatch, conn):
    client, calls = search_stack
    collect = discovery_leads.collect
    monkeypatch.setattr(discovery_leads, "collect", lambda _board: _raise(RuntimeError("Worker interrupted")))
    run = start_search(client, conn)
    with pytest.raises(RuntimeError, match="Worker interrupted"):
        worker.process_run(run)

    saved = conn.execute("SELECT * FROM runs WHERE id=%s", (run["id"],)).fetchone()
    assert conn.execute("SELECT 1 FROM run_steps WHERE run_id=%s AND step_id='agent:done'", (run["id"],)).fetchone()
    assert conn.execute("SELECT count(*) AS count FROM discovery_leads WHERE run_id=%s AND state='pending'",
                        (run["id"],)).fetchone()["count"] == len(LEADS)
    monkeypatch.setattr(discovery_leads, "collect", collect)
    worker.process_run(saved)
    assert len(calls["searches"]) == 2
    assert calls["boards"] == ["https://api.ashbyhq.com/posting-api/job-board/fixture"]
    assert conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (run["id"], POSTING["url"])).fetchone()["state"] == "verified"


def test_discovery_checkpoints_concurrent_searches_and_keeps_partial_results(search_stack, monkeypatch, conn):
    from threading import Barrier

    client, _ = search_stack
    run = start_search(client, conn)
    barrier = Barrier(2, timeout=5)
    calls = []
    for index in range(8):
        screening_runs.save_run_step(conn, run["id"], f"agent:step:{index:02}", "Discovery agent",
                                       payload={"searches": [{"query": f"Previous search {index}", "domains": [], "seen": 0}]})

    def search(query, *, open_web, **_):
        calls.append((query, open_web))
        barrier.wait()
        if open_web:
            raise exa_client.ExaError("Exa search timed out")
        return LEADS

    model = Mock()
    decide = model.invoke
    decide.side_effect = [
        discovery.DiscoveryStep(queries=[
            discovery.DiscoveryQuery(scope="boards", query="Remote data platform roles"),
            discovery.DiscoveryQuery(scope="web", query="Remote data infrastructure roles"),
        ], inspect=[]),
        RuntimeError("Worker interrupted"),
        discovery.DiscoveryStep(queries=[], inspect=[]),
    ]
    monkeypatch.setattr(discovery, "structured_model", lambda *_a, **_k: model)
    monkeypatch.setattr(exa, "search", search)
    with pytest.raises(RuntimeError, match="Worker interrupted"):
        worker.process_run(run)

    saved = conn.execute("SELECT * FROM runs WHERE id=%s", (run["id"],)).fetchone()
    assert sorted(calls) == [("Remote data infrastructure roles", True), ("Remote data platform roles", False)]
    assert conn.execute("SELECT count(*) AS n FROM discovery_leads WHERE run_id=%s",
                        (run["id"],)).fetchone()["n"] == 2

    worker.process_run(saved)
    assert decide.call_count == 3
    assert len(calls) == 2
    data = json.loads(decide.call_args.args[0][-1][1])
    assert data["searches_left"] == 14
    assert [(s["query"], s["seen"], s["error"]) for s in data["previous_searches"][-2:]] == [
        ("Remote data platform roles", 2, None),
        ("Remote data infrastructure roles", 0, "Exa search timed out"),
    ]


def test_search_saves_an_opening_with_careers_links_and_no_company_profile(search_stack, monkeypatch, conn):
    client, _ = search_stack

    home = "https://tulipsoftware.com/"
    index = "https://tulipsoftware.com/careers"
    url = "https://jobs.tuliphiring.com/careers/engineer"
    copy = "https://job-reposts.com/careers/engineer"
    alias = "https://tulipsoftware.com/careers/opening?id=42"
    body = "Data Engineer at Tulip Software. Build and operate AI data pipelines."
    pages = {
        home: ("Tulip Software builds observability products. [Careers](/careers)", "Tulip Software"),
        index: (f"Browse our openings. [Data Engineer]({alias})", "Tulip Software Careers"),
        copy: (f"{body} [Original posting]({alias}&utm_source=repost)", "Data Engineer | Tulip Software"),
        url: (f"# Data Engineer\n{body}", "Careers | Tulip Software"),
    }
    observed_queries = []

    def search(query, *, open_web, **kwargs):
        observed_queries.append(query)
        if open_web:
            return [{"url": u, "title": pages[u][1], "highlight": ""} for u in (index, copy)]
        return LEADS[:1]

    def decide(messages, **_config):
        data = json.loads(messages[-1][1])
        assert "preferred_employers" not in data["brief"]
        queries = [] if data["previous_searches"] else [
            discovery.DiscoveryQuery(scope="web", query="AI data pipelines remote Brazil"),
            discovery.DiscoveryQuery(scope="boards", query="production AI systems remote Brazil"),
        ]
        return discovery.DiscoveryStep(queries=queries, inspect=[
            row["id"] for row in data["leads"] if row["state"] == "candidate"
        ][:4])

    def read_pages(messages, **_config):
        seen = json.loads(messages[-1][1])["pages"]
        ids = {page["url"]: i for i, page in enumerate(seen)}
        candidates = [p for p in (copy, url) if p in ids]
        path = [{"page": ids[home], "link": 0}, {"page": ids[index], "link": 0}] if home in ids and index in ids else []
        return web_postings.Openings.model_validate({
            "follow": [{"page": ids[p], "link": 0} for p in (index, copy) if p in ids],
            "openings": [
                {"page": ids[p], "title": "Data Engineer", "employer": "Tulip Software",
                 "duty": "Build and operate AI data pipelines", "apply": None, "application_link": None,
                 "location": None, "publisher_quote": "Tulip Software builds observability products.",
                 "career_path": path}
                for p in candidates
            ],
        })

    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(exa, "post", lambda *_, step: {"results": []})
    def fetch(urls, *, step):
        return {u: web_postings.PageRedirect(url) if u == alias else web_postings.LivePage(u, *pages[u])
                for u in urls if u == alias or u in pages}

    monkeypatch.setattr(discovery_leads, "get_live_pages", fetch)
    monkeypatch.setattr(discovery, "structured_model", lambda *_a, **_k:
                        SimpleNamespace(invoke=decide))
    monkeypatch.setattr(web_postings, "structured_model", lambda *_a: SimpleNamespace(invoke=read_pages))
    run = start_search(client, conn)
    worker.process_run(run)

    assert "AI data pipelines remote Brazil" in observed_queries
    leads = {r["url"]: r for r in conn.execute("SELECT * FROM discovery_leads WHERE run_id=%s", (run["id"],))}
    assert leads[url]["state"] == "verified"
    assert leads[index]["state"] == "resolved" and leads[index]["job_id"] is None
    assert leads[copy]["state"] == "unverified" and leads[copy]["job_id"] is None
    assert alias not in leads
    assert leads[POSTING["url"]]["state"] == "verified"
    assert conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 2
    web = conn.execute("SELECT posting FROM jobs WHERE url=%s", (url,)).fetchone()["posting"]
    assert web["raw"]["publisher"]["homepage"] == home
    assert [link["url"] for link in web["raw"]["publisher"]["links"]] == [index, alias]
    assert web["raw"]["redirects"] == [alias]
    monkeypatch.setattr(description_facts, "extract", lambda _posting, _step: (PostingFacts(), {}))
    assessment = graph.build_graph()
    while tasks := claim_test_assessments(conn):
        for task in tasks:
            worker.assess(task, assessment)
    inbox = client.get("/api/jobs/browse", params={"queue": "review", "eligibility": "unknown", "pay": "undisclosed"}).json()
    jobs = {job["url"]: job for job in inbox["jobs"]}
    assert jobs[url]["application_url"] is None
    assert not jobs[url]["screened_out"]


def test_exa_split_verifies_readable_pages_beside_an_oversized_page(search_stack, monkeypatch, conn):
    client, _ = search_stack
    jobs = "https://contentsfixture.com/jobs/"
    job, oversized = jobs + "engineer", jobs + "other"
    pages = employer_pages({job: ("ContentsFixture. Build pipelines.", "Data Engineer | ContentsFixture")})
    monkeypatch.setattr(exa, "search", lambda *_a, **_k: [{"url": url, "title": "Engineer", "highlight": ""} for url in (job, oversized)])

    def contents(urls, *, step):
        if oversized in urls:
            raise exa_client.ContentsResponseTooLarge("Oversized response")
        return pages(urls, step=step)

    monkeypatch.setattr(discovery_leads, "get_live_pages", contents)
    run_id = client.post("/api/runs", json={"kind": "search"}).json()["id"]
    assert process_next(None)
    states = {row["url"]: row["state"] for row in conn.execute(
        "SELECT url,state FROM discovery_leads WHERE run_id=%s", (run_id,))}
    assert states == {job: "verified", oversized: "unverified"}


@pytest.mark.parametrize(("limit", "state"), [("cancelled", "cancelled"), ("deadline", "partial")])
def test_exa_split_rechecks_run_limits(search_stack, monkeypatch, conn, limit, state):
    client, _ = search_stack
    web = [{"url": f"https://contentsfixture.com/jobs/{i}", "title": "Engineer", "highlight": ""} for i in range(2)]
    monkeypatch.setattr(exa, "search", lambda *_a, **_k: web)
    run_id = client.post("/api/runs", json={"kind": "search"}).json()["id"]
    clock = Mock(return_value=0)
    for module in (discovery, discovery_leads):
        monkeypatch.setattr(module, "monotonic", clock)

    def oversized(_urls, *, step):
        if limit == "cancelled":
            assert client.post(f"/api/runs/{run_id}/cancel").json() == {"cancelled": True}
        clock.return_value = config.DISCOVERY_MAX_SECONDS
        raise exa_client.ContentsResponseTooLarge("Oversized response")

    contents = Mock(side_effect=oversized)
    monkeypatch.setattr(discovery_leads, "get_live_pages", contents)
    assert process_next(None)
    assert contents.call_count == 1
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (run_id,)).fetchone()["state"] == state


def test_fresh_careers_evidence_can_verify_a_previously_unverified_lead(search_stack, monkeypatch, conn):
    home = "https://retryfixture.com/"
    index, url = home + "careers/", home + "jobs/123"
    pages = {
        home: web_postings.LivePage(home, "RetryFixture develops software.", "RetryFixture"),
        index: web_postings.LivePage(index, f"[Open job]({url})", "Careers | RetryFixture"),
        url: web_postings.LivePage(url, "RetryFixture. Build pipelines.", "Data Engineer | RetryFixture"),
    }
    reader = web_postings.structured_model(config.OPENAI_MODEL, web_postings.Openings, web_postings._PAGE_PROMPT)

    def follow_index(messages, **_config):
        found = reader.invoke(messages)
        observed = json.loads(messages[-1][1])["pages"]
        found.follow = [web_postings.PageLink(page=i, link=0)
                        for i, page in enumerate(observed) if page["url"] == index]
        return found

    monkeypatch.setattr(web_postings, "structured_model", lambda *_a: SimpleNamespace(invoke=follow_index))
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls, *, step: {u: pages[u] for u in urls})
    run_id = queue_discovery_leads(conn, url, index)
    discovery_leads.verify_web_leads(run_id, urls=[url])
    assert conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (run_id, url)).fetchone()["state"] == "unverified"

    discovery_leads.verify_web_leads(run_id, urls=[index])
    saved = conn.execute("SELECT id FROM jobs WHERE url=%s", (url,)).fetchone()
    assert saved
    assert conn.execute("SELECT state,job_id FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (run_id, url)).fetchone() == {"state": "verified", "job_id": saved["id"]}


@pytest.mark.parametrize("failure", ["fetch", "reader"])
def test_failed_follow_up_records_partial_crawl_and_keeps_verified_opening(search_stack, monkeypatch, conn, failure):
    url = "https://followfixture.com/jobs/engineer"
    follow = "https://followfixture.com/careers"
    page = (f"# Data Engineer\nCompany: FollowFixture\nBuild pipelines.\n[More openings](/careers)\n"
            f"[ATS opening]({POSTING['url']})",
            "Data Engineer | FollowFixture")
    fetch = employer_pages({url: page})
    reader = web_postings.structured_model(config.OPENAI_MODEL, web_postings.Openings, web_postings._PAGE_PROMPT)

    def follow_index(messages, **_config):
        if any(page["url"] == follow for page in json.loads(messages[-1][1])["pages"]):
            raise APITimeoutError(request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))
        found = reader.invoke(messages)
        found.follow = [web_postings.PageLink(page=0, link=index) for index in (0, 1)]
        return found

    def read(urls, *, step):
        if follow in urls:
            if failure == "fetch":
                raise exa_client.ContentsError("Exa returned HTTP 429.", stop=True)
            return {follow: web_postings.LivePage(follow, "Other openings", "Careers")}
        return fetch(urls, step=step)

    monkeypatch.setattr(web_postings, "structured_model", lambda *_a: SimpleNamespace(invoke=follow_index))
    monkeypatch.setattr(discovery_leads, "get_live_pages", read)
    run_id = verify_discovery_leads(conn, url)
    states = {row["url"]: row["state"] for row in conn.execute(
        "SELECT url,state FROM discovery_leads WHERE run_id=%s", (run_id,))}
    assert states == {url: "verified", POSTING["url"]: "verified"}
    crawl = conn.execute("SELECT state,error FROM run_steps WHERE run_id=%s AND step_id='agent:pages'",
                         (run_id,)).fetchone()
    error = "Exa returned HTTP 429." if failure == "fetch" else "Request timed out."
    assert (crawl["state"], crawl["error"]) == ("partial", error)


def test_selected_pages_take_priority_over_follow_up_links(search_stack, monkeypatch, conn):
    urls = [f"https://example.test/jobs/{i}" for i in range(30)]
    read = []

    def get_pages(targets, *, step):
        read.extend(targets)
        return {url: web_postings.LivePage(url, "Fixture", "Fixture") for url in targets}

    def follow_links(pages, *, fetch, **_):
        fetch([f"{url}/details/{index}" for url in pages for index in (1, 2)])
        return web_postings.WebFindings()

    monkeypatch.setattr(discovery_leads, "get_live_pages", get_pages)
    monkeypatch.setattr(discovery_leads, "verify_pages", follow_links)
    run_id = queue_discovery_leads(conn, *urls)

    discovery_leads.verify_web_leads(run_id, urls=urls, inspection_limit=len(urls))

    assert sorted(read) == sorted(urls)
    assert discovery_leads.remaining_inspections(conn, run_id, len(urls)) == 0
    assert not conn.execute("SELECT 1 FROM discovery_leads WHERE run_id=%s AND state='pending'", (run_id,)).fetchone()


def test_search_queries_an_employer_site_discovered_in_the_broad_pass(search_stack, monkeypatch, conn):
    client, _ = search_stack
    home = "https://northshoredata.com/"
    index = home + "careers/"
    posting = "https://northshoredata.com/openings/120"
    calls = []

    def search(query, *, open_web, site=None, **kwargs):
        calls.append((query, site))
        if site == "northshoredata.com":
            return [{"url": posting, "title": "Data Engineer", "highlight": "Build production AI pipelines"}]
        assert open_web
        return [*LEADS[:1], {"url": index, "title": "Northshore Data Careers", "highlight": ""}]

    def decide(messages, **_config):
        data = json.loads(messages[-1][1])
        assert "preferred_employers" not in data["brief"]
        leads = {row["url"]: row for row in data["leads"]}
        if not data["previous_searches"]:
            return discovery.DiscoveryStep(queries=[discovery.DiscoveryQuery(scope="web", query="AI infrastructure in Brazil")],
                                           inspect=[])
        if posting not in leads:
            return discovery.DiscoveryStep.model_validate({"queries": [
                {"scope": "site", "site_lead": leads[index]["id"], "query": "Data Engineer production AI pipelines"},
            ], "inspect": []})
        assert data["searches_left"] == 0
        assert data["previous_searches"][-1]["scope"] == "site"
        assert data["previous_searches"][-1]["site"] == "northshoredata.com"
        return discovery.DiscoveryStep(queries=[], inspect=[leads[posting]["id"]] if leads[posting]["state"] == "candidate" else [])

    monkeypatch.setattr(discovery, "DISCOVERY_MAX_SEARCHES", 2)
    monkeypatch.setattr(discovery, "structured_model", lambda *_a, **_kw: SimpleNamespace(invoke=decide))
    monkeypatch.setattr(exa, "search", search)
    pages = {
        home: web_postings.LivePage(home, "Northshore Data builds software.", "Northshore Data"),
        index: web_postings.LivePage(index, f"[Data Engineer]({posting})", "Careers | Northshore Data"),
        posting: web_postings.LivePage(posting, "Northshore Data. Build production AI pipelines.", "Data Engineer | Northshore Data"),
    }
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls, *, step: {url: pages[url] for url in urls})

    run = start_search(client, conn)
    worker.process_run(run)
    assert calls == [("AI infrastructure in Brazil", None), ("Data Engineer production AI pipelines", "northshoredata.com")]
    leads = {row["url"]: row for row in conn.execute("SELECT url,state,job_id FROM discovery_leads WHERE run_id=%s", (run["id"],))}
    assert leads[index]["job_id"] is None
    assert leads[posting]["state"] == leads[POSTING["url"]]["state"] == "verified"
    assert leads[posting]["job_id"]


@pytest.mark.parametrize("stop_at", ["search", "contents", "split"])
def test_exa_stop_skips_remaining_web_requests_and_still_checks_boards(search_stack, monkeypatch, stop_at, conn):
    from urllib.error import HTTPError

    client, calls = search_stack
    web = [{'url': f'https://acme.com/jobs/{i}', 'title': 'Engineer', 'highlight': ''} for i in range(11)]
    rate_limit = HTTPError('https://api.exa.ai/contents', 429, 'Too Many Requests', None, None)

    def search(query, **kwargs):
        if stop_at == "search" and query.endswith("two"):
            raise exa_client.ExaError('Rate limited', stop=True) from rate_limit
        return [*web, *LEADS]

    contents_calls = []
    def contents(urls, *, step):
        contents_calls.append(urls)
        if stop_at == "split" and len(contents_calls) == 1:
            raise exa_client.ContentsResponseTooLarge("Oversized response")
        if stop_at == "split" and len(contents_calls) == 2:
            return dict.fromkeys(urls)
        raise exa_client.ContentsError('Rate limited', stop=True) from rate_limit

    monkeypatch.setattr(exa, 'search', search)
    monkeypatch.setattr(discovery_leads, 'get_live_pages', contents)
    run = start_search(client, conn)
    worker.process_run(run)
    assert len(contents_calls) == {"search": 0, "contents": 1, "split": 3}[stop_at]
    assert calls["boards"] == ["https://api.ashbyhq.com/posting-api/job-board/fixture"]
    states = conn.execute("SELECT url,state,error,failure_category FROM discovery_leads WHERE run_id=%s AND board IS NULL",
                          (run['id'],)).fetchall()
    assert {row["url"] for row in states if row["state"] == "not_listed"} == (
        set(contents_calls[1]) if stop_at == "split" else set())
    failed = [row for row in states if row["state"] not in ("candidate", "not_listed")]
    assert len(states) == 11 and failed
    assert all((row["state"], row["error"], row["failure_category"]) == ("board_unavailable", "Rate limited", "rate_limited")
               for row in failed)


def test_board_rechecks_limit_the_batch_and_rotate_after_failed_reads(search_stack, monkeypatch, conn):
    client, _ = search_stack
    postings = [{**POSTING, "url": f"{POSTING['url']}-{i:02}", "key": f"{POSTING['key']}-{i:02}",
                 "title": f"AI Engineer {i}",
                 "raw": {"id": f"exact-{i:02}"}} for i in range(12)]
    monkeypatch.setattr(discovery_leads, "collect", lambda _: postings)
    original = verify_discovery_leads(conn, *(posting["url"] for posting in postings))
    conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s", (original,))
    screening_runs.settle_run(conn, original)
    fresh = digest(postings[-1]["key"])[:24]
    conn.execute("UPDATE job_sources SET last_seen_at=now()-interval '8 days' WHERE job_id<>%s", (fresh,))

    monkeypatch.delenv("EXA_API_KEY")
    monkeypatch.setattr(discovery_leads, "collect", lambda _: _raise(OSError("Board unavailable")))
    first = start_search(client, conn)
    worker.process_run(first)
    worker.process_run(first)  # Reloading a finished batch must not add more rechecks to the same run.
    second = start_search(client, conn)
    worker.process_run(second)

    for run, batch in [(first, postings[:10]), (second, postings[10:11])]:
        rows = conn.execute("SELECT url,state FROM discovery_leads WHERE run_id=%s", (run["id"],)).fetchall()
        assert {row["url"]: row["state"] for row in rows} == dict.fromkeys((p["url"] for p in batch), "board_unavailable")
    assert conn.execute("SELECT count(*) AS count FROM job_sources WHERE on_board").fetchone()["count"] == len(postings)


def test_search_rechecks_each_unwatched_source_after_an_opening_moves(search_stack, monkeypatch, conn):
    client, _ = search_stack
    posting = {**POSTING, "application_url": "https://fixture.example/apply/engineer"}
    moved_url = "https://jobs.ashbyhq.com/moved-fixture/new"
    moved = {**posting, "key": "ashby:api.ashbyhq.com:moved-fixture:new",
             "url": "https://fixture.example/careers/engineer", "raw": {"id": "new"}}
    for lead, listed in [(POSTING["url"], posting), (moved_url, moved)]:
        monkeypatch.setattr(discovery_leads, "collect", lambda _, listed=listed: [listed])
        original = verify_discovery_leads(conn, lead)
        conn.execute("UPDATE assessments SET state='complete'")
        screening_runs.settle_run(conn, original)
    assert conn.execute("SELECT url FROM jobs").fetchall() == [{"url": moved["url"]}]
    conn.execute("UPDATE job_sources SET last_seen_at=now()-interval '8 days'")

    monkeypatch.delenv("EXA_API_KEY")
    monkeypatch.setattr(discovery_leads, "collect", lambda _: [])
    run = start_search(client, conn)
    worker.process_run(run)

    rows = conn.execute("SELECT url,state FROM discovery_leads WHERE run_id=%s", (run["id"],)).fetchall()
    assert {row["url"]: row["state"] for row in rows} == dict.fromkeys([POSTING["url"], moved_url], "not_listed")
    assert not conn.execute("SELECT 1 FROM job_sources WHERE on_board").fetchone()


def test_web_rechecks_prioritize_oldest_attempt_over_url_order(search_stack, monkeypatch, conn):
    client, calls = search_stack
    earlier = "https://fairnessfixture.com/jobs/z"
    later = [f"https://fairnessfixture.com/jobs/a{i}" for i in range(10)]
    page = ("# Data Engineer\nCompany: FairnessFixture\nLocation: Remote, Brazil\n"
            "## Responsibilities\nBuild pipelines.\n[Apply now](/apply)", "Data Engineer | FairnessFixture")
    monkeypatch.setattr(discovery_leads, "get_live_pages", employer_pages(dict.fromkeys([earlier, *later], page)))
    older_run = verify_discovery_leads(conn, earlier)
    newer_run = verify_discovery_leads(conn, *later)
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
    assert calls["steps"][0]["inspections_left"] == config.DISCOVERY_MAX_INSPECTIONS - 1


def test_search_closes_a_merged_application_after_its_employer_page_disappears(search_stack, monkeypatch, conn):
    client, _ = search_stack
    applied, copy = [
        {**POSTING, "key": f"ashby:api.ashbyhq.com:{board}:exact", "url": f"https://jobs.ashbyhq.com/{board}/exact"}
        for board in ("primary", "secondary")
    ]
    listings = {"primary": [applied], "secondary": [copy]}
    monkeypatch.setattr(discovery_leads, "collect", lambda board: listings.get(board["url"].rsplit("/", 1)[-1], []))
    verify_discovery_leads(conn, applied["url"], copy["url"])
    path = f"/api/jobs/{posting_id(applied)}"
    event_id = client.patch(f"{path}/application", json={"status": "Submitted"}).json()["event_id"]

    web_url = "https://fixture-employer.com/jobs/engineer"
    alternate_url = f"{web_url}/listing"
    page = f"Fixture. Build production pipelines. [Apply now]({copy['url']})", "AI Engineer | Fixture"
    read_open = employer_pages({web_url: page, alternate_url: page})
    monkeypatch.setattr(discovery_leads, "get_live_pages", read_open)
    verify_discovery_leads(conn, web_url, alternate_url)
    listings["secondary"] = [{**copy, "application_url": applied["url"]}]
    verify_discovery_leads(conn, copy["url"])
    assert client.get(f"/api/jobs/{posting_id(copy)}").status_code == 404
    assert conn.execute("SELECT job_id FROM discovery_leads WHERE url=%s", (web_url,)).fetchone() == {
        "job_id": posting_id(applied),
    }

    def read_after_closure(urls, *, step):
        pages = read_open(urls, step=step)
        if web_url in urls:
            pages[web_url] = None
        return pages

    listings.clear()
    monkeypatch.setattr(exa, "search", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(discovery_leads, "get_live_pages", read_after_closure)
    conn.execute("UPDATE runs SET created_at=now()-interval '9 days'")
    first = start_search(client, conn)
    worker.process_run(first)
    assert {row["url"]: row["state"] for row in conn.execute(
        "SELECT url,state FROM discovery_leads WHERE run_id=%s AND query='Open web recheck'", (first["id"],),
    )} == {web_url: "not_listed", alternate_url: "known"}
    assert client.get(path).json()["posting_status"] is None

    recent = start_search(client, conn)
    worker.process_run(recent)
    assert not conn.execute("SELECT 1 FROM discovery_leads WHERE run_id=%s AND query='Open web recheck'",
                            (recent["id"],)).fetchone()

    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls, *, step: dict.fromkeys(urls))
    conn.execute("UPDATE runs SET created_at=now()-interval '8 days' WHERE id=%s", (first["id"],))
    final = start_search(client, conn)
    worker.process_run(final)
    assert [row["url"] for row in conn.execute(
        "SELECT url FROM discovery_leads WHERE run_id=%s AND query='Open web recheck'", (final["id"],),
    )] == [alternate_url]
    detail = client.get(path).json()
    assert (detail["posting_status"], detail["application_event_id"]) == ("Closed", event_id)


def test_workable_discovery_keeps_the_verified_employer_opening(search_stack, monkeypatch, conn):
    from rolewatch.collector import collect

    client, _ = search_stack
    shortcode = "27254F1D50"
    page_url = "https://fixture.com/careers/engineer"
    shortlink = f"https://apply.workable.com/j/{shortcode}"
    monkeypatch.setattr(source_http, "fetch_json", lambda *_a, **_k: {
        "jobs": [{"shortcode": shortcode, "title": "Data Engineer", "url": shortlink}],
    })

    def verify_page(apply_url):
        page = (f"Fixture. Build pipelines. [Apply now]({apply_url})", "Data Engineer | Fixture")
        monkeypatch.setattr(discovery_leads, "get_live_pages", employer_pages({page_url: page}))
        run_id = verify_discovery_leads(conn, page_url)
        return conn.execute("SELECT job_id,state FROM discovery_leads WHERE run_id=%s AND url=%s",
                            (run_id, page_url)).fetchone()

    apply_url = shortlink + "/apply/?utm_source=newsletter"
    original = verify_page(apply_url)
    job_id = original["job_id"]
    assert original["state"] == "verified" and job_id
    add_source(conn, "Fixture", "workable", "https://apply.workable.com/api/v1/widget/accounts/fixture")
    with monkeypatch.context() as patch:
        patch.delenv("EXA_API_KEY")
        patch.setattr(worker, "collect", collect)
        worker.process_run(start_search(client, conn))
    assert conn.execute("SELECT id,url FROM jobs").fetchall() == [{"id": job_id, "url": shortlink}]
    assert verify_page(apply_url) == original

    assert client.put(f"/api/jobs/{job_id}/application", json={"status": "Submitted"}).status_code == 200
    assert verify_page(apply_url) == {"job_id": job_id, "state": "known"}
    assert verify_page(shortlink + "1/apply/") == {"job_id": None, "state": "unverified"}
    assert conn.execute("SELECT job_id,status FROM application_events").fetchall() == [
        {"job_id": job_id, "status": "Submitted"},
    ]


def test_discovery_reverifies_a_reopened_employer_page(search_stack, monkeypatch, conn):
    client, _ = search_stack
    url = "https://reopenfixture.com/jobs/engineer"
    page = ("# Data Engineer\nCompany: ReopenFixture\nLocation: Remote, Brazil\n"
            "## Responsibilities\nBuild pipelines.\n[Apply now](/apply)", "Data Engineer | ReopenFixture")
    monkeypatch.setattr(discovery_leads, "get_live_pages", employer_pages({url: page}))
    original = verify_discovery_leads(conn, url)
    job_id = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s", (original,)).fetchone()["job_id"]
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda _urls, *, step: _raise(exa_client.ContentsError("Temporary fetch failure")))
    failed = verify_discovery_leads(conn, url)
    assert conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s", (failed,)).fetchone()["state"] == "board_unavailable"
    assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job_id,)).fetchone()["on_board"]

    # A confirmed HTTP absence survives a failed model call for another page.
    other = "https://reopenfixture.com/jobs/other"
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda _urls, *, step: {url: None, other: web_postings.LivePage(other, *page)})
    with monkeypatch.context() as patch:
        request = httpx.Request("POST", "https://api.openai.com/v1/responses")
        patch.setattr(web_postings, "invoke_openai", lambda *_args, **_kwargs: _raise(APIConnectionError(request=request)))
        failed_read = verify_discovery_leads(conn, url, other)
    states = {row["url"]: row["state"] for row in conn.execute(
        "SELECT url,state FROM discovery_leads WHERE run_id=%s", (failed_read,))}
    assert states == {url: "not_listed", other: "board_unavailable"}
    assert not conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job_id,)).fetchone()["on_board"]

    lead = {"url": url, "title": "Data Engineer", "highlight": "Updated posting"}
    monkeypatch.setattr(exa, "search", lambda *_a, **_k: [lead])
    updated = (page[0].replace("Build pipelines.", "Build and operate warehouse pipelines."), page[1])
    monkeypatch.setattr(discovery_leads, "get_live_pages", employer_pages({url: updated}))
    run = start_search(client, conn)
    worker.process_run(run)
    assert conn.execute("SELECT state,job_id FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (run["id"], url)).fetchone() == {"state": "verified", "job_id": job_id}
    assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job_id,)).fetchone()["on_board"]
    assert conn.execute("SELECT count(*) AS n FROM assessments WHERE job_id=%s", (job_id,)).fetchone()["n"] == 2

    canonical = "https://reopenfixture.com/jobs/123"
    fetch = employer_pages({canonical: updated})

    def moved(urls, *, step):
        pages = fetch(urls, step=step)
        if url in urls:
            pages[url] = web_postings.LivePage(canonical, *updated)
        return pages

    monkeypatch.setattr(discovery_leads, "get_live_pages", moved)
    moved_run = verify_discovery_leads(conn, url)
    assert conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (moved_run, canonical)).fetchone()["job_id"] == job_id
    assert conn.execute("SELECT url FROM jobs WHERE id=%s", (job_id,)).fetchone()["url"] == canonical

    closed = web_postings.LivePage(canonical, "This position is closed.", page[1])
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls, *, step: {url: closed} if url in urls else {})
    verify_discovery_leads(conn, url)
    assert not conn.execute("SELECT 1 FROM job_sources WHERE job_id=%s AND on_board", (job_id,)).fetchone()


def test_weekly_recheck_retires_opening_after_redirect_to_closed_canonical_page(search_stack, monkeypatch, conn):
    client, _ = search_stack
    url = "https://closefixture.com/jobs/engineer"
    page = ("# Data Engineer\nCompany: CloseFixture\nBuild pipelines.", "Data Engineer | CloseFixture")
    monkeypatch.setattr(discovery_leads, "get_live_pages", employer_pages({url: page}))
    original = verify_discovery_leads(conn, url)
    job_id = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s", (original,)).fetchone()["job_id"]
    assert job_id
    conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s", (original,))
    screening_runs.settle_run(conn, original)
    conn.execute("UPDATE runs SET created_at=now()-interval '8 days' WHERE id=%s", (original,))

    closed = web_postings.LivePage("https://closefixture.com/jobs/42", "This position is closed.", page[1])
    monkeypatch.setattr(exa, "search", lambda *args, **kwargs: [])
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls, *, step: {url: closed} if url in urls else {})
    run = start_search(client, conn)
    worker.process_run(run)
    lead = conn.execute("SELECT query,state FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (run["id"], url)).fetchone()
    assert lead == {"query": "Open web recheck", "state": "not_listed"}
    assert not conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job_id,)).fetchone()["on_board"]


@pytest.mark.parametrize("ats", [False, True], ids=["custom", "ats"])
def test_verified_redirect_preserves_tracked_opening_when_title_changes(search_stack, monkeypatch, conn, ats):
    client, _ = search_stack
    url = "https://movefixture.com/jobs/engineer"
    page = ("# Data Engineer\nCompany: MoveFixture\nBuild pipelines.", "Data Engineer | MoveFixture")
    monkeypatch.setattr(discovery_leads, "get_live_pages", employer_pages({url: page}))
    original = verify_discovery_leads(conn, url)
    job_id = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s", (original,)).fetchone()["job_id"]
    assert client.put(f"/api/jobs/{job_id}/application", json={"status": "Submitted"}).status_code == 200

    intermediate = "https://hiring.movefixture.com/jobs/engineer"
    canonical = POSTING["url"] if ats else "https://movefixturecareers.com/jobs/42"
    home = "https://movefixture.com/" if ats else "https://movefixturecareers.com/"
    title = "Senior Data Engineer"
    updated = (page[0].replace("Data Engineer", title), f"{title} | MoveFixture")
    pages = {
        url: web_postings.PageRedirect(intermediate),
        intermediate: web_postings.PageRedirect(canonical),
        canonical: web_postings.LivePage(canonical, *updated),
        home: web_postings.LivePage(home, f"MoveFixture develops software.\n[Open job]({canonical})", "MoveFixture"),
    }
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls, *, step: {u: pages[u] for u in urls if u in pages})
    run = queue_discovery_leads(conn, url)
    discovery_leads.verify_web_leads(run)
    source_id = "web:" + digest(canonical)[:20]
    if ats:
        monkeypatch.setattr(discovery_leads, "collect", lambda _: [
            {**POSTING, "company": "MoveFixture", "title": title}])
        # The board may be verified in a later worker pass.
        discovery_leads.verify_board_leads(run)
        source_id = digest("https://api.ashbyhq.com/posting-api/job-board/fixture")[:20]
    assert conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (run, canonical)).fetchone()["job_id"] == job_id
    assert conn.execute("SELECT status FROM jobs").fetchall() == [{"status": "Submitted"}]
    active = conn.execute("SELECT source_id FROM job_sources WHERE job_id=%s AND on_board", (job_id,)).fetchall()
    assert active == [{"source_id": source_id}]
