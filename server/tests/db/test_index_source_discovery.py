import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from rolewatch import index_crawl, index_dedup, index_store, paid_usage, store
from rolewatch.boards import workday
from rolewatch.config import LOCAL_WORKSPACE_ID
from tests.index_fixtures import ACME_JOB, crawl, index_rows, listing, openings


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
        probed.extend(urls)
        yield "nvidia.wd5.myworkdayjobs.com", [site("External"), site("University")]

    monkeypatch.setattr(index_harvest, "captured_urls", lambda *_: iter(captured))
    monkeypatch.setattr(workday, "tenant_sites", tenant_sites)
    # A landing page alone names the tenant too.
    assert index_harvest.harvest("CC-MAIN-2026-47") == {"workday": {"candidates": 2, "validated": 2, "new": 2}}
    assert probed == captured[:1] and boards.reads == []  # One URL per host.
    assert index_rows("SELECT url,state FROM rolewatch_index.sources WHERE origin='harvest' ORDER BY url") == [
        {"url": site("External"), "state": "active"}, {"url": site("University"), "state": "active"}]


@pytest.fixture
def exa_search(monkeypatch):
    """Answer each Exa search from a queue of result URLs, billed at its worst case, and plan the given queries."""
    from rolewatch import exa_client, source_discovery

    state = SimpleNamespace(results=[], queries=[], plans=[])

    def answer(request, endpoint, error_type, *, step):
        payload = json.loads(request.data)
        state.queries.append(payload["query"])
        urls = state.results.pop(0) if state.results else []
        if isinstance(urls, Exception):
            raise urls
        return json.dumps({"results": [{"url": url} for url in urls],
                           "costDollars": {"total": 0.007 + 0.001 * (payload["numResults"] - 10)}}).encode()

    monkeypatch.setenv("EXA_API_KEY", "test")
    monkeypatch.setattr(exa_client, "_read_body", answer)
    monkeypatch.setattr(source_discovery, "plan_queries", lambda: state.plans.pop(0) if state.plans else [])
    return state


def test_discovery_registers_a_searched_board_only_after_a_read_and_records_what_each_search_added(boards, exa_search):
    from rolewatch import source_discovery

    board = "https://boards-api.greenhouse.io/v1/boards/{}/jobs".format
    boards.rows |= {board("newco"): [listing(1)], board("gone"): HTTPError(board("gone"), 404, "Not Found", {}, None)}
    exa_search.plans = [[{"query": "Pflegefachkraft Stellenangebot", "scope": "ats"},
                         {"query": "vaga analista financeiro", "scope": "ats"}]]
    exa_search.results = [[f"{ACME_JOB}1", "https://job-boards.greenhouse.io/newco/jobs/1"],
                          ["https://job-boards.greenhouse.io/gone/jobs/2", "https://job-boards.greenhouse.io/newco/jobs/4"]]
    report = source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    assert report["greenhouse"] == {"candidates": 3, "known": 1, "validated": 1, "new": 1, "not_found": 1}
    assert index_rows("SELECT url FROM rolewatch_index.sources WHERE origin='discovery'") == [{"url": board("newco")}]
    assert index_rows("SELECT query,candidates,new_sources FROM rolewatch_index.discovery_searches ORDER BY id") == [
        {"query": "Pflegefachkraft Stellenangebot", "candidates": 2, "new_sources": 1},
        # A source two searches name is credited only to the first.
        {"query": "vaga analista financeiro", "candidates": 2, "new_sources": 0}]
    # A finished day does not run again.
    assert source_discovery.run_day("discovery-2026-12-08", Decimal("5")) is None


def test_a_rate_limited_day_fails_and_the_next_check_resumes_it(disposable_database, exa_search):
    from rolewatch import exa_client, source_discovery

    exa_search.plans = [[{"query": "first", "scope": "ats"}, {"query": "second", "scope": "ats"}],
                        [{"query": "second", "scope": "ats"}]]
    exa_search.results = [[], exa_client.ExaError("Exa returned HTTP 429.", stop=True)]
    with pytest.raises(exa_client.ExaError):
        source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    assert index_rows("SELECT state FROM rolewatch_index.harvests") == [{"state": "failed"}]
    source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    assert exa_search.queries == ["first", "second", "second"]
    assert index_rows("SELECT state FROM rolewatch_index.harvests") == [{"state": "complete"}]


