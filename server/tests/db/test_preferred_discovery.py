import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from rolewatch import screening_runs
from rolewatch import discovery_leads, exa, graph, preferred, store, worker
from rolewatch.evals.targets.verification_build import capture_preferred_pools
from rolewatch.store import enqueue_run
from tests.search_fixtures import claim_test_assessments


def test_one_failed_company_does_not_prevent_other_preferred_searches(search_stack, configure_preferred, monkeypatch, conn):
    from rolewatch.exa_client import ExaError

    client, _ = search_stack
    configure_preferred(["Alpha", "Beta", "Blocked"])
    client.put('/api/companies/block', json={'name': 'Blocked', 'blocked': True})
    calls = []
    def search(query, **kwargs):
        calls.append(query)
        if 'Alpha' in query:
            raise ExaError('Search timed out')
        return []
    monkeypatch.setattr(exa, 'search', search)
    run_id = enqueue_run(conn, 'search')
    run = conn.execute('SELECT * FROM runs WHERE id=%s', (run_id,)).fetchone()

    preferred.search_companies(run)

    assert len(calls) == 2
    steps = conn.execute("SELECT state,payload FROM run_steps WHERE run_id=%s ORDER BY position", (run_id,)).fetchall()
    assert [(step['payload']['company'], step['state']) for step in steps] == [('Alpha', 'error'), ('Beta', 'ok')]
    assert {'name': 'Exa preferred-employer search', 'category': 'failed', 'error': 'Search timed out'} in (
        client.get('/api/runs').json()[0]['source_failures'])


def test_preferred_company_resumes_verification_without_repeating_search(configure_preferred, monkeypatch, conn):
    configure_preferred(["Alpha"])
    calls = []
    monkeypatch.setattr(exa, 'search', lambda *a, **kw: calls.append(a[0]) or [
        {'url': 'https://alpha.example.com/jobs/engineer', 'title': 'Engineer at Alpha', 'highlight': 'Alpha'}])
    attempts = []
    def verify(*args, **kwargs):
        urls = conn.execute("SELECT payload->'urls' AS urls FROM run_steps WHERE run_id=%s AND step_id=%s",
                            (args[0], kwargs["company_step_id"])).fetchone()["urls"]
        attempts.append(urls)
        if len(attempts) == 1:
            raise RuntimeError('Worker interrupted')
    monkeypatch.setattr(discovery_leads, 'verify_web_leads', verify)
    run_id = enqueue_run(conn, 'search')
    run = conn.execute('SELECT * FROM runs WHERE id=%s', (run_id,)).fetchone()
    with pytest.raises(RuntimeError, match='interrupted'):
        preferred.search_companies(run)

    preferred.search_companies(run)
    assert len(calls) == 1
    assert attempts == [['https://alpha.example.com/jobs/engineer']] * 2


@pytest.mark.parametrize("discovery_path", ["search", "careers_subpages"])
def test_preferred_employer_opening_reaches_screening(configure_preferred, monkeypatch, conn, discovery_path):
    from psycopg.types.json import Jsonb
    from tests.search_fixtures import employer_pages

    brief = {"titles": ["Data Engineer"], "skills": ["Build streaming data pipelines"], "avoid": ["Presales"]}
    configure_preferred(["Alpha"], **brief)

    url = 'https://alpha.com/jobs/data-engineer'
    leads = [{'url': url, 'title': 'Data Engineer at Alpha', 'highlight': 'Build data pipelines.'}]
    def select_from_brief(messages, **_config):
        payload = json.loads(messages[-1][1])
        assert payload["company"] == "Alpha" and payload["search_brief"] == brief
        return preferred.CompanySelection(ids=[1])

    def search(query, **kwargs):
        assert 'at "Alpha"' in query
        assert query.index(brief["skills"][0]) < query.index(brief["titles"][0])
        if discovery_path == "careers_subpages":
            assert kwargs == {"open_web": False, "site": "alpha.com", "include_job_boards": True,
                              "step": "preferred_search"}
            return []
        return leads

    monkeypatch.setattr(preferred, "structured_model", lambda *_: SimpleNamespace(invoke=select_from_brief))
    monkeypatch.setattr(exa, 'search', search)
    if discovery_path == "careers_subpages":
        conn.execute("""INSERT INTO jobs (id,title,company,url,current_version,posting)
            VALUES ('prior-alpha', 'Engineer', 'Alpha', 'https://alpha.com/jobs/prior', 'v1', %s)""",
            (Jsonb({"key": "web:prior", "raw": {"publisher": {"homepage": "https://alpha.com/", "links": [
                {"from": "https://alpha.com/jobs", "url": "https://alpha.com/jobs/prior"}]}}}),))
        def browse_index(index, terms, *, step):
            assert index == "https://alpha.com/jobs"
            assert terms == [*brief["skills"], *brief["titles"]]
            return leads
        monkeypatch.setattr(exa, 'career_subpages', browse_index)
    monkeypatch.setattr(discovery_leads, 'get_live_pages', employer_pages({
        url: ('Build data pipelines. [Apply now](/apply)', 'Data Engineer | Alpha')}))
    run_id = enqueue_run(conn, 'search')
    run = conn.execute('SELECT * FROM runs WHERE id=%s', (run_id,)).fetchone()

    preferred.search_companies(run)

    saved = conn.execute('SELECT j.company, a.state FROM jobs j JOIN assessments a ON a.version=j.current_version WHERE j.url=%s',
                         (url,)).fetchone()
    assert saved == {'company': 'Alpha', 'state': 'queued'}
    step, = conn.execute("SELECT payload FROM run_steps WHERE run_id=%s", (run_id,)).fetchall()
    assert step["payload"]["company"] == "Alpha" and step["payload"]["inspected"] >= 1


