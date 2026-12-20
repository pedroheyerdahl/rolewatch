import json
from concurrent.futures import CancelledError
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from rolewatch import index_crawl, index_dedup, index_store, index_text, paid_usage, store
from rolewatch.boards import workday
from rolewatch.config import LOCAL_WORKSPACE_ID
from tests.index_fixtures import ACME_JOB, BOARD, OTHER_BOARD, crawl, index_rows, listing, openings


def test_harvest_registers_valid_boards_and_skips_rejected_ones_for_the_same_crawl(boards, monkeypatch):
    from rolewatch import index_harvest

    board = "https://boards-api.greenhouse.io/v1/boards/{}/jobs".format
    boards.rows |= {board("newco"): [listing(1)], board("gone"): HTTPError(board("gone"), 404, "Not Found", {}, None),
                    board("broken"): ValueError("Not a board listing"), board("flaky"): TimeoutError()}
    captured = [f"https://job-boards.greenhouse.io/{slug}/jobs/1" for slug in ("acme", "newco", "gone", "broken")]
    captured += ["https://job-boards.greenhouse.io/flaky", "https://job-boards.greenhouse.io/newco/jobs/2"]

    monkeypatch.setattr(index_harvest, "captured_urls", lambda *_: iter(captured))
    assert index_harvest.run_harvest("CC-MAIN-2026-47") == {"greenhouse": {
        "candidates": 5, "known": 1, "validated": 1, "new": 1, "not_found": 1, "invalid": 1, "failed": 1}}
    assert index_rows("SELECT url,origin FROM rolewatch_index.sources WHERE origin='harvest'") == [
        {"url": board("newco"), "origin": "harvest"}]
    assert index_rows("SELECT url,reason FROM rolewatch_index.harvest_rejections ORDER BY url") == [
        {"url": board("broken"), "reason": "invalid"}, {"url": board("gone"), "reason": "not_found"}]
    # The worker never harvests a crawl twice.
    assert index_harvest.run_harvest("CC-MAIN-2026-47") is None

    # A resumed harvest of the same crawl reads only the board that failed transiently.
    boards.reads.clear()
    assert index_harvest.harvest("CC-MAIN-2026-47")["greenhouse"] == {
        "candidates": 5, "known": 2, "rejected_earlier": 2, "failed": 1, "new": 0}
    # It is read once more at the end of the harvest.
    assert boards.reads == [board("flaky")] * 2
    # A worker restart resumes an unfinished harvest without reading again what it decided, a failure included.
    boards.reads.clear()
    assert index_harvest.harvest("CC-MAIN-2026-47")["greenhouse"] == {
        "candidates": 5, "known": 2, "rejected_earlier": 2, "decided_earlier": 1}
    assert boards.reads == []
    # A later crawl reads a rejected board again only once its rejection is older than the backoff.
    boards.reads.clear()
    index_harvest.harvest("CC-MAIN-2027-03")
    assert boards.reads == [board("flaky")] * 2
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.harvest_rejections SET rejected_at=now()-%s",
                     (index_store.BOARD_REJECTION_DAYS,))
    boards.reads.clear()
    index_harvest.harvest("CC-MAIN-2027-04")
    assert sorted(boards.reads) == [board("broken"), board("flaky"), board("flaky"), board("gone")]


def test_harvest_registers_the_career_sites_a_workday_tenant_lists_without_reading_them(boards, monkeypatch):
    from rolewatch import index_harvest

    site = "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/{}/jobs".format
    captured = ["https://nvidia.wd5.myworkdayjobs.com/en-US/External/job/Engineer_JR1",
                "https://nvidia.wd5.myworkdayjobs.com/en-US/External"]
    probed = []

    def tenant_sites(urls):
        if named := list(urls):
            probed.extend(named)
            yield "nvidia.wd5.myworkdayjobs.com", [site("External"), site("University")]

    monkeypatch.setattr(index_harvest, "captured_urls", lambda *_: iter(captured))
    monkeypatch.setattr(workday, "tenant_sites", tenant_sites)
    # A landing page alone names the tenant too.
    assert index_harvest.harvest("CC-MAIN-2026-47") == {"workday": {"candidates": 2, "validated": 2, "new": 2}}
    assert probed == captured[:1] and boards.reads == []  # One URL per host.
    assert index_rows("SELECT url,state FROM rolewatch_index.sources WHERE origin='harvest' ORDER BY url") == [
        {"url": site("External"), "state": "active"}, {"url": site("University"), "state": "active"}]

    tenants = {}
    first = index_harvest.boards_in(captured[:1], "CC-MAIN-2026-47", tenants=tenants)
    second = index_harvest.boards_in(captured[1:], "CC-MAIN-2026-47", tenants=tenants)
    assert first == second
    assert probed == captured[:1] * 2


@pytest.fixture
def exa_search(monkeypatch):
    """Serve queued Exa replies through the normal client and budget ledger."""
    from rolewatch import exa_client

    state = SimpleNamespace(results=[], queries=[], requests=[], agent_requests=[], agent_replies=[])

    def answer(request, endpoint, error_type, *, step):
        if endpoint == exa_client.AGENT_ENDPOINT:
            state.agent_requests.append(json.loads(request.data))
            return b'{"id":"agent_run_fixture","status":"running","costDollars":{"total":0}}'
        if endpoint == f"{exa_client.AGENT_ENDPOINT}/agent_run_fixture":
            urls = state.agent_replies.pop(0)
            if isinstance(urls, Exception):
                raise urls
            return json.dumps({"id": "agent_run_fixture", "status": "completed", "output": {
                "structured": {"openings": [{"posting_url": url} for url in urls]}}}).encode()
        payload = json.loads(request.data)
        state.queries.append(payload["query"])
        state.requests.append(payload)
        urls = state.results.pop(0) if state.results else []
        if isinstance(urls, Exception):
            raise urls
        return json.dumps({"results": [item if isinstance(item, dict) else {"url": item} for item in urls],
                           "costDollars": {"total": 0.007 + 0.001 * (payload["numResults"] - 10)}}).encode()

    monkeypatch.setenv("EXA_API_KEY", "test")
    monkeypatch.setattr(exa_client, "_read_body", answer)
    return state


def _cover_companies(*names):
    store.migrate(provision_local=True)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.cursor().executemany("INSERT INTO covered_companies (key,name) VALUES (lower(%s),%s)",
                                  [(name, name) for name in names])


