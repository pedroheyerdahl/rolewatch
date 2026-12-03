from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from rolewatch import discovery_leads, exa, preferred, worker
from rolewatch.store import enqueue_run


def test_preferred_companies_get_independent_searches_and_resume(search_stack, monkeypatch, conn):
    client, _ = search_stack
    criteria = client.get('/api/criteria').json()
    assert client.put('/api/criteria', json={**criteria, 'preferred_employers': ['Alpha', 'Beta', 'Gamma']}).status_code == 200
    monkeypatch.setattr(preferred, 'db', lambda: nullcontext(conn))
    monkeypatch.setattr(discovery_leads, 'db', lambda: nullcontext(conn))
    searches = []
    def search(query, **kwargs):
        searches.append((query, kwargs))
        name = next(name for name in ['Alpha', 'Beta', 'Gamma'] if name in query)
        return [{'url': f'https://{name.lower()}.example.com/jobs/engineer', 'title': f'Engineer at {name}', 'highlight': name}]
    monkeypatch.setattr(exa, 'search', search)
    monkeypatch.setattr(preferred, 'init_chat_model', lambda *a, **k: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=lambda _: preferred.CompanySelection(ids=[1]))))
    verified = []
    monkeypatch.setattr(discovery_leads, 'verify_leads', lambda *a, **kw: verified.append(kw['urls']))
    run_id = enqueue_run(conn, 'search')
    run = conn.execute('SELECT * FROM runs WHERE id=%s', (run_id,)).fetchone()

    preferred.search_companies(run)
    preferred.search_companies(conn.execute('SELECT * FROM runs WHERE id=%s', (run_id,)).fetchone())

    assert len(searches) == 3
    assert all(any(name in query for query, _ in searches) for name in ['Alpha', 'Beta', 'Gamma'])
    assert all(len(urls) == 1 for urls in verified)
    receipts = conn.execute('SELECT sources FROM runs WHERE id=%s', (run_id,)).fetchone()['sources']
    assert len([item for item in receipts if item['id'].startswith('preferred:')]) == 3


def test_one_failed_company_does_not_prevent_other_preferred_searches(search_stack, monkeypatch, conn):
    from rolewatch.exa_client import ExaError

    client, _ = search_stack
    criteria = client.get('/api/criteria').json()
    client.put('/api/criteria', json={**criteria, 'preferred_employers': ['Alpha', 'Beta', 'Blocked']})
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
    receipts = conn.execute('SELECT sources FROM runs WHERE id=%s', (run_id,)).fetchone()['sources']
    assert [(item['name'], item['state']) for item in receipts] == [('Alpha', 'error'), ('Beta', 'ok')]


def test_preferred_company_resumes_verification_without_repeating_search(search_stack, monkeypatch, conn):
    client, _ = search_stack
    criteria = client.get('/api/criteria').json()
    client.put('/api/criteria', json={**criteria, 'preferred_employers': ['Alpha']})
    calls = []
    monkeypatch.setattr(exa, 'search', lambda *a, **kw: calls.append(a[0]) or [
        {'url': 'https://alpha.example.com/jobs/engineer', 'title': 'Engineer at Alpha', 'highlight': 'Alpha'}])
    monkeypatch.setattr(preferred, 'init_chat_model', lambda *a, **k: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=lambda _: preferred.CompanySelection(ids=[1]))))
    attempts = []
    def verify(*args, **kwargs):
        attempts.append(kwargs['urls'])
        if len(attempts) == 1:
            raise RuntimeError('Worker interrupted')
    monkeypatch.setattr(discovery_leads, 'verify_leads', verify)
    run_id = enqueue_run(conn, 'search')
    run = conn.execute('SELECT * FROM runs WHERE id=%s', (run_id,)).fetchone()
    with pytest.raises(RuntimeError, match='interrupted'):
        preferred.search_companies(run)

    preferred.search_companies(run)
    assert len(calls) == 1
    assert attempts == [['https://alpha.example.com/jobs/engineer']] * 2