def test_company_budget_rotates_to_unsearched_employers(configure_preferred, monkeypatch, conn):
    names = [f'Company {index}' for index in range(7)]
    configure_preferred(names)
    queries = []
    monkeypatch.setattr(exa, 'search', lambda query, **kwargs: queries.append(query) or [])
    first = enqueue_run(conn, 'live')
    preferred.search_companies(conn.execute('SELECT * FROM runs WHERE id=%s', (first,)).fetchone())
    assert len(queries) == 5
    second = enqueue_run(conn, 'live')
    preferred.search_companies(conn.execute('SELECT * FROM runs WHERE id=%s', (second,)).fetchone())
    assert len(queries) == 10
    assert all(any(f'"{name}"' in query for query in queries) for name in names)


def test_capture_searches_all_preferred_employers_without_an_active_workspace(workspace_database, monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    workspace = store.current_workspace_id()
    companies = [f"Company {index}" for index in range(preferred.MAX_COMPANIES_PER_RUN + 1)]
    with store.db() as conn:
        store.save_profile(conn, {"criteria": {"preferred_employers": companies}})
    hits = [{"url": f"https://example.com/jobs/{index}", "title": "Data Engineer"} for index in (1, 2)]

    def search(*_args, **_options):
        assert store.current_workspace_id() is None
        return hits

    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(preferred, "select_results", lambda _: [1])
    with store.bind_workspace(None):
        pools, searched, _ = capture_preferred_pools(workspace)

    assert list(pools) == companies and searched == len(companies)
    assert [row["url"] for row in pools[companies[0]]["results"]] == [row["url"] for row in hits]
    with store.db() as conn:
        assert conn.execute("SELECT count(*) AS total FROM runs").fetchone()["total"] == 0
        assert conn.execute("SELECT count(*) AS total FROM screening_usage").fetchone()["total"] == 0


def test_daily_preferred_budget_counts_interrupted_attempts_across_runs(configure_preferred, monkeypatch, conn):
    from rolewatch.screening_runs import reserve_screening_usage

    configure_preferred(["Alpha"])
    monkeypatch.setattr(preferred, "MAX_ATTEMPTS_PER_DAY", 2)
    calls = []

    def search(query, **_):
        calls.append(query)
        if len(calls) == 1:
            raise RuntimeError("Worker interrupted")
        return []

    monkeypatch.setattr(exa, "search", search)
    first = enqueue_run(conn, "live")
    with pytest.raises(RuntimeError, match="interrupted"):
        worker.process_run(screening_runs.claim_run(conn, uuid4()))
    worker.process_run(conn.execute("SELECT * FROM runs WHERE id=%s", (first,)).fetchone())
    enqueue_run(conn, "live")
    worker.process_run(screening_runs.claim_run(conn, uuid4()))
    assert len(calls) == 2

    usage = conn.execute("SELECT used,preferred_attempts FROM screening_usage").fetchone()
    assert usage["preferred_attempts"] == 2 and usage["used"] == 0
    assert reserve_screening_usage(conn)
    conn.execute("UPDATE screening_usage SET day=day-1")
    enqueue_run(conn, "live")
    worker.process_run(screening_runs.claim_run(conn, uuid4()))
    assert len(calls) == 3


@pytest.mark.parametrize("stage", ["search", "selection", "verification"])
def test_provider_stop_keeps_unattempted_companies_due(configure_preferred, monkeypatch, conn, stage):
    from datetime import date

    from rolewatch.exa_client import ContentsError, ExaError
    from rolewatch.paid_usage import PaidUsageLimit

    configure_preferred(["Alpha", "Beta", "Gamma"])
    calls = []

    def search(query, **kwargs):
        calls.append(query)
        if stage == "search":
            raise ExaError("Rate limit", stop=True)
        return [{"url": "https://alpha.com/jobs/engineer", "title": "Data Engineer", "highlight": ""}]

    def verify(_urls, *, step):
        raise ContentsError("Rate limit", stop=True)

    if stage == "selection":
        def capped(*_, step):
            raise PaidUsageLimit("Daily OpenAI limit reached.", date(2026, 12, 3))

        monkeypatch.setattr(preferred, "invoke_openai", capped)
    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(discovery_leads, "get_live_pages", verify)
    run_id = enqueue_run(conn, "live")
    run = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()
    preferred.search_companies(run)
    preferred.search_companies(run)

    alpha, = conn.execute("SELECT state,stop,payload FROM run_steps WHERE run_id=%s", (run_id,)).fetchall()
    assert len(calls) == 1
    assert alpha["payload"]["company"] == "Alpha" and alpha["stop"]
    assert alpha["state"] == ("partial" if stage == "verification" else "error")


def test_optional_index_rate_limit_keeps_successful_ats_search(configure_preferred, monkeypatch, conn):
    from psycopg.types.json import Jsonb

    from rolewatch.collector import _normalize
    from rolewatch.exa_client import ContentsError

    configure_preferred(["Alpha", "Beta"])
    conn.execute("""INSERT INTO jobs (id,title,company,url,current_version,posting)
        VALUES ('prior-alpha', 'Engineer', 'Alpha', 'https://alpha.com/jobs/prior', 'v1', %s)""",
        (Jsonb({"key": "web:prior", "raw": {"publisher": {"homepage": "https://alpha.com/", "links": [
            {"from": "https://alpha.com/jobs", "url": "https://alpha.com/jobs/prior"}]}}}),))
    opening = "https://jobs.lever.co/alpha/engineer"
    calls = []

    def search(query, **kwargs):
        calls.append(query)
        return [{"url": opening, "title": "Data Engineer", "highlight": ""}]

    def throttled(*args, step):
        from urllib.error import HTTPError

        raise ContentsError("Exa rate limited", stop=True) from HTTPError("https://api.exa.ai/contents", 429, "", {}, None)

    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(exa, "career_subpages", throttled)
    monkeypatch.setattr(discovery_leads, "collect", lambda board, **_: [
        _normalize(board, {"id": "engineer", "text": "Data Engineer", "hostedUrl": opening,
                           "descriptionPlain": "Build data pipelines."})])
    run_id = enqueue_run(conn, "live")
    worker.process_run(screening_runs.claim_run(conn, uuid4()))

    assert len(calls) == 1
    assert conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (run_id, opening)).fetchone() == {"state": "verified"}
    alpha, = conn.execute("SELECT state,category,payload FROM run_steps WHERE run_id=%s", (run_id,)).fetchall()
    assert (alpha["state"], alpha["category"], alpha["payload"]["urls"]) == ("partial", "rate_limited", [opening])