def _plan_data_search(monkeypatch, query="Data Engineer Brazil"):
    from rolewatch import source_discovery

    brief = {"titles": ["Data Engineer"], "residence": "BR", "work_arrangements": ["remote"], "target_levels": []}
    monkeypatch.setattr(source_discovery, "active_discovery_criteria", lambda _conn: [brief])
    monkeypatch.setattr(source_discovery, "invoke_openai", lambda *_a, **_k: source_discovery.SourcePlan(
        queries=[{"query": query, "demand_id": 0}]))


def test_discovery_registers_a_searched_board_only_after_a_read_and_records_what_each_search_added(boards, exa_search, monkeypatch):
    from rolewatch import source_discovery

    board = "https://boards-api.greenhouse.io/v1/boards/{}/jobs".format
    boards.rows |= {board("newco"): [listing(1)], board("gone"): HTTPError(board("gone"), 404, "Not Found", {}, None)}
    _cover_companies("First", "Second")
    monkeypatch.setattr(source_discovery, "invoke_openai", lambda *_a, **_k: pytest.fail("unexpected planner call"))
    exa_search.results = [[f"{ACME_JOB}1", "https://job-boards.greenhouse.io/newco/jobs/1"],
                          ["https://job-boards.greenhouse.io/gone/jobs/2", "https://job-boards.greenhouse.io/newco/jobs/4"]]
    report = source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    assert exa_search.requests[0] == {"query": "First careers", "numResults": 10, "type": "auto",
                                      "excludeDomains": list(source_discovery.EXCLUDED_DOMAINS),
                                      "contents": {"extras": {"links": 100}}}
    assert report["greenhouse"] == {"candidates": 3, "known": 1, "validated": 1, "new": 1, "not_found": 1}
    assert index_rows("SELECT url FROM rolewatch_index.sources WHERE origin='discovery'") == [{"url": board("newco")}]
    assert index_rows("SELECT query,candidates,new_sources FROM rolewatch_index.discovery_searches ORDER BY id") == [
        {"query": "First careers", "candidates": 2, "new_sources": 1},
        # A source two searches name is credited only to the first.
        {"query": "Second careers", "candidates": 2, "new_sources": 0}]
    # A finished day does not run again.
    assert source_discovery.run_day("discovery-2026-12-08", Decimal("5")) is None


def test_scheduled_discovery_respects_budget_and_attributes_verified_leads(boards, exa_search, jsonld_site, monkeypatch):
    from rolewatch import source_discovery, worker
    from rolewatch.telemetry import OPENAI_QUOTA_ERROR

    boards.rows[BOARD] = [listing(3, title="Data Engineer")]
    crawl()
    index_dedup.sign_openings(lambda: None, Counter())
    brief = {"titles": ["Data Engineer", "Data Engineer Ask Sample Person For Referral"],
             "skills": ["Build pipelines"], "residence": "BR", "work_arrangements": ["remote"],
             "target_levels": ["senior"]}
    with store.db(control=True) as conn:
        for days, blocked in [(0, False), (20, False), (0, True)]:
            workspace = uuid4()
            conn.execute("""INSERT INTO rolewatch_control.workspaces (id,auth_subject,last_activity_at,blocked_at)
                            VALUES (%s,%s,now()-make_interval(days=>%s),CASE WHEN %s THEN now() END)""",
                         (workspace, str(workspace), days, blocked))
            conn.execute("INSERT INTO profile(workspace_id,data) VALUES (%s,%s)",
                         (workspace, Jsonb({"criteria": brief, "resume": "private"})))
    query = "senior data engineer remote Brazil"
    model_calls = []

    def plan(_model, _prompt, payload, *, step):
        model_calls.append(payload)
        return source_discovery.SourcePlan(queries=[{"query": query, "demand_id": 0}])

    monkeypatch.setattr(source_discovery, "invoke_openai", plan)
    url = "https://boards-api.greenhouse.io/v1/boards/new-employer/jobs"
    first_job = "https://job-boards.greenhouse.io/new-employer/jobs/12"
    next_job = "https://job-boards.greenhouse.io/another-employer/jobs/50"
    navigation = f"{CAREERS}/about/"
    jsonld_site.pages[navigation] = HTTPError(navigation, 403, "Forbidden", {}, None)
    exa_search.results = [[first_job,
                           {"url": f"{AGGREGATOR}/vacature/hovenier/",
                            "extras": {"links": [navigation, f"{CAREERS}/vacatures/planner/"]}}]]
    boards.rows[url] = [listing(12)]
    monkeypatch.setenv("SOURCE_DISCOVERY_DAILY_USD", "0.10")
    tick = next(job for job in worker.periodic_jobs() if job is source_discovery.discovery_tick)

    def paused(*_args, **_kwargs):
        raise paid_usage.PaidUsageLimit("Provider temporarily paused", datetime.now(UTC).date(), reason=OPENAI_QUOTA_ERROR)

    with monkeypatch.context() as m:
        m.setattr(source_discovery, "invoke_openai", paused)
        tick()
    assert index_rows("SELECT state FROM rolewatch_index.harvests") == [{"state": "failed"}]
    assert exa_search.queries == []
    tick()
    assert exa_search.queries == [query]
    assert exa_search.requests[0]["numResults"] == 25
    payload, = model_calls
    assert payload["max_queries"] == 1
    assert payload["demand"] == [{"id": 0, "title": "data engineer", "residence": "BR",
                                         "work_arrangements": ("remote",), "target_levels": ("senior",), "weight": 1.0}]
    attributed = index_rows("""SELECT q.query,q.scope,s.url FROM rolewatch_index.discovery_searches q
                               JOIN rolewatch_index.sources s ON s.id=ANY(q.source_ids) ORDER BY s.url""")
    assert attributed == [{"query": query, "scope": "demand", "url": source}
                          for source in sorted([url, f"{CAREERS}/vacature-sitemap.xml", f"{AGGREGATOR}/job_listing-sitemap.xml"])]

    # An unread employer board is not evidence for buying the next search.
    tick()
    assert not exa_search.agent_requests
    _, totals = index_crawl.crawl_subset(kinds=["jsonld", "greenhouse"])
    assert totals["new_openings"] == 4
    assert openings()["Planner"] == "open"
    boards.rows["https://boards-api.greenhouse.io/v1/boards/another-employer/jobs"] = [listing(50)]
    exa_search.agent_replies = [CancelledError(), [first_job, next_job]]
    tick()  # The worker exits after submission and before the status read succeeds.
    tick()
    request, = exa_search.agent_requests  # The same-day resume did not pay for a second run.
    assert first_job in json.loads(request["query"].rsplit("\n", 1)[1])["feedback"]["known_open"]
    assert index_rows("SELECT spent_dollars FROM rolewatch_control.daily_budgets") == [{"spent_dollars": Decimal("0.047")}]
    assert index_rows("""SELECT c.results,s.url FROM rolewatch_index.discovery_searches c
                         JOIN rolewatch_index.sources s ON s.id=ANY(c.source_ids)
                         WHERE c.parent_search_id IS NOT NULL""") == [
        {"results": 2, "url": "https://boards-api.greenhouse.io/v1/boards/another-employer/jobs"}]
    index_crawl.crawl_subset(kinds=["greenhouse"])
    index_dedup.sign_openings(lambda: None, Counter())
    source_discovery.run_day("discovery-zero-yield", Decimal("0.10"))
    assert index_rows("SELECT verified_employers FROM rolewatch_index.discovery_searches ORDER BY id") == [
        {"verified_employers": 0}, {"verified_employers": 0}]
    assert len(model_calls) == 1  # A zero-yield cycle does not ask the planner to buy another variant.