@pytest.mark.parametrize("discovery_path", ["search", "careers_subpages"])
def test_preferred_employer_opening_reaches_screening(search_stack, monkeypatch, conn, discovery_path):
    from psycopg.types.json import Jsonb
    from tests.search_fixtures import employer_pages

    client, _ = search_stack
    criteria = client.get('/api/criteria').json()
    client.put('/api/criteria', json={**criteria, 'preferred_employers': ['Alpha']})
    url = 'https://alpha.com/jobs/data-engineer'
    leads = [{'url': url, 'title': 'Data Engineer at Alpha', 'highlight': 'Build data pipelines.'}]
    if discovery_path == "careers_subpages":
        conn.execute("""INSERT INTO jobs (id,title,company,url,current_version,posting)
            VALUES ('prior-alpha', 'Engineer', 'Alpha', 'https://alpha.com/jobs/prior', 'v1', %s)""",
            (Jsonb({"key": "web:prior", "raw": {"publisher": {"homepage": "https://alpha.com/", "links": [
                {"from": "https://alpha.com/jobs", "url": "https://alpha.com/jobs/prior"}]}}}),))
        monkeypatch.setattr(exa, 'search', lambda *a, **kw: [])
        def browse_index(index, terms):
            assert index == "https://alpha.com/jobs"
            assert terms
            return leads
        monkeypatch.setattr(exa, 'career_subpages', browse_index)
    else:
        monkeypatch.setattr(exa, 'search', lambda *a, **kw: leads)
    monkeypatch.setattr(preferred, 'init_chat_model', lambda *a, **k: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=lambda _: preferred.CompanySelection(ids=[1]))))
    monkeypatch.setattr(discovery_leads, 'get_live_pages', employer_pages({
        url: ('Build data pipelines. [Apply now](/apply)', 'Data Engineer | Alpha')}))
    run_id = enqueue_run(conn, 'search')
    run = conn.execute('SELECT * FROM runs WHERE id=%s', (run_id,)).fetchone()

    preferred.search_companies(run)

    saved = conn.execute('SELECT j.company, a.state FROM jobs j JOIN assessments a ON a.version=j.current_version WHERE j.url=%s',
                         (url,)).fetchone()
    assert saved == {'company': 'Alpha', 'state': 'queued'}
    sources = conn.execute('SELECT sources FROM runs WHERE id=%s', (run_id,)).fetchone()['sources']
    assert any(item['id'].startswith('preferred:') and item['id'].endswith(':pages') for item in sources)


def test_preferred_search_reuses_a_verified_employer_homepage(search_stack, monkeypatch, conn):
    from psycopg.types.json import Jsonb

    client, _ = search_stack
    criteria = client.get('/api/criteria').json()
    client.put('/api/criteria', json={**criteria, 'preferred_employers': ['Alpha']})
    conn.execute('''INSERT INTO jobs(id,title,company,url,current_version,posting)
        VALUES ('known-alpha', 'Engineer', 'Alpha', 'https://alpha.com/jobs/1', 'v1', %s)''',
        (Jsonb({'key': 'web:alpha', 'raw': {'publisher': {'homepage': 'https://www.alpha.com/'}}}),))
    calls = []
    monkeypatch.setattr(exa, 'search', lambda query, **kwargs: calls.append(kwargs) or [])
    run_id = enqueue_run(conn, 'search')

    preferred.search_companies(conn.execute('SELECT * FROM runs WHERE id=%s', (run_id,)).fetchone())

    assert calls == [{'open_web': False, 'site': 'alpha.com', 'include_job_boards': True}]