def test_preferred_discovery_verifies_an_opening_without_watching_its_board(
        search_stack, configure_preferred, monkeypatch, conn):
    import json

    from rolewatch import web_postings
    from rolewatch.collector import _normalize

    client, _ = search_stack
    configure_preferred(["Alpha"])
    home = "https://careers-example.test/"
    careers, board = home + "careers", "https://jobs.lever.co/fixture"
    opening = board + "/engineer"
    pages = {
        home: web_postings.LivePage(home, "Alpha builds systems.", "Alpha", (("Careers", careers),)),
        careers: web_postings.LivePage(careers, "Open positions", "Alpha Careers", (("View jobs", board),)),
        board: web_postings.LivePage(board, "Current openings", "Open jobs", (("Engineer", opening),)),
    }
    monkeypatch.setattr(exa, "search", lambda *a, **kw: [{"url": home, "title": "Alpha", "highlight": ""}])
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls, *, step: {u: pages[u] for u in urls if u in pages})

    def read(messages, **_config):
        data = json.loads(messages[-1][1])
        assert data["brief"]["preferred_employer"] == "Alpha"
        return web_postings.Openings(openings=[], follow=[
            web_postings.PageLink(page=len(data["pages"]) - 1, link=0)])

    monkeypatch.setattr(web_postings, "structured_model", lambda *_a: SimpleNamespace(invoke=read))
    monkeypatch.setattr(discovery_leads, "collect", lambda source: [
        _normalize(source, {"id": "engineer", "text": "Data Engineer", "hostedUrl": opening,
                            "descriptionPlain": "Build data pipelines."})])
    enqueue_run(conn, "live")
    worker.process_run(screening_runs.claim_run(conn, uuid4()))

    task, = claim_test_assessments(conn)
    assert task["input"]["posting"]["url"] == opening
    assert client.get("/api/companies").json()["watched"] == []
    graph = SimpleNamespace(invoke=lambda _, **_config: {"result": {"outcome": "plausible"}})
    worker.process_assessment(task, graph)
    assert client.get("/api/companies").json()["watched"] == []
    assert client.post(f"/api/jobs/{task['job_id']}/watch-company").json() == {"mode": "board"}
    watched, = client.get("/api/companies").json()["watched"]
    assert watched["url"] == "https://api.lever.co/v0/postings/fixture"