def test_discovery_stops_when_the_next_search_would_exceed_the_daily_budget(disposable_database, exa_search):
    from rolewatch import source_discovery

    exa_search.plans = [[{"query": f"query {number}", "scope": "ats"} for number in range(5)]] * 3
    # Each search reserves $0.097. Two fit in $0.25. Spend settles at the billed cost, so the third does not fit.
    source_discovery.run_day("discovery-2026-12-08", Decimal("0.25"))
    assert exa_search.queries == ["query 0", "query 1"]
    assert index_rows("SELECT reserved_dollars,spent_dollars FROM rolewatch_control.daily_budgets") == [
        {"reserved_dollars": 0, "spent_dollars": Decimal("0.194")}]
    # A day that resumes with the same budget searches no more.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.harvests SET state='failed'")
    source_discovery.run_day("discovery-2026-12-08", Decimal("0.25"))
    assert exa_search.queries == ["query 0", "query 1"]


def test_discovery_looks_up_preferred_employers_no_source_names_first(boards, exa_search):
    from rolewatch import source_discovery

    store.migrate(provision_local=True)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("""UPDATE profile SET data=jsonb_set(data,'{criteria}',%s)""",
                     (Jsonb({"preferred_employers": ["Initech", "ACME", "Newco"]}),))
    with store.db(control=True) as conn:
        index_store.save_coverage_scorecard(conn, "audit", {"misses": [
            {"employer": "Newco", "url": "https://job-boards.greenhouse.io/newco/jobs/3"}]})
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


def test_jsonld_crawl_closes_expired_postings_skips_pages_without_one_and_keeps_aggregator_ads_as_leads(
    disposable_database, jsonld_site, monkeypatch,
):
    from rolewatch.boards import jsonld

    planner = f"{CAREERS}/vacatures/planner/"
    jsonld_site.pages[planner] = jsonld_site.pages[planner].replace('"title": "Planner"',
                                                        '"title": "Planner", "validThrough": "2027-01-31"')
    with store.db(control=True) as conn:
        index_store.register_source(conn, "jsonld", f"{CAREERS}/vacature-sitemap.xml", "Van der Zee Logistiek",
                                    "harvest")
        index_store.register_source(conn, "jsonld", f"{AGGREGATOR}/job_listing-sitemap.xml", "dewolffwerkt.nl",
                                    "harvest", aggregator=True)
    teamleider = f"{CAREERS}/vacatures/teamleider/"
    jsonld_site.pages[teamleider], answer = 503, jsonld_site.pages[teamleider]
    crawl(scope="slow")
    assert openings() == {"Chauffeur CE": "open", "Planner": "open", "Heftruckchauffeur": "open"}
    # A page that failed in passing is retried by the next crawl, unlike a page without a posting.
    assert index_rows("SELECT retry FROM rolewatch_index.pages_without_posting WHERE key LIKE '%%/teamleider/'") == [
        {"retry": True}]
    jsonld_site.pages[teamleider] = answer
    assert [row["employer"] for row in index_rows("SELECT employer FROM rolewatch_index.leads ORDER BY employer")] == [
        "Bokma Bouw & Hoveniers", "Elzinga Irnsum", "Flevo Dijkstra"]

    # Past their validThrough, known postings are read again and close, even when they are most of the site.
    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 2, 1, tzinfo=tz)

    monkeypatch.setattr(jsonld, "datetime", Later)
    jsonld_site.reads.clear()
    crawl(12, "slow")
    assert openings() == {"Chauffeur CE": "closed", "Planner": "closed", "Heftruckchauffeur": "open"}
    assert index_rows("SELECT state FROM rolewatch_index.sources WHERE url=%s",
                      f"{CAREERS}/vacature-sitemap.xml") == [{"state": "active"}]
    # Known leads and pages found without a posting are not read again.
    assert not [url for url in jsonld_site.reads if url.startswith(f"{AGGREGATOR}/vacature/")
                or url.endswith(("/magazijnmedewerker/", "/vervuld/"))]
    assert jsonld_site.reads.count(teamleider) == 1
    assert index_rows("SELECT retry FROM rolewatch_index.pages_without_posting WHERE key LIKE '%%/teamleider/'") == [
        {"retry": False}]

    # A known page that answers without its markup keeps its opening, and a gone aggregator ad drops its lead.
    jsonld_site.pages[f"{CAREERS}/vacatures/heftruckchauffeur/"] = "<html><body>Even geduld...</body></html>"
    gone_ad = sorted(url for url in jsonld_site.pages if url.startswith(f"{AGGREGATOR}/vacature/"))[0]
    jsonld_site.pages[gone_ad] = 410
    monkeypatch.setattr(index_crawl, "KNOWN_DETAIL_REFRESH_AGE", timedelta(0))
    crawl(24, "slow")
    assert openings()["Heftruckchauffeur"] == "open"
    assert len(index_rows("SELECT key FROM rolewatch_index.leads")) == 2

    # A failed sitemap read closes nothing.
    jsonld_site.pages[f"{CAREERS}/vacature-sitemap.xml"] = 503
    crawl(36, "slow")
    assert openings()["Heftruckchauffeur"] == "open"