def test_company_budget_rotates_to_unsearched_employers(search_stack, monkeypatch, conn):
    client, _ = search_stack
    criteria = client.get('/api/criteria').json()
    names = [f'Company {index}' for index in range(7)]
    client.put('/api/criteria', json={**criteria, 'preferred_employers': names})
    queries = []
    monkeypatch.setattr(exa, 'search', lambda query, **kwargs: queries.append(query) or [])
    first = enqueue_run(conn, 'live')
    preferred.search_companies(conn.execute('SELECT * FROM runs WHERE id=%s', (first,)).fetchone())
    assert len(queries) == 5
    second = enqueue_run(conn, 'live')
    preferred.search_companies(conn.execute('SELECT * FROM runs WHERE id=%s', (second,)).fetchone())
    assert len(queries) == 10
    assert all(any(f'"{name}"' in query for query in queries) for name in names)


def test_provider_stop_records_other_attempts_without_more_provider_calls(search_stack, monkeypatch, conn):
    from rolewatch.exa_client import ExaError

    client, _ = search_stack
    criteria = client.get('/api/criteria').json()
    client.put('/api/criteria', json={**criteria, 'preferred_employers': ['Alpha', 'Beta', 'Gamma']})
    calls = []
    def stopped(query, **kwargs):
        calls.append(query)
        raise ExaError('Rate limit', stop=True)
    monkeypatch.setattr(exa, 'search', stopped)
    run_id = enqueue_run(conn, 'live')
    preferred.search_companies(conn.execute('SELECT * FROM runs WHERE id=%s', (run_id,)).fetchone())

    receipts = conn.execute('SELECT sources FROM runs WHERE id=%s', (run_id,)).fetchone()['sources']
    assert len(calls) == 1
    assert len(receipts) == 3
    assert all(item['state'] == 'error' for item in receipts)


def test_optional_index_rate_limit_keeps_successful_ats_search(search_stack, monkeypatch, conn):
    from psycopg.types.json import Jsonb

    from rolewatch.collector import _normalize
    from rolewatch.exa_client import ContentsError

    client, _ = search_stack
    criteria = client.get("/api/criteria").json()
    client.put("/api/criteria", json={**criteria, "preferred_employers": ["Alpha", "Beta"]})
    conn.execute("""INSERT INTO jobs (id,title,company,url,current_version,posting)
        VALUES ('prior-alpha', 'Engineer', 'Alpha', 'https://alpha.com/jobs/prior', 'v1', %s)""",
        (Jsonb({"key": "web:prior", "raw": {"publisher": {"homepage": "https://alpha.com/", "links": [
            {"from": "https://alpha.com/jobs", "url": "https://alpha.com/jobs/prior"}]}}}),))
    opening = "https://jobs.lever.co/alpha/engineer"
    calls = []

    def search(query, **kwargs):
        calls.append(query)
        return [{"url": opening, "title": "Data Engineer", "highlight": ""}]

    def throttled(*args):
        from urllib.error import HTTPError

        raise ContentsError("Exa rate limited", stop=True) from HTTPError("https://api.exa.ai/contents", 429, "", {}, None)

    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(exa, "career_subpages", throttled)
    monkeypatch.setattr(preferred, "init_chat_model", lambda *a, **k: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=lambda _: preferred.CompanySelection(ids=[1]))))
    monkeypatch.setattr(discovery_leads, "collect", lambda board, **_: [
        _normalize(board, {"id": "engineer", "text": "Data Engineer", "hostedUrl": opening,
                           "descriptionPlain": "Build data pipelines."})])
    run_id = enqueue_run(conn, "live")
    preferred.search_companies(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())

    assert len(calls) == 1
    assert conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (run_id, opening)).fetchone() == {"state": "verified"}
    alpha, beta = conn.execute("SELECT sources FROM runs WHERE id=%s", (run_id,)).fetchone()["sources"]
    assert (alpha["state"], alpha["category"], alpha["urls"]) == ("partial", "rate_limited", [opening])
    assert (beta["state"], beta["category"]) == ("error", "rate_limited")