@pytest.mark.parametrize("fresh", [True, False], ids=["current-refresh", "stale-presence"])
def test_preferred_discovery_reuses_only_fresh_exact_openings(configure_preferred, monkeypatch, conn, fresh):

    from rolewatch.collector import _normalize
    from rolewatch.store import add_source, ingest_posting, profile_data, record_presence

    configure_preferred(["Alpha"])
    board = add_source(conn, "Alpha", "lever", "https://api.lever.co/v0/postings/alpha")
    opening = "https://jobs.lever.co/alpha/engineer"
    posting = _normalize(board, {"id": "engineer", "text": "Data Engineer", "hostedUrl": opening,
                                 "descriptionPlain": "Build data pipelines."})
    reads = []

    def collect(source, **kwargs):
        reads.append(source["url"])
        return [posting]

    monkeypatch.setattr(worker, "collect", collect)
    monkeypatch.setattr(discovery_leads, "collect", collect)
    monkeypatch.setattr(worker, "triage_titles", lambda titles, _: graph.TitleTriageResult(dict.fromkeys(titles, False), {}))
    monkeypatch.setattr(exa, "search", lambda *a, **kw: [{"url": opening, "title": "Data Engineer", "highlight": ""}])
    if not fresh:
        prior = enqueue_run(conn, "live")
        job_id, _, _ = ingest_posting(conn, posting, profile_data(conn), prior)
        record_presence(conn, board["id"], [job_id])
        conn.execute("UPDATE job_sources SET last_seen_at=now()-interval '1 day' WHERE job_id=%s", (job_id,))
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (prior,))
    run_id = enqueue_run(conn, "live")
    if not fresh:
        screening_runs.save_run_step(conn, run_id, board["id"], "Alpha")
    worker.process_run(screening_runs.claim_run(conn, uuid4()))

    assert reads == [board["url"]]
    lead = conn.execute("SELECT state,job_id FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (run_id, opening)).fetchone()
    assert lead["state"] == "verified" and lead["job_id"]


def test_company_watches_scan_boards_without_adding_preferred_web_queries(search_stack, configure_preferred, monkeypatch, conn):
    from rolewatch.collector import _normalize

    client, _ = search_stack
    configure_preferred(["Alpha"])
    watch = client.post("/api/companies/watch", json={"name": "Beta", "url": "https://jobs.lever.co/beta"})
    assert watch.status_code == 201
    board_urls = []
    company_queries = []
    opening = "https://jobs.lever.co/beta/engineer"

    def collect(board):
        board_urls.append(board["url"])
        return [_normalize(board, {"id": "engineer", "text": "AI Engineer", "hostedUrl": opening,
                                   "descriptionPlain": "Build production AI systems."})]

    monkeypatch.setattr(worker, "collect", collect)
    monkeypatch.setattr(exa, "search", lambda query, **kwargs: company_queries.append(query.split('"')[1]) or [])

    run_id = enqueue_run(conn, "live")
    worker.process_run(screening_runs.claim_run(conn, uuid4()))

    assert board_urls == [watch.json()["url"]]
    assert company_queries == ["Alpha"]
    task, = claim_test_assessments(conn)
    assert task["run_id"] == run_id
    assert task["input"]["posting"]["url"] == opening
    assert "preferred_employers" not in task["input"]["profile"]["criteria"]