def test_discovery_resumes_paid_search_and_keeps_attribution_after_registration(boards, exa_search, monkeypatch):
    from rolewatch import source_discovery

    _cover_companies("Newco")
    board = "https://boards-api.greenhouse.io/v1/boards/newco/jobs"
    boards.rows[board] = [listing(1)]
    exa_search.results = [["https://job-boards.greenhouse.io/newco/jobs/1"]]
    label = "discovery-2026-12-08"
    registered = source_discovery.register_boards

    def interrupt_after_register(*args, **kwargs):
        registered(*args, **kwargs)
        raise CancelledError

    with monkeypatch.context() as m:
        m.setattr(source_discovery, "register_boards", interrupt_after_register)
        with pytest.raises(CancelledError):
            source_discovery.run_day(label, Decimal("5"))
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.harvests SET heartbeat_at=now()-interval '1 day' WHERE crawl=%s", (label,))
    source_discovery.run_day(label, Decimal("5"))
    assert exa_search.queries == ["Newco careers"]
    assert index_rows("""SELECT s.url,q.new_sources,q.pending_links FROM rolewatch_index.discovery_searches q
                         JOIN rolewatch_index.sources s ON s.id=ANY(q.source_ids)""") == [
        {"url": board, "new_sources": 1, "pending_links": None}]


@pytest.mark.parametrize(("budget", "location", "employers", "wide"), [
    ("0.15", "Remote, Brazil", 2, True),
    ("0.05", "Remote, Brazil", 2, False),
    ("0.15", "Onsite, São Paulo, Brazil", 0, False),
])
def test_discovery_followup_uses_verified_modes_and_remaining_budget(boards, exa_search, monkeypatch,
                                                               budget, location, employers, wide):
    from rolewatch import source_discovery

    query = "Data Engineer Remote Brazil"
    _plan_data_search(monkeypatch, query)
    jobs = []
    for n, employer in enumerate(("first", "second", "third"), 1):
        job = f"https://job-boards.greenhouse.io/{employer}/jobs/{n}"
        jobs.append(job)
        boards.rows[f"https://boards-api.greenhouse.io/v1/boards/{employer}/jobs"] = [
            listing(n, title="Data Engineer", absolute_url=job, location={"name": location})]
    exa_search.results = [jobs[:2], jobs]
    source_discovery.run_day("discovery-probe", Decimal(budget), public_roles={"data engineer"})
    index_crawl.crawl_subset(kinds=["greenhouse"])
    index_dedup.sign_openings(lambda: None, Counter())
    exa_search.agent_replies = [[]]
    source_discovery.run_day("discovery-widened", Decimal(budget), public_roles={"data engineer"})
    assert index_rows("SELECT verified_employers FROM rolewatch_index.discovery_searches WHERE demand IS NOT NULL") == [
        {"verified_employers": employers}]
    if not wide:
        assert [request["numResults"] for request in exa_search.requests] == [25]
        assert len(exa_search.agent_requests) == 1
        return
    assert [(r["query"], r["numResults"]) for r in exa_search.requests] == [(query, 25), (query, 100)]
    assert index_rows("""SELECT q.results,q.new_sources,s.employer FROM rolewatch_index.discovery_searches q
                         JOIN rolewatch_index.sources s ON s.id=ANY(q.source_ids)
                         WHERE q.parent_search_id IS NOT NULL""") == [
        {"results": 3, "new_sources": 1, "employer": "third"}]


def test_discovery_retries_only_unverified_sources_from_a_paid_response(boards, exa_search):
    from rolewatch import source_discovery

    _cover_companies("Newco")
    reliable, unavailable = (f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
                             for slug in ("newco", "secondco"))
    boards.rows.update({reliable: [listing(1)], unavailable: TimeoutError()})
    exa_search.results = [[f"https://job-boards.greenhouse.io/{slug}/jobs/1" for slug in ("newco", "secondco")]]
    label = "discovery-2026-12-08"

    source_discovery.run_day(label, Decimal("5"))
    search, = index_rows("SELECT candidates,new_sources,pending_links FROM rolewatch_index.discovery_searches")
    assert search["candidates"] == 2 and search["new_sources"] == 1
    assert [board["url"] for board in search["pending_links"]["boards"]] == [unavailable]
    assert source_discovery.run_day(label, Decimal("5")) is None

    boards.rows[unavailable] = [listing(2)]
    boards.reads.clear()
    report = source_discovery.run_day("discovery-2026-12-09", Decimal("5"))
    assert "searches" not in report
    assert boards.reads == [unavailable]
    assert exa_search.queries == ["Newco careers"]
    assert index_rows("SELECT candidates,new_sources,pending_links FROM rolewatch_index.discovery_searches") == [
        {"candidates": 2, "new_sources": 2, "pending_links": None}]


