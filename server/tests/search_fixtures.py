import json
from contextvars import copy_context
from contextlib import nullcontext
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from rolewatch import screening_runs
from rolewatch import discovery, discovery_leads, exa, graph, preferred, source_http, store, web_postings, worker
from rolewatch.boards.common import registrable_domain
from rolewatch.discovery import DiscoveryQuery, DiscoveryStep


def insert_legacy_run(conn, kind, *, state="queued"):
    return conn.execute(
        "INSERT INTO runs(id,kind,state) VALUES (gen_random_uuid(),%s,%s) RETURNING id", (kind, state),
    ).fetchone()["id"]


@pytest.fixture
def search_connections(monkeypatch, conn):
    for module in (discovery, discovery_leads, preferred, screening_runs, worker):
        monkeypatch.setattr(module, "db", lambda: nullcontext(conn))


@pytest.fixture
def configure_preferred(search_stack, monkeypatch):
    client, _ = search_stack
    criteria = client.get("/api/criteria").json()

    def configure(companies, **search_targets):
        assert client.put("/api/criteria", json={
            **criteria, **search_targets, "preferred_employers": companies,
        }).status_code == 200

    monkeypatch.setattr(preferred, "structured_model", lambda *_: SimpleNamespace(
        invoke=lambda _, **_config: preferred.CompanySelection(ids=[1])))
    return configure


POSTING = {
    "key": "ashby:api.ashbyhq.com:fixture:exact", "title": "AI Engineer", "company": "Fixture",
    "url": "https://jobs.ashbyhq.com/fixture/exact", "location": "Brazil remote",
    "description": "Own production agent workflows.", "salary": "Not disclosed", "countries": ["BR"],
    "location_scope": "eligible", "salary_cap": None, "raw": {"id": "exact"},
}
LEADS = [
    {"url": POSTING["url"], "title": "Exact opening", "highlight": "Own production agent workflows."},
    {"url": "https://jobs.ashbyhq.com/fixture/stale", "title": "Stale opening", "highlight": ""},
]


@pytest.fixture
def search_stack(api_client, monkeypatch, search_connections):
    """A real database and API with the network replaced by fixed search and board results."""

    assert api_client.put("/api/criteria", json={
        "residence": "BR", "pay_currency": "USD", "salary_minimum": 90000, "skills": ["Build production AI systems"],
    }).status_code == 200
    monkeypatch.setenv("EXA_API_KEY", "stub")
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    calls = {"searches": [], "boards": [], "steps": []}
    queries = ["Remote Brazil query one", "Remote Brazil query two"]

    def search(query, **kwargs):
        calls["searches"].append(query)
        return LEADS

    def decide(messages, **_config):
        data = json.loads(messages[-1][1])
        calls["steps"].append(data)
        if offers := data.get("jobgether_offers"):
            resolve = [row["id"] for row in offers if row["title"] == "Engineer, Applied AI"]
            if resolve:
                return DiscoveryStep(queries=[], inspect=[], resolve_jobgether=[*resolve, 999, *resolve])
        if any("Discovery Fixture" in row["title"] for row in data["leads"]):
            ids = [row["id"] for row in data["leads"] if row["state"] == "candidate"
                   and row["title"] == "Staff AI Engineer at Discovery Fixture"]
            return DiscoveryStep(queries=[], inspect=ids)
        remaining = [q for q in queries if q not in {s["query"] for s in data["previous_searches"]}]
        return DiscoveryStep(queries=[DiscoveryQuery(scope="web", query=q) for q in remaining[:1]],
                             inspect=[r["id"] for r in data["leads"] if r["state"] == "candidate"][:4])

    def read_pages(messages, **_config):
        pages = json.loads(messages[-1][1])["pages"]
        homes = {urlsplit(p["url"]).hostname: i for i, p in enumerate(pages) if urlsplit(p["url"]).path == "/"}
        links = {target: web_postings.PageLink(page=i, link=j)
                 for i, p in enumerate(pages) if p["url"].endswith("/")
                 for j, (_, target) in enumerate(p["links"])}
        return web_postings.Openings(openings=[
            web_postings.Opening(page=i, title=p["title"].split(" | ")[0],
                                 employer=(employer := p["title"].split(" | ")[1]),
                                 duty="Build " + p["text"].split("Build ", 1)[1].split(".")[0],
                                 apply="Apply now", application_link=0, location="Remote, Brazil",
                                 publisher_page=homes.get(urlsplit(p["url"]).hostname),
                                 publisher_quote=employer, career_path=[links[p["url"]]] if p["url"] in links else [])
            for i, p in enumerate(pages) if "Build" in p["text"]
        ], closures=[web_postings.Closure(page=i, quote="This position is closed.")
                     for i, p in enumerate(pages) if "This position is closed." in p["text"]])

    monkeypatch.setattr(discovery, "structured_model", lambda *_a, **_k:
                        SimpleNamespace(invoke=decide))
    monkeypatch.setattr(web_postings, "structured_model", lambda *_a: SimpleNamespace(invoke=read_pages))
    monkeypatch.setattr(discovery, "hacker_news", lambda _previous: ([], 0, []))
    monkeypatch.setattr(source_http, "fetch_json", lambda *_args, **_kwargs: {"jobs": []})
    monkeypatch.setattr(exa, "search", search)
    monkeypatch.setattr(discovery_leads, "collect", lambda board: calls["boards"].append(board["url"]) or [POSTING])
    def review(_model, schema, _prompt, **_options):
        reply = lambda parsed: {"raw": SimpleNamespace(usage_metadata={}), "parsed": parsed}
        if schema is graph.TitleTriage:
            return SimpleNamespace(invoke=lambda _, **_config: reply({"excluded": []}))
        eligibility = {"remote": {"status": "unknown", "quote": None, "source": None},
                       "employer": {"country": None, "quote": None, "source": None}}
        if schema is graph.Eligibility:
            return SimpleNamespace(invoke=lambda _, **_config: reply(eligibility))
        assert schema is graph.ModelAssessment
        return SimpleNamespace(invoke=lambda _, **_config: reply({
            "outcome": "needs_review", "reason": "Check the work against your experience.",
            "evidence": [], "uncertainties": [], "primary_work": "unclear", "requirements_fit": "unknown",
            "central_duty": None, "eligibility": eligibility,
        }))

    monkeypatch.setattr(graph, "structured_model", review)
    monkeypatch.setattr(worker, "collect", lambda _source: [])
    return api_client, calls