@pytest.mark.parametrize("removed", [False, True], ids=["new-board", "removed-board"])
def test_preferred_discovery_watches_ats_only_employer_from_live_publisher_path(search_stack, monkeypatch, conn, removed):
    import json

    from rolewatch import web_postings
    from rolewatch.store import add_source

    client, _ = search_stack
    criteria = client.get("/api/criteria").json()
    client.put("/api/criteria", json={**criteria, "preferred_employers": ["Alpha"]})
    home, careers = "https://alpha.com/", "https://alpha.com/careers"
    board = "https://jobs.lever.co/alpha"
    board_url = "https://api.lever.co/v0/postings/alpha"
    if removed:
        source = add_source(conn, "Alpha", "lever", board_url)
        conn.execute("UPDATE sources SET watched=false WHERE id=%s", (source["id"],))
    pages = {
        home: web_postings.LivePage(home, "Alpha builds systems.", "Alpha", (("Careers", careers),)),
        careers: web_postings.LivePage(careers, "Open positions", "Alpha Careers", (("View jobs", board),)),
    }
    monkeypatch.setattr(exa, "search", lambda *a, **kw: [{"url": home, "title": "Alpha", "highlight": ""}])
    monkeypatch.setattr(preferred, "init_chat_model", lambda *a, **k: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=lambda _: preferred.CompanySelection(ids=[1]))))
    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda urls: {u: pages[u] for u in urls if u in pages})

    def read(messages):
        data = json.loads(messages[-1][1])["pages"]
        indexes = {page["url"]: i for i, page in enumerate(data)}
        if careers not in indexes:
            return web_postings.Openings(openings=[], follow=[web_postings.PageLink(page=indexes[home], link=0)])
        return web_postings.Openings(openings=[], publisher_boards=[web_postings.PublisherBoard(
            publisher_page=indexes[home], publisher_quote="Alpha builds systems.",
            career_path=[web_postings.PageLink(page=indexes[url], link=0) for url in (home, careers)],
        )])

    monkeypatch.setattr(web_postings, "opening_reader", lambda _: SimpleNamespace(invoke=read))
    run_id = enqueue_run(conn, "live")
    preferred.search_companies(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())

    assert conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0
    watched = client.get("/api/companies").json()["watched"]
    assert [(source["name"], source["url"]) for source in watched] == ([] if removed else [("Alpha", board_url)])


@pytest.mark.parametrize("fresh", [True, False], ids=["current-refresh", "stale-presence"])
def test_preferred_discovery_reuses_only_fresh_exact_openings(search_stack, monkeypatch, conn, fresh):
    from psycopg.types.json import Jsonb

    from rolewatch.collector import _normalize
    from rolewatch.store import add_source, ingest_posting, profile_data, record_presence

    client, _ = search_stack
    criteria = client.get("/api/criteria").json()
    client.put("/api/criteria", json={**criteria, "preferred_employers": ["Alpha"]})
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
    monkeypatch.setattr(worker, "triage_titles", lambda *args: set())
    monkeypatch.setattr(exa, "search", lambda *a, **kw: [{"url": opening, "title": "Data Engineer", "highlight": ""}])
    monkeypatch.setattr(preferred, "init_chat_model", lambda *a, **k: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=lambda _: preferred.CompanySelection(ids=[1]))))
    if not fresh:
        prior = enqueue_run(conn, "live")
        job_id, _, _ = ingest_posting(conn, posting, profile_data(conn), prior)
        record_presence(conn, board["id"], [job_id])
        conn.execute("UPDATE job_sources SET last_seen_at=now()-interval '1 day' WHERE job_id=%s", (job_id,))
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (prior,))
    run_id = enqueue_run(conn, "live")
    if not fresh:
        conn.execute("UPDATE runs SET sources=%s WHERE id=%s",
                     (Jsonb([{"id": board["id"], "name": "Alpha", "state": "ok"}]), run_id))
    worker.process_run(worker.claim(conn, "runs"))

    assert reads == [board["url"]]
    lead = conn.execute("SELECT state,job_id FROM discovery_leads WHERE run_id=%s AND url=%s",
                        (run_id, opening)).fetchone()
    assert lead["state"] == "verified" and lead["job_id"]