def test_discovery_keeps_an_exact_ashby_posting_missing_from_a_known_board(boards, exa_search, monkeypatch):
    from rolewatch import source_discovery, source_http

    board = "https://api.ashbyhq.com/posting-api/job-board/acme"
    job = "https://you.ashbyhq.com/Acme/extra/application"  # the board is registered as acme
    canonical = "https://jobs.ashbyhq.com/acme/extra/application"
    with store.db(control=True) as conn:
        index_store.register_source(conn, "ashby", board, "Acme", "harvest")
    boards.rows[board] = [{"id": "listed", "title": "Listed Engineer",
                           "jobUrl": "https://jobs.ashbyhq.com/acme/listed"}]
    _plan_data_search(monkeypatch)
    exa_search.results = [[job]]
    source_discovery.run_day("discovery-exact", Decimal("0.10"), public_roles={"data engineer"})

    def fetch(url, *_args, **_kwargs):
        assert url == canonical
        return b'<script>window.__appData = {"posting":{"id":"extra","title":"Data Engineer","locationName":"Brazil","workplaceType":"Remote","descriptionHtml":"Build pipelines"}};</script>'

    monkeypatch.setattr(source_http, "fetch", fetch)
    index_crawl.crawl_subset(kinds=["ashby"])
    assert openings() == {"Data Engineer": "open", "Listed Engineer": "open"}
    assert index_rows("SELECT checked_at IS NOT NULL AS checked FROM rolewatch_index.discovery_exact_postings") == [{"checked": True}]
    index_dedup.sign_openings(lambda: None, Counter())
    with store.db(control=True) as conn:
        cycle, = index_store.pending_discovery_cycles(conn, timedelta(days=7))
        assert cycle["ready"]
        verified, _ = index_store.discovery_feedback(conn, cycle, (), 25)
        assert [row["url"] for row in verified] == [canonical.removesuffix("/application")]
    with monkeypatch.context() as m:
        def unavailable(*_a, **_k):
            raise TimeoutError

        m.setattr(source_http, "fetch", unavailable)
        index_crawl.crawl_subset(kinds=["ashby"])
    assert openings() == {"Data Engineer": "open", "Listed Engineer": "open"}

    def gone(url, *_a, **_k):
        raise HTTPError(url, 404, "Not Found", {}, None)

    monkeypatch.setattr(source_http, "fetch", gone)
    index_crawl.crawl_subset(kinds=["ashby"])
    assert openings() == {"Data Engineer": "closed", "Listed Engineer": "open"}
    assert not index_rows("SELECT posting_key FROM rolewatch_index.discovery_exact_postings")


def test_discovery_accepts_a_workday_feed_read_as_crawl_evidence(disposable_database):
    with store.db(control=True) as conn:
        source_id = index_store.register_source(conn, "workday", "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/Careers/jobs",
                                                "Acme", "discovery")
        receipt = index_store.save_discovery_search(conn, "first", "demand", "Data Engineer", [], [],
                                                     demand={"key": "group"})
        conn.execute("""UPDATE rolewatch_index.discovery_searches
                        SET source_ids=ARRAY[%s]::bigint[], pending_links=NULL WHERE id=%s""",
                     (source_id, receipt["id"]))
        assert not index_store.pending_discovery_cycles(conn, timedelta(days=7))[0]["ready"]
        conn.execute("UPDATE rolewatch_index.sources SET feed_read_at=now() WHERE id=%s", (source_id,))
        assert index_store.pending_discovery_cycles(conn, timedelta(days=7))[0]["ready"]


def test_a_rate_limited_day_fails_and_the_next_check_resumes_it(disposable_database, exa_search):
    from rolewatch import exa_client, source_discovery

    _cover_companies("First", "Second")
    exa_search.results = [[], exa_client.ExaError("Exa returned HTTP 429.", stop=True)]
    with pytest.raises(exa_client.ExaError):
        source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    assert index_rows("SELECT state FROM rolewatch_index.harvests") == [{"state": "failed"}]
    source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    assert exa_search.queries == ["First careers", "Second careers", "Second careers"]
    assert index_rows("SELECT state FROM rolewatch_index.harvests") == [{"state": "complete"}]


def test_discovery_stops_when_the_next_search_would_exceed_the_daily_budget(disposable_database, exa_search):
    from rolewatch import source_discovery

    _cover_companies("First", "Second", "Third")
    # Two $0.007 company searches fit in $0.015. The third does not.
    source_discovery.run_day("discovery-2026-12-08", Decimal("0.015"))
    assert exa_search.queries == ["First careers", "Second careers"]
    assert index_rows("SELECT reserved_dollars,spent_dollars FROM rolewatch_control.daily_budgets") == [
        {"reserved_dollars": 0, "spent_dollars": Decimal("0.014")}]
    # A day that resumes with the same budget searches no more.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.harvests SET state='failed'")
    source_discovery.run_day("discovery-2026-12-08", Decimal("0.015"))
    assert exa_search.queries == ["First careers", "Second careers"]