def test_aggregator_leads_keep_the_last_good_detail_across_crawls(disposable_database, jsonld_site, monkeypatch):
    from rolewatch.boards import jsonld
    from rolewatch.source_http import ReadStopped

    sitemap = f"{AGGREGATOR}/job_listing-sitemap.xml"
    ad = f"{AGGREGATOR}/vacature/junior-spuiter/"
    other = f"{AGGREGATOR}/vacature/hovenier-onderhoud/"
    original = jsonld_site.pages[ad]
    expiry = "2027-01-31"
    expiring = original.replace('"@type": "JobPosting"', f'"@type": "JobPosting", "validThrough": "{expiry}"')

    class Clock(datetime):
        current = datetime(2027, 1, 31, 12, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    monkeypatch.setattr(jsonld, "datetime", Clock)
    with store.db(control=True) as conn:
        index_store.register_source(conn, "jsonld", sitemap, "dewolffwerkt.nl", "harvest", aggregator=True)

    def saved_ad():
        return next(iter(index_rows("SELECT * FROM rolewatch_index.leads WHERE url=%s", ad)), None)

    jsonld_site.pages[ad] = expiring
    crawl(0, "slow")
    first = saved_ad()
    assert first["valid_through"] == expiry
    assert first["first_seen"] == first["last_seen"] == first["detail_read_at"]

    jsonld_site.reads.clear()
    crawl(12, "slow")
    reused = saved_ad()
    assert ad not in jsonld_site.reads
    assert reused["last_seen"] > first["last_seen"]
    assert reused | {"last_seen": first["last_seen"]} == first

    jsonld_site.pages[sitemap], listing_page = 503, jsonld_site.pages[sitemap]
    crawl(24, "slow")
    assert saved_ad() == reused
    jsonld_site.pages[sitemap] = listing_page

    # A partial crawl saves a fetched ad but leaves an interrupted ad's sighting and details alone.
    monkeypatch.setattr(index_crawl, "KNOWN_DETAIL_REFRESH_AGE", timedelta(0))
    jsonld_site.pages[other], other_page = ReadStopped(other), jsonld_site.pages[other]
    before_partial = index_rows("SELECT * FROM rolewatch_index.leads WHERE url=%s", other)
    jsonld_site.pages[ad] = expiring.replace('"title": "(Junior) spuiter"', '"title": "Senior spuiter"')
    crawl(36, "slow")
    refreshed = saved_ad()
    assert refreshed["title"] == "Senior spuiter"
    assert refreshed["first_seen"] == first["first_seen"]
    assert refreshed["detail_read_at"] == refreshed["last_seen"] > reused["detail_read_at"]
    assert index_rows("SELECT * FROM rolewatch_index.leads WHERE url=%s", other) == before_partial
    jsonld_site.pages[other] = other_page

    jsonld_site.pages[ad] = 503
    crawl(48, "slow")
    failed = saved_ad()
    assert failed["last_seen"] > refreshed["last_seen"]
    assert failed | {"last_seen": refreshed["last_seen"]} == refreshed

    # Expiry alone makes the lead due. A confirmed expired ad is removed and its page is cached.
    monkeypatch.setattr(index_crawl, "KNOWN_DETAIL_REFRESH_AGE", timedelta(days=5))
    Clock.current += timedelta(days=1)
    jsonld_site.pages[ad] = expiring
    crawl(60, "slow")
    assert saved_ad() is None
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.pages_without_posting SET checked_at=now()-interval '6 days' WHERE key=%s",
                     (first["key"],))
        conn.execute("UPDATE rolewatch_index.leads SET last_seen=now()-interval '31 days' WHERE url=%s", (other,))
    jsonld_site.pages[sitemap] = listing_page.replace(f"<loc>{other}</loc>", f"<loc>{ad}</loc>")
    jsonld_site.pages[ad] = original
    crawl(72, "slow")
    reappeared = saved_ad()
    assert reappeared["key"] == first["key"]
    assert reappeared["first_seen"] == reappeared["last_seen"] == reappeared["detail_read_at"] > first["first_seen"]
    assert reappeared["valid_through"] is None
    assert index_rows("SELECT key FROM rolewatch_index.leads WHERE url=%s", other) == []
    assert openings() == {}