def expire_claims(conn):
    for table in ("runs", "assessments"):
        conn.execute(f"UPDATE {table} SET lease_expires_at=clock_timestamp() WHERE state='running'")
    screening_runs.requeue_expired_runs(conn)
    screening_runs.requeue_expired_assessments(conn)


def claim_test_assessments(conn):
    # Borrow the control role on the rollback connection so claims can see test rows before commit.
    with conn.transaction():
        role = conn.execute("SHOW role").fetchone()["role"]
        if role == "rolewatch_workspace":
            conn.execute("RESET ROLE")
        tasks = screening_runs.claim_assessments(conn, uuid4())
        if role == "rolewatch_workspace":
            conn.execute("SET LOCAL ROLE rolewatch_workspace")
    return tasks


def process_next(pool):
    with worker.db() as conn:
        run = screening_runs.claim_run(conn, uuid4())
        tasks = [] if run else claim_test_assessments(conn)
    if run:
        worker.run_claimed(run)
    elif tasks:
        pending = [pool.submit(copy_context().run, worker.assess, task, worker.SCREENING_GRAPH) for task in tasks]
        for future in pending:
            future.result()
    return bool(run or tasks)


def start_search(client, conn):
    run_id = client.post("/api/runs", json={"kind": "search"}).json()["id"]
    run = screening_runs.claim_run(conn, uuid4())
    assert str(run["id"]) == run_id
    return run


def queue_discovery_leads(conn, *urls):
    run_id = store.enqueue_run(conn, "live")
    step = {"step_id": "exa:test", "name": "Fixture search", "state": "ok", "seen": len(urls)}
    discovery_leads.save_discovery(conn, run_id, step,
                                   [{"url": url, "title": url, "highlight": ""} for url in urls])
    return run_id


def verify_discovery_leads(conn, *urls):
    run_id = queue_discovery_leads(conn, *urls)
    discovery_leads.verify_web_leads(run_id)
    discovery_leads.verify_board_leads(run_id)
    screening_runs.settle_run(conn, run_id, collected=True)
    return run_id


def employer_pages(postings):
    company = next(iter(postings.values()))[1].split(" | ")[1]
    first_url = next(iter(postings))
    home = f"https://{registrable_domain(first_url)}/"
    navigation = "\n".join(f"[Open job]({url})" for url in postings)
    pages = {**postings, home: (f"{company} develops software.\n{navigation}", company)}
    return lambda urls, *, step: {url: web_postings.LivePage(url, *pages[url]) for url in urls if url in pages}