def test_discovery_looks_up_companies_to_cover_no_source_lists_first(boards, exa_search):
    from rolewatch import source_discovery

    _cover_companies("Initech", "ACME", "Newco")
    with store.db(control=True) as conn:
        index_store.save_coverage_scorecard(conn, "audit", {"misses": [
            {"employer": "Newco", "url": "https://job-boards.greenhouse.io/newco/jobs/3"}]})
    # The index has read Acme's board and keyed its jobs, so it lists Acme's jobs.
    boards.rows[BOARD], boards.rows[OTHER_BOARD] = [listing(1)], []
    crawl()
    index_dedup.sign_openings(lambda: None, Counter())
    initech, newco = (f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs" for slug in ("initech", "newco"))
    boards.rows[initech] = [listing(7)]
    boards.rows[newco] = [listing(3)]
    exa_search.results = [["https://job-boards.greenhouse.io/initech/jobs/7"]]
    source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    # The index already reads Acme's board, and a miss names Newco's, so only Initech costs a search.
    assert exa_search.queries == ["Initech careers"]
    assert index_rows("SELECT url FROM rolewatch_index.sources WHERE origin='discovery' ORDER BY url") == [
        {"url": initech}, {"url": newco}]
    # A paused board is no longer read, so Acme needs a lookup to find its replacement.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.sources SET state='paused' WHERE lower(employer)='acme'")
    exa_search.results = [[]]
    source_discovery.run_day("discovery-2026-12-09", Decimal("5"))
    assert exa_search.queries == ["Initech careers", "ACME careers"]


def test_discovery_looks_up_a_missed_employer_again_only_after_its_backoff(boards, exa_search, jsonld_site):
    from rolewatch import source_discovery

    jsonld_site.pages["https://initech.example/robots.txt"] = 404
    with store.db(control=True) as conn:
        index_store.save_coverage_scorecard(conn, "audit", {"misses": [
            # Initech's own site publishes no job sitemap, so only a search can find its careers page.
            {"employer": "Initech", "url": "https://initech.example/jobs/1"},
            # An ad on an aggregator's site names the aggregator, whose job sitemap holds only leads, so it still costs
            # a search.
            {"employer": "Elzinga Irnsum", "url": f"{AGGREGATOR}/vacature/hovenier/"},
            # Van der Zee's own site does, so reading it finds the source without a search.
            {"employer": "Van der Zee Logistiek", "url": f"{CAREERS}/vacatures/planner/"},
            # The index reads Acme's board, so its miss is a crawl failure and costs no search.
            {"employer": "Acme", "url": f"{ACME_JOB}9"},
            # A miss on a board the index lacks names that board, so it costs no search either.
            {"employer": "Newco", "url": "https://job-boards.greenhouse.io/newco/jobs/3"}]})
    boards.rows["https://boards-api.greenhouse.io/v1/boards/newco/jobs"] = [listing(3)]
    source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    source_discovery.run_day("discovery-2026-12-09", Decimal("5"))
    searched = ["Initech careers", "Elzinga Irnsum careers"]
    assert exa_search.queries == searched
    assert index_rows("SELECT url FROM rolewatch_index.sources WHERE origin='discovery' ORDER BY url") == [
        {"url": "https://boards-api.greenhouse.io/v1/boards/newco/jobs"},
        {"url": f"{AGGREGATOR}/job_listing-sitemap.xml"}, {"url": f"{CAREERS}/vacature-sitemap.xml"}]
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.discovery_employers SET retry_at=now()")
    source_discovery.run_day("discovery-2026-12-10", Decimal("5"))
    assert exa_search.queries == searched * 2
    assert index_rows("""SELECT attempts, retry_at > now() + interval '3 days' AS doubled
                         FROM rolewatch_index.discovery_employers WHERE employer='Initech'""") == [
        {"attempts": 2, "doubled": True}]


CAREERS = "https://werkenbij.vanderzee.nl"
AGGREGATOR = "https://dewolffwerkt.nl"


def test_jsonld_crawl_keeps_aggregator_ads_as_leads_and_checks_expiry(disposable_database, jsonld_site, monkeypatch):
    from rolewatch.boards import jsonld
    from rolewatch.source_http import ReadStopped

    careers_sitemap = f"{CAREERS}/vacature-sitemap.xml"
    aggregator_sitemap = f"{AGGREGATOR}/job_listing-sitemap.xml"
    planner = f"{CAREERS}/vacatures/planner/"
    teamleider = f"{CAREERS}/vacatures/teamleider/"
    expiring = f"{AGGREGATOR}/vacature/junior-spuiter/"
    gone = f"{AGGREGATOR}/vacature/hovenier-onderhoud/"
    unchanged = f"{AGGREGATOR}/vacature/monteur-mechanisatie/"
    ad_page = jsonld_site.pages[expiring]
    expiry = "2027-01-31"

    class Clock(datetime):
        current = datetime(2027, 1, 31, 12, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    def leads():
        return {row["url"]: row for row in index_rows("SELECT * FROM rolewatch_index.leads")}

    monkeypatch.setattr(jsonld, "datetime", Clock)
    for page in (planner, expiring):
        jsonld_site.pages[page] = jsonld_site.pages[page].replace(
            '"@type": "JobPosting"', f'"@type": "JobPosting", "validThrough": "{expiry}"')
    with store.db(control=True) as conn:
        index_store.register_source(conn, "jsonld", careers_sitemap, "Van der Zee Logistiek", "harvest")
        index_store.register_source(conn, "jsonld", aggregator_sitemap, "dewolffwerkt.nl", "harvest", aggregator=True)
    jsonld_site.pages[teamleider], answer = 503, jsonld_site.pages[teamleider]
    crawl(scope="slow")
    assert openings() == {"Chauffeur CE": "open", "Planner": "open", "Heftruckchauffeur": "open"}
    assert index_rows("SELECT retry FROM rolewatch_index.pages_without_posting WHERE key LIKE '%%/teamleider/'") == [
        {"retry": True}]
    jsonld_site.pages[teamleider] = answer
    first = leads()
    assert sorted(row["employer"] for row in first.values()) == ["Bokma Bouw & Hoveniers", "Elzinga Irnsum", "Flevo Dijkstra"]
    assert first[expiring]["valid_through"] == expiry
    assert first[expiring]["first_seen"] == first[expiring]["last_seen"] == first[expiring]["detail_read_at"]

    # Expiry makes both a known posting and a known lead due. Other leads only advance their last sighting.
    Clock.current += timedelta(days=1)
    jsonld_site.reads.clear()
    crawl(12, "slow")
    assert openings() == {"Chauffeur CE": "closed", "Planner": "closed", "Heftruckchauffeur": "open"}
    assert index_rows("SELECT state FROM rolewatch_index.sources WHERE url=%s", careers_sitemap) == [{"state": "active"}]
    reused = leads()
    assert expiring in jsonld_site.reads and expiring not in reused
    assert unchanged not in jsonld_site.reads and gone not in jsonld_site.reads
    assert reused[unchanged]["last_seen"] > first[unchanged]["last_seen"]
    assert reused[unchanged] | {"last_seen": first[unchanged]["last_seen"]} == first[unchanged]
    assert not any(url.endswith(("/magazijnmedewerker/", "/vervuld/")) for url in jsonld_site.reads)
    assert jsonld_site.reads.count(teamleider) == 1
    assert index_rows("SELECT retry FROM rolewatch_index.pages_without_posting WHERE key LIKE '%%/teamleider/'") == [
        {"retry": False}]

    # A missing schema or failed fetch keeps the last good record. An explicitly gone ad is deleted.
    jsonld_site.pages[f"{CAREERS}/vacatures/heftruckchauffeur/"] = "<html><body>Even geduld...</body></html>"
    jsonld_site.pages[gone] = 410
    jsonld_site.pages[unchanged] = 503
    monkeypatch.setattr(index_crawl, "KNOWN_DETAIL_REFRESH_AGE", timedelta(0))
    crawl(24, "slow")
    assert openings()["Heftruckchauffeur"] == "open"
    failed = leads()
    assert set(failed) == {unchanged}
    assert failed[unchanged]["last_seen"] > reused[unchanged]["last_seen"]
    assert failed[unchanged] | {"last_seen": reused[unchanged]["last_seen"]} == reused[unchanged]

    # A partial read saves the reappearing ad. The interrupted ad and the failed employer sitemap keep their state.
    jsonld_site.pages[careers_sitemap] = 503
    jsonld_site.pages[expiring] = ad_page
    jsonld_site.pages[unchanged] = ReadStopped(unchanged)
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.pages_without_posting SET checked_at=now()-interval '6 days' WHERE key=%s",
                     (first[expiring]["key"],))
    crawl(36, "slow")
    assert openings()["Heftruckchauffeur"] == "open"
    assert not index_rows("""
        SELECT 1 FROM rolewatch_index.crawl_steps step
        JOIN rolewatch_index.sources source ON source.id=step.source_id
        WHERE source.url=%s AND step.run_id=(
            SELECT id FROM rolewatch_index.crawl_runs WHERE scope='slow' ORDER BY slot DESC LIMIT 1)
    """, aggregator_sitemap)
    partial = leads()
    assert partial[unchanged] == failed[unchanged]
    revived = partial[expiring]
    assert revived["key"] == first[expiring]["key"] and revived["valid_through"] is None
    assert revived["first_seen"] == revived["detail_read_at"] > first[expiring]["first_seen"]

    # A live refresh wins over a redirect for the same key, and an old, unlisted lead is pruned.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.leads SET last_seen=now()-interval '31 days' WHERE url=%s", (unchanged,))
    redirect = expiring.replace("/junior-spuiter/", "/Junior-Spuiter/")
    jsonld_site.pages[aggregator_sitemap] = jsonld_site.pages[aggregator_sitemap].replace(unchanged, redirect)
    jsonld_site.pages[redirect] = (301, expiring)
    jsonld_site.pages[expiring] = ad_page.replace('"title": "(Junior) spuiter"', '"title": "Senior spuiter"')
    crawl(48, "slow")
    refreshed = leads()
    assert set(refreshed) == {expiring}
    assert refreshed[expiring]["title"] == "Senior spuiter"
    assert refreshed[expiring]["first_seen"] == revived["first_seen"]
    assert refreshed[expiring]["detail_read_at"] == refreshed[expiring]["last_seen"] > revived["detail_read_at"]
    assert not index_rows("SELECT key FROM rolewatch_index.pages_without_posting WHERE key=%s", revived["key"])


def test_overlapping_aggregator_crawl_keeps_confirmed_removal(disposable_database, jsonld_site, monkeypatch):
    sitemap = f"{AGGREGATOR}/job_listing-sitemap.xml"
    removed_url = f"{AGGREGATOR}/vacature/hovenier-onderhoud/"
    with store.db(control=True) as conn:
        index_store.register_source(conn, "jsonld", sitemap, "dewolffwerkt.nl", "harvest", aggregator=True)
        source = conn.execute("SELECT id,kind,url,employer AS name,aggregator FROM rolewatch_index.sources").fetchone()
    crawl(scope="slow")
    with store.db(control=True) as conn:
        older = index_store.start_crawl(conn, uuid4(), source_ids=[source["id"]])
        key = conn.execute("SELECT key FROM rolewatch_index.leads WHERE url=%s", (removed_url,)).fetchone()["key"]
    with store.db(control=True) as conn:
        newer = index_store.start_crawl(conn, uuid4(), source_ids=[source["id"]])

    older_read, newer_read = {"started": datetime.now(UTC)}, {}
    reused = index_crawl.read_source(source, outcomes=newer_read)
    assert key in {posting["key"] for posting in reused} and not newer_read["fetched"]
    jsonld_site.pages[removed_url] = 410
    monkeypatch.setattr(index_crawl, "KNOWN_DETAIL_REFRESH_AGE", timedelta(0))
    fetched = index_crawl.read_source(source, outcomes=older_read)
    assert older_read["gone"] == {key}
    index_crawl.save_read(older, source, 0, fetched, None, older_read)
    step = index_crawl.save_read(newer, source, 0, reused, None, newer_read)
    assert step["seen"] == len(reused) - 1
    assert index_rows("SELECT key FROM rolewatch_index.leads WHERE key=%s", key) == []
    assert index_rows("SELECT retry FROM rolewatch_index.pages_without_posting WHERE key=%s", key) == [{"retry": False}]


def test_aggregator_lead_migration_preserves_links_expiry_and_sightings(unmigrated_database, monkeypatch):
    from rolewatch.migrations import jsonld_sites

    target = next(number for number, migrate in store.MIGRATIONS if migrate is jsonld_sites.compact_leads)
    prior = tuple(step for step in store.MIGRATIONS if step[0] < target)
    with monkeypatch.context() as old:
        old.setattr(store, "MIGRATIONS", prior)
        store.migrate()
    sitemap = f"{AGGREGATOR}/job_listing-sitemap.xml"
    with store.db(control=True) as conn:
        index_store.register_source(conn, "jsonld", sitemap, "dewolffwerkt.nl", "harvest", aggregator=True)
        source_id = conn.execute("SELECT id FROM rolewatch_index.sources WHERE url=%s", (sitemap,)).fetchone()["id"]
        for key, expiry in (("dated", "2027-01-31"), ("timed", "2027-01-31T12:30:00+01:00"), ("invalid", 20270131)):
            posting = {"key": key, "url": f"{AGGREGATOR}/{key}", "company": "Employer", "title": "Engineer",
                       "application_url": "https://employer.example/apply", "description": "Old payload",
                       "raw": {"jobPosting": {"validThrough": expiry}}}
            conn.execute("""
                INSERT INTO rolewatch_index.leads (source_id,key,url,employer,title,posting,
                                                  first_seen,last_seen,detail_read_at)
                VALUES (%s,%s,%s,%s,%s,%s,now()-interval '3 days',now()-interval '1 day',now()-interval '2 days')
            """, (source_id, key, posting["url"], posting["company"], posting["title"], Jsonb(posting)))

    stable = "source_id,key,url,employer,title,first_seen,last_seen,detail_read_at"
    before = index_rows(f"SELECT {stable} FROM rolewatch_index.leads ORDER BY key")
    assert store.migrate() == len(store.MIGRATIONS) - len(prior)
    after = index_rows(f"SELECT {stable},application_url,valid_through FROM rolewatch_index.leads ORDER BY key")
    assert after == [row | {"application_url": "https://employer.example/apply", "valid_through": expiry}
                     for row, expiry in zip(before, ("2027-01-31", None, "2027-01-31T12:30:00+01:00"), strict=True)]


def test_wdc_harvest_registers_job_sitemaps_and_records_blocked_sites(disposable_database, jsonld_site, monkeypatch):
    from rolewatch import index_harvest

    jsonld_site.pages["https://geblokkeerd.nl/robots.txt"] = 403
    monkeypatch.setattr(index_harvest, "wdc_domains", lambda release: [
        "werkenbij.vanderzee.nl", "dewolffwerkt.nl", "geblokkeerd.nl", "indeed.co.uk", "myworkdayjobs.com", "co.uk"])
    assert index_harvest.run_harvest("WDC-2024-12") == {"jsonld": {
        "candidates": 3, "validated": 2, "new": 2, "blocked": 1}}
    assert index_rows("SELECT url,employer,aggregator FROM rolewatch_index.sources ORDER BY url") == [
        {"url": f"{AGGREGATOR}/job_listing-sitemap.xml", "employer": "dewolffwerkt.nl", "aggregator": True},
        {"url": f"{CAREERS}/vacature-sitemap.xml", "employer": "Van der Zee Logistiek", "aggregator": False}]
    assert index_rows("SELECT url,reason FROM rolewatch_index.harvest_rejections") == [
        {"url": "https://geblokkeerd.nl", "reason": "blocked"}]
    # A registered site is validated again, so a job sitemap it adds is found, and its known ones are not repeated.
    assert index_harvest.harvest("WDC-2024-12")["jsonld"] == {"candidates": 3, "validated": 2, "new": 0,
                                                              "rejected_earlier": 1}
    # Until the harvest completes, a restart skips the sites it validated, whose sources are sitemap URLs.
    assert index_harvest.harvest("WDC-2024-12")["jsonld"] == {"candidates": 3, "decided_earlier": 2,
                                                              "rejected_earlier": 1}


def test_source_discovery_eval_scores_what_a_normal_crawl_of_the_discovered_sources_saves(jsonld_site, monkeypatch):
    import os

    from rolewatch import source_discovery
    from rolewatch.evals.targets import source_discovery as evaluation

    def discovered(label, _budget, **_):
        with store.db(control=True) as conn:
            assert [brief["titles"] for brief in store.active_discovery_criteria(conn)] == [["Planner"]]
            index_store.register_source(conn, "jsonld", f"{CAREERS}/vacature-sitemap.xml", "Van der Zee Logistiek",
                                        "discovery")
            index_store.register_source(conn, "jsonld", f"{AGGREGATOR}/job_listing-sitemap.xml", "dewolffwerkt.nl",
                                        "discovery", aggregator=True)
        return {"jsonld": {"new": 2}}  # The planner had no searches to run.

    monkeypatch.setenv("ROLEWATCH_EVAL_DB_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    monkeypatch.setattr(source_discovery, "run_day", discovered)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)  # The crawl would otherwise dedup and embed for real.
    settled = []
    monkeypatch.setattr(index_dedup, "dedup_new_openings", lambda check: settled.append(check) or {})
    snapshot = {"registry": [], "rejections": [], "misses": [],
                "search_briefs": {"logistics": {"titles": ["Planner"], "residence": "NL", "skills": ["logistics"]}},
                "references": [
        {"sample": "audit", "url": f"{CAREERS}/vacatures/planner/", "employer": "Van der Zee Logistiek",
         "title": "Planner", "location": "", "matching_briefs": ["logistics"]},
        {"sample": "audit", "url": "https://elzinga.example/jobs/1", "employer": "Elzinga Irnsum",
         "title": "Hovenier", "location": ""}]}
    output = evaluation.run({"input": {"budget_usd": "1", "snapshot": snapshot}})
    # An aggregator's ads are leads, not openings, and cover no reference.
    assert {key: output[key] for key in ("searches", "sources_added", "openings", "leads", "misses_covered")} == {
        "searches": 0, "sources_added": 2, "openings": 3, "leads": 3,
        "misses_covered": {"audit": {"references": 2, "covered": 1}}}
    assert output["demand_openings"] == output["demand_briefs_reached"] == 1


def test_extractor_drift_queues_replacement_and_rejects_a_still_live_missing_opening(
    disposable_database, monkeypatch,
):
    from rolewatch import extracted

    root, employer = "https://acme-careers.com/", "Acme"
    listing_url = root + "careers"
    urls = [f"{listing_url}/{i}" for i in range(1, 4)]
    pages = {url: f'<header>Acme</header><h1>Engineer {i}</h1><p>Build data tools.</p>'
                  '<a class="apply" href="/apply">Apply</a>' for i, url in enumerate(urls, 1)}
    original = '<ul>' + ''.join(f'<li><a href="{url}">Engineer {i}</a></li>'
                                for i, url in enumerate(urls, 1)) + '</ul>'
    pages[listing_url] = original
    spec = extracted.ExtractorSpec.model_validate({
        "listing_url": listing_url,
        "listing": {"format": "html", "script": None, "rows": "li", "url": "a", "title": "a", "next": None},
        "detail": {"format": "html", "script": None, "title": "h1", "location": None,
                   "description": "p", "apply": ".apply"},
    })
    def invoke_writer(*_args):
        call = paid_usage.reserve_call("openai", Decimal("0.0001"))
        paid_usage.record_usage(call, estimated_dollars=Decimal("0.00001"))
        return spec

    write_spec = Mock(side_effect=invoke_writer)

    def read_page(_site, url):
        if url in pages:
            page = pages[url]
            return page if isinstance(page, extracted.PageSample) else extracted.PageSample(url=url, body=page)
        raise HTTPError(url, 404, "Gone", None, None)

    monkeypatch.setattr(extracted.PublicSite, "read", read_page)
    monkeypatch.setattr(extracted, "write_spec", write_spec)
    monkeypatch.setattr(index_crawl, "model_configured", lambda: True)
    monkeypatch.setenv("EXTRACTOR_WRITER_DAILY_USD", "1")
    with store.db(control=True) as conn:
        index_store.record_harvested_board(conn, "discovery", {"kind": "jsonld", "url": root.rstrip("/")},
                                          "invalid", "discovery")
        index_store.record_employer_lookups(conn, [{"key": "acme", "employer": employer, "url": urls[0]}], (1, 7))
        assert index_store.queue_extractors(conn, []) == 1
        assert index_store.queue_extractors(conn, []) == 0
    row, = index_rows("SELECT id FROM rolewatch_index.sources WHERE kind='extracted'")
    source_id = row["id"]

    _, onboarded = index_crawl.crawl_subset(source_ids=[source_id])
    assert onboarded["extractor_specs_accepted"] == 1
    expected = {f"Engineer {i}": "open" for i in range(1, 4)}
    assert openings() == expected
    original_detail = pages[urls[0]]
    pages[urls[0]] = original_detail.replace("<h1>", '<div role="heading">').replace("</h1>", "</div>")
    with monkeypatch.context() as refresh:
        refresh.setattr(index_crawl, "KNOWN_DETAIL_REFRESH_AGE", timedelta(0))
        _, changed_detail = index_crawl.crawl_subset(source_ids=[source_id])
    assert (changed_detail["extractor_drifted"], changed_detail["closed"]) == (1, 0)
    assert openings() == expected

    pages[urls[0]] = original_detail
    _, reused = index_crawl.crawl_subset(source_ids=[source_id])
    assert (reused["seen"], reused["new_versions"], reused["detail_reads"]) == (3, 0, 0)
    with store.db(control=True) as conn:
        assert all("description" not in posting
                   for posting in index_store.known_postings(conn, {"id": source_id}).values())
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.posting_versions WHERE description_digest=%s",
                      index_text.digest("Build data tools.")) == [{"n": 3}]
    assert write_spec.call_count == 1

    pages[listing_url] = '<ul>' + ''.join(f'<li><a href="{url}">Engineer {i}</a></li>'
                                         for i, url in enumerate(urls[:1], 1)) + '</ul>'
    _, drifted = index_crawl.crawl_subset(source_ids=[source_id])
    assert (drifted["extractor_drifted"], drifted["closed"]) == (1, 0)
    assert openings() == expected

    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.extractors SET generate_after=now()")
    _, rejected = index_crawl.crawl_subset(source_ids=[source_id])
    assert (rejected["extractor_specs_accepted"], rejected["closed"], write_spec.call_count) == (0, 0, 2)
    assert openings() == expected
    assert index_rows("SELECT spec,needs_generation FROM rolewatch_index.extractors") == [
        {"spec": spec.model_dump(), "needs_generation": True}
    ]

    assert index_rows("SELECT consecutive_failures FROM rolewatch_index.sources WHERE kind='extracted'") == [
        {"consecutive_failures": 1},
    ]

    # The next read sees a normal empty listing, one gone page, one filled notice and one redirect.
    pages[listing_url] = "<main>No open roles</main>"
    del pages[urls[0]]
    pages[urls[1]] = "<header>Acme</header><h1>This role has been filled</h1>"
    pages[urls[2]] = extracted.PageSample(url=listing_url, body=pages[listing_url])
    _, settled = index_crawl.crawl_subset(source_ids=[source_id])
    assert (settled["extractor_specs_accepted"], settled["closed"], write_spec.call_count) == (0, 3, 2)
    assert openings() == dict.fromkeys(expected, "closed")
    pages[listing_url] = original
    pages[urls[0]] = "<header>Acme</header><h1>Engineer 1</h1><p>Build data tools.</p>"
    _, reopened = index_crawl.crawl_subset(source_ids=[source_id])
    assert reopened["seen"] == 1
    assert openings() == {"Engineer 1": "open", "Engineer 2": "closed", "Engineer 3": "closed"}

    # A static shell pauses this source and preserves the last known posting.
    pages[listing_url] = '<main id="root"></main><script src="/jobs.js"></script>'
    _, shell = index_crawl.crawl_subset(source_ids=[source_id])
    assert (shell["extractor_empty_shells"], shell["closed"], write_spec.call_count) == (1, 0, 2)
    assert index_rows("SELECT state FROM rolewatch_index.sources WHERE kind='extracted'") == [{"state": "paused"}]
    assert openings()["Engineer 1"] == "open"


def test_extractor_writes_reject_an_outdated_snapshot_and_ignore_skipped_generation(disposable_database):
    root = "https://careers.acme.com/"
    job_url = root + "jobs/1"
    older, newer = datetime.now(UTC) - timedelta(seconds=1), datetime.now(UTC)
    with store.db(control=True) as conn:
        index_store.record_harvested_board(conn, "discovery", {"kind": "jsonld", "url": root.rstrip("/")},
                                          "invalid", "discovery")
        index_store.queue_extractors(conn, [{"url": job_url, "employer": "Acme"}])
        source = conn.execute("SELECT id,kind FROM rolewatch_index.sources WHERE kind='extracted'").fetchone()
        assert root not in index_store.employer_source_urls(conn)
        first = index_store.start_crawl(conn, uuid4(), source_ids=[source["id"]])
    with store.db(control=True) as conn:
        second = index_store.start_crawl(conn, uuid4(), source_ids=[source["id"]])
        assert index_store.claim_extractor_generation(conn, source["id"], None)
        assert not index_store.claim_extractor_generation(conn, source["id"], None)

    index_store.record_source_read(second, source, [], complete=False, started=newer, generation_deferred=True)
    with store.db(control=True) as conn:
        stale = index_store.start_crawl(conn, uuid4(), source_ids=[source["id"]])
    posting = {"key": "web:" + job_url, "url": job_url, "title": "Engineer", "company": "Acme",
               "description": "Build data tools.", "raw": {}}
    step = index_store.record_source_read(first, source, [posting], complete=True, started=older,
                                          extractor_spec={"listing_url": root})
    assert step["new_openings"] == 1
    superseded = index_store.record_source_read(stale, source, [], complete=True, started=newer, gone=[posting["key"]])
    assert superseded["closed"] == 0
    assert openings() == {"Engineer": "open"}
    with store.db(control=True) as conn:
        assert index_store.extractor_state(conn, source["id"])["read_started_at"] == older
        assert root in index_store.employer_source_urls(conn)


def test_pending_extractor_keeps_fresh_alternatives_to_its_expired_sample(disposable_database):
    root = "https://careers.acme.com/"
    limit = index_store.EXTRACTOR_SAMPLE_URLS
    expired = [root + f"jobs/{i}" for i in range(2 * limit)]
    fresh = root + "jobs/new"
    with store.db(control=True) as conn:
        index_store.record_harvested_board(conn, "discovery", {"kind": "jsonld", "url": root.rstrip("/")},
                                          "invalid", "discovery")
        old_misses = [{"url": job, "employer": "Acme"} for job in expired]
        assert index_store.queue_extractors(conn, old_misses) == 1
        misses = [*old_misses, {"url": fresh, "employer": "Acme"}]
        source_id = conn.execute("SELECT id FROM rolewatch_index.sources WHERE url=%s", (root,)).fetchone()["id"]
        assert index_store.queue_extractors(conn, misses) == 0
        assert index_store.extractor_state(conn, source_id)["sample_urls"] == expired[limit:]
        assert index_store.queue_extractors(conn, misses) == 0
        assert index_store.extractor_state(conn, source_id)["sample_urls"] == [fresh, *expired[:limit - 1]]