def test_aggregator_lead_migration_preserves_links_expiry_and_sightings(unmigrated_database, monkeypatch):
    prior = tuple(step for step in store.MIGRATIONS if step[0] < 55)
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

    stable = "SELECT source_id,key,url,employer,title,first_seen,last_seen,detail_read_at FROM rolewatch_index.leads ORDER BY key"
    before = index_rows(stable)
    assert store.migrate() == len(store.MIGRATIONS) - len(prior)
    assert index_rows(stable) == before
    with store.db(control=True) as conn:
        known = index_store.known_postings(conn, {"id": source_id, "aggregator": True})
    for key, expiry in (("dated", "2027-01-31"), ("timed", "2027-01-31T12:30:00+01:00"), ("invalid", None)):
        assert known[key] == {"key": key, "url": f"{AGGREGATOR}/{key}", "company": "Employer", "title": "Engineer",
                              "application_url": "https://employer.example/apply",
                              "raw": {"jobPosting": {"validThrough": expiry}}}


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


def test_source_discovery_eval_scores_what_a_normal_crawl_of_the_discovered_sources_saves(jsonld_site, monkeypatch):
    import os

    from rolewatch import source_discovery
    from rolewatch.evals.targets import source_discovery as evaluation

    def discovered(label, _budget):
        with store.db(control=True) as conn:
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
    snapshot = {"registry": [], "rejections": [], "misses": [], "references": [
        {"sample": "audit", "url": f"{CAREERS}/vacatures/planner/", "employer": "Van der Zee Logistiek",
         "title": "Planner", "location": ""},
        {"sample": "audit", "url": "https://elzinga.example/jobs/1", "employer": "Elzinga Irnsum",
         "title": "Hovenier", "location": ""}]}
    output = evaluation.run({"input": {"budget_usd": "1", "snapshot": snapshot}})
    # An aggregator's ads are leads, not openings, and cover no reference.
    assert {key: output[key] for key in ("searches", "sources_added", "openings", "leads", "misses_covered")} == {
        "searches": 0, "sources_added": 2, "openings": 3, "leads": 3,
        "misses_covered": {"audit": {"references": 2, "covered": 1}}}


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
    index_crawl.crawl_subset(source_ids=[source_id])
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
