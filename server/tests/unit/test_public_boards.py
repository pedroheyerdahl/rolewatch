import json
from contextlib import nullcontext
from contextvars import ContextVar
from collections import defaultdict, deque
from concurrent.futures import CancelledError
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from html import escape
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from rolewatch import collector, source_http, telemetry
from rolewatch.boards import (ADAPTERS, INDEX_ONLY_KINDS, PUBLIC_JOB_DOMAINS, application, ats_lead,
                              canonical_ats_url, jobtech, jsonld, posting_employment, posting_key, structured_source_facts,
                              validate_source, watchable_board, workday)
from rolewatch.boards.career import structured_salary
from rolewatch.boards.common import pages
from tests.saved_feeds import ATS_FEEDS, saved_feed


def source(url):
    board, req = ats_lead(url)
    return board, posting_key(board["kind"], board["url"], req)


@pytest.fixture
def workday_http(monkeypatch):
    now = [100.0]
    calls = []
    responses = deque()

    def advance(seconds):
        now[0] += seconds

    def open_request(request, *, timeout):
        calls.append((request.host, request.get_method(), now[0]))
        response = responses.popleft()
        if isinstance(response, dict):
            raise HTTPError(request.full_url, 429, "Too Many Requests", response, BytesIO())
        return BytesIO(response if response is not None else b"{}")

    monkeypatch.setattr(source_http.OPENER, "open", open_request)
    monkeypatch.setattr(workday, "monotonic", lambda: now[0])
    monkeypatch.setattr(source_http, "time", lambda: 0)
    monkeypatch.setattr(workday, "sleep", advance)
    monkeypatch.setattr(workday, "_workday_ready_at", defaultdict(float))
    monkeypatch.setattr(workday, "_lane_ready_at", defaultdict(float))
    monkeypatch.setattr(source_http, "PROXY_OPENERS", (SimpleNamespace(open=open_request),))  # One proxied lane.
    return responses, calls, advance


_WORKDAY_LIST = "https://first.wd1.myworkdayjobs.com/wday/cxs/first/Careers/jobs"
_WORKDAY_DETAIL = "https://other.wd3.myworkdayjobs.com/wday/cxs/other/Careers/job/Engineer_JR123"
_ASHBY_LIST = "https://api.ashbyhq.com/posting-api/job-board/sample"


@pytest.mark.parametrize("cancel_during", ["listings", "details"])
def test_cancelled_workday_collection_stops_sending_requests(workday_http, cancel_during):
    responses, calls, _ = workday_http
    expected_methods = ["POST"] if cancel_during == "listings" else ["POST", "GET"]
    total = 40 if cancel_during == "listings" else 12
    responses.append(json.dumps({"total": total, "jobPostings": [
        {"externalPath": f"/job/Engineer_JR{index}", "title": "Engineer"} for index in range(min(total, 20))
    ]}).encode())
    if cancel_during == "details":
        responses.append(b'{"jobPostingInfo":{"jobReqId":"JR1","title":"Engineer","jobDescription":"Build pipelines."}}')

    def check_cancelled():
        if len(calls) >= len(expected_methods):
            raise CancelledError

    board, _ = source("https://first.wd1.myworkdayjobs.com/Careers/job/Engineer_JR1")
    (_, _, _, failure), = collector.collect_boards([(board, {})], collector.collect, check_cancelled=check_cancelled)
    assert isinstance(failure, CancelledError)
    assert [method for _, method, _ in calls] == expected_methods


@pytest.mark.parametrize("retry_after", ["7", "Thu, 01 Jan 1970 00:00:07 GMT"])
def test_workday_retries_then_paces_requests_across_tenants(workday_http, retry_after):
    responses, calls, _ = workday_http
    responses.extend([{"Retry-After": retry_after}, None, None])

    assert workday.fetch_json(_WORKDAY_LIST, {"offset": 20}) == {}
    assert workday.fetch_json(_WORKDAY_DETAIL) == {}
    assert calls == [
        ("first.wd1.myworkdayjobs.com", "POST", 100.0),
        ("first.wd1.myworkdayjobs.com", "POST", 107.0),
        ("other.wd3.myworkdayjobs.com", "GET", 107.5),
    ]


def test_cancelled_workday_cooldown_does_not_send_a_retry(workday_http, monkeypatch):
    responses, calls, advance = workday_http
    responses.extend([{"Retry-After": "50"}, b'{"total":0,"jobPostings":[]}'])
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        advance(seconds)

    def check_cancelled():
        if sleeps:
            raise CancelledError

    monkeypatch.setattr(workday, "sleep", sleep)
    board, _ = source("https://first.wd1.myworkdayjobs.com/Careers/job/Engineer_JR1")
    (_, _, _, failure), = collector.collect_boards([(board, {})], collector.collect, check_cancelled=check_cancelled)
    assert isinstance(failure, CancelledError)
    assert len(calls) == 1
    assert 0 < sum(sleeps) <= 1


@pytest.mark.parametrize(("rate_limits", "request_times", "cooldown"), [
    ([{}, {}], [100.0, 105.0], 60),
    ([{"Retry-After": "120"}], [100.0], 120),
], ids=["repeated-429s", "long-retry-after"])
def test_workday_cooldown_pauses_only_the_throttled_tenant(workday_http, rate_limits, request_times, cooldown):
    responses, calls, advance = workday_http
    responses.extend([*rate_limits, None, None, None])

    with pytest.raises(HTTPError, match="Workday rate limited") as initial:
        workday.fetch_json(_WORKDAY_LIST)
    assert initial.value.code == 429
    assert [at for _, _, at in calls] == request_times
    # Another tenant on the same egress waits only for the lane's request interval.
    assert workday.fetch_json(_WORKDAY_DETAIL) == {}
    assert calls[-1] == ("other.wd3.myworkdayjobs.com", "GET", request_times[-1] + 0.5)
    assert source_http.fetch_json(_ASHBY_LIST) == {}
    advance(cooldown - 2)
    with pytest.raises(HTTPError, match="Workday rate limited"):
        workday.fetch_json(_WORKDAY_LIST)
    advance(2)
    assert workday.fetch_json(_WORKDAY_LIST) == {}
    assert calls[-1][0] == "first.wd1.myworkdayjobs.com"


def test_workday_pacing_owns_the_backoff_and_a_direct_read_cools_every_tenant(workday_http, monkeypatch):
    responses, calls, _ = workday_http
    monkeypatch.setattr(source_http, "PROXY_OPENERS", ())  # Direct reads share one IP.
    slots = []
    monkeypatch.setattr(source_http, "request_slot", ContextVar("slot", default=lambda url: slots.append(url) or nullcontext()))
    responses.extend([{"Retry-After": "60"}, None])

    with pytest.raises(HTTPError, match="Workday rate limited"):
        workday.fetch_json(_WORKDAY_LIST)
    with pytest.raises(HTTPError, match="Workday rate limited"):
        workday.fetch_json(_WORKDAY_DETAIL)
    assert len(calls) == 1 and not slots  # The crawl's host slot never wrapped a Workday read.


def test_workday_cooldown_defers_only_the_throttled_tenant(workday_http, monkeypatch, capsys):
    responses, calls, _ = workday_http
    cooldown = {"Retry-After": "60"}
    opening = b'{"jobPostingInfo":{"jobReqId":"JR1","title":"Engineer","jobDescription":"Build pipelines."}}'
    responses.extend([cooldown, opening, opening, opening, cooldown])
    checks = []
    for index in range(4):
        url = f"https://fixture{index}.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1"
        checks.append((source(url)[0], {"exact_urls": [url]}))
    # A different provider starts once a Workday check ends, while the others still run, so it answers on its own.
    workday_open = source_http.OPENER.open
    monkeypatch.setattr(source_http.OPENER, "open", lambda request, *, timeout: (
        BytesIO(b"[]") if request.host == "api.lever.co" else workday_open(request, timeout=timeout)))
    checks.append((source("https://jobs.lever.co/fixture/engineer")[0], {}))

    with telemetry.context(run_id="test-run", workspace_id="test-workspace"):
        results = list(collector.collect_boards(checks, collector.collect))

    # The other tenants keep the lane's pace instead of waiting out the throttled tenant's cooldown.
    assert [at for _, _, at in calls[:4]] == [100.0, 100.5, 101.0, 101.5]
    assert calls[-1] == (calls[0][0], "GET", 160.0)
    assert sum(len(postings) for _, _, postings, _ in results) == 3
    failures = [failure for _, _, _, failure in results if failure is not None]
    assert len(failures) == 1 and isinstance(failures[0], workday.WorkdayRateLimited)
    assert list(map(json.loads, capsys.readouterr().out.splitlines())) == [{
        "message": "provider_failed", "level": "warn", "provider": "workday", "status": 429,
        "reason": "rate_limited", "host": calls[index][0], "lane": 0, "run_id": "test-run",
        "workspace_id": "test-workspace",
    } for index in (0, 4)]


def test_workday_sweeps_every_page_and_checks_exact_links_without_listing(monkeypatch):
    path = "/Careers/job/NY/Agent-Engineer_JR1234"
    public = "https://test.wd3.myworkdayjobs.com" + path
    board, key = source(public)
    calls = []
    requisitions = [f"JR{number}" for number in range(1234, 1275)]
    rows = [{"externalPath": "/job/NY/Agent-Engineer_" + req} for req in requisitions]
    rows.insert(5, {"bulletFields": ["R34097"]})  # Workday lists some requisitions without a link.

    def fetch(url, payload=None):
        calls.append((url, payload))
        if payload is not None:
            assert not payload.get("searchText")
            offset = payload["offset"]
            return {"total": len(rows) if offset == 0 else 0, "jobPostings": rows[offset:offset + payload["limit"]]}
        return {"jobPostingInfo": {"jobReqId": url.rsplit("_", 1)[-1], "title": "Agent Engineer",
                "location": "Hybrid, United States", "additionalLocations": ["Remote, Brazil"], "canApply": True,
                "jobDescription": "<p>Own production agent orchestration.</p>", "startDate": "2026-11-20"}}

    monkeypatch.setattr(workday, "fetch_json", fetch)
    postings = collector.collect(board, known_urls=[public])
    assert {posting["key"].rsplit(":", 1)[-1] for posting in postings} == {req.lower() for req in requisitions}
    assert [payload["offset"] for _, payload in calls if payload is not None] == [0, 20, 40]
    assert len([call for call in calls if call[1] is None]) == len(requisitions)
    # A saved opening listed without a link stays: a watched board reads its saved page, and a crawl reuses it.
    saved = public.replace("JR1234", "R34097")
    watched = collector.collect(board, saved_urls=[saved])
    known, = (posting for posting in watched if posting["key"].endswith(":r34097"))
    calls.clear()
    crawled = collector.collect(board, known_postings={known["key"]: known}, refresh=lambda _key: False)
    assert known in crawled and not any(url.endswith("R34097") for url, payload in calls if payload is None)
    calls.clear()
    opening, = collector.collect(board, exact_urls=[public])
    assert opening["key"] == key and opening["description"] == "Own production agent orchestration."
    assert opening["location"] == "Hybrid, United States | Remote, Brazil"
    assert opening["location_evidence"] == "Hybrid, United States | Remote, Brazil"
    assert len(calls) == 1 and calls[0][1] is None and opening["url"] == public


def test_workday_refresh_treats_missing_saved_postings_as_absent(monkeypatch):
    public = "https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1234"
    board, _ = source(public)

    def fetch(url, payload=None):
        if payload is not None:
            return {"total": 0, "jobPostings": []}
        raise HTTPError(url, 404 if url.endswith("JR1234") else 410, "Posting unavailable", None, None)

    monkeypatch.setattr(workday, "fetch_json", fetch)
    assert collector.collect(board, known_urls=[public, public.replace("JR1234", "JR1235")]) == []


@pytest.mark.parametrize("exact", [False, True], ids=["listing-alias", "saved-alias"])
def test_workday_preserves_opening_when_an_alternate_link_cannot_be_read(monkeypatch, exact):
    public = "https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1234"
    alternate = "/job/New-Engineer_JR1234-1"
    board, _ = source(public)

    def fetch(url, payload=None):
        if payload is not None:
            assert not exact
            return {"total": 1, "jobPostings": [{"externalPath": alternate}]}
        if url.endswith("JR1234"):
            raise HTTPError(url, 404, "Posting unavailable", None, None)
        raise HTTPError(url, 500, "Alternate detail unavailable", None, None)

    monkeypatch.setattr(workday, "fetch_json", fetch)
    options = {"exact_urls": [public.split("/job/")[0] + alternate, public]} if exact else {"known_urls": [public]}
    with pytest.raises(HTTPError, match="Alternate detail unavailable") as failure:
        collector.collect(board, **options)
    assert failure.value.code == 500


def test_breezy_reads_employer_description_and_resolves_all_remote_locations(monkeypatch):
    public = "https://sample.breezy.hr/p/c4035bc588f101-data-ml-engineer"
    board, key = source(public)
    rows = [{"id": "c4035bc588f101", "friendly_id": "c4035bc588f101-data-ml-engineer",
             "company": {"name": "Sample"}, "name": "Data / ML Engineer",
             "locations": [{"name": "United States", "is_remote": False},
                           {"name": "Brazil", "is_remote": True}]}]
    monkeypatch.setattr(source_http, "fetch_json", lambda _: rows)
    monkeypatch.setattr(source_http, "fetch", lambda *_: b'<p>Unrelated</p><div class="description">'
                        b'<h2>Requirements</h2><div><p>Build production pipelines.</p></div></div><p>Footer</p>')
    opening, = collector.collect(board, exact_urls=[public])
    assert opening["key"] == key
    assert opening["description"] == "Requirements\nBuild production pipelines."
    assert opening["location"] == "United States | Brazil" and opening["workplace"] == "remote"
    assert opening["location_evidence"] == "Brazil"


def test_breezy_remote_details_reach_the_model_without_keyword_interpretation(monkeypatch):
    public = "https://sample.breezy.hr/p/c4035bc588f101-engineer"
    board, _ = source(public)
    monkeypatch.setattr(source_http, "fetch_json", lambda _: [{"id": "c4035bc588f101",
        "friendly_id": "c4035bc588f101-engineer", "name": "Engineer", "locations": [
            {"name": "Toronto", "is_remote": True, "remote_details": "Hybrid in Canada, fully remote in Brazil"}]}])
    monkeypatch.setattr(source_http, "fetch", lambda *_: b'<div class="description">Build systems.</div>')
    opening, = collector.collect(board, exact_urls=[public])
    assert opening["location_evidence"] == "Toronto | Hybrid in Canada, fully remote in Brazil"


def test_smartrecruiters_fetches_full_ad_and_hybrid_overrides_remote(monkeypatch):
    public = "https://jobs.smartrecruiters.com/Sample/744000000000001-staff-data"
    board, key = source(public)

    def fetch(url):
        if "?" in url:
            args = parse_qs(urlsplit(url).query)
            assert set(args) == {"offset", "limit"}
            content = [{"id": "744000000000001"}] if args["offset"] == ["0"] else [{"id": "744000000000002"}]
            return {"totalFound": 2, "content": content}
        req = url.rsplit("/", 1)[-1]
        return {"id": req, "name": "Staff Data Engineer", "postingUrl": public.replace("744000000000001", req),
                "location": {"fullLocation": "São Paulo, Brazil", "hybrid": True, "remote": True},
                "jobAd": {"sections": {
                    "jobDescription": {"title": "Responsibilities", "text": "<p>Own data architecture.</p>"},
                    "qualifications": {"title": "Qualifications", "text": "<p>Production data platforms.</p>"}}}}

    monkeypatch.setattr(source_http, "fetch_json", fetch)
    openings = collector.collect(board)
    assert len(openings) == 2
    opening = next(row for row in openings if row["key"] == key)
    assert opening["workplace"] == "hybrid"
    assert "Own data architecture." in opening["description"] and "Production data platforms." in opening["description"]


@pytest.mark.parametrize("case", ATS_FEEDS, ids=lambda case: urlsplit(case["board"]).hostname)
def test_saved_ats_feed_openings_match_their_board_and_closed_openings_are_missing(monkeypatch, case):
    board = {"kind": case["kind"], "url": validate_source(case["kind"], case["board"])}
    postings = saved_feed(monkeypatch, case)
    assert postings
    for posting in postings:
        lead, req = ats_lead(posting["url"])
        assert {key: lead[key] for key in ("kind", "url")} == board
        assert posting["key"] == posting_key(case["kind"], case["board"], req)
        assert posting["title"] and posting["description"]
    lead, closed = ats_lead(case["closed"])
    assert lead["url"] == board["url"]
    assert collector.match_board_requisitions(board, {closed}, postings, None)[1] == {closed}


def test_new_ats_domains_feed_the_harvest_but_not_discovery_search():
    for kind in INDEX_ONLY_KINDS:
        assert ADAPTERS[kind].search_domains
        assert not set(ADAPTERS[kind].search_domains) & set(PUBLIC_JOB_DOMAINS)
    for case in ATS_FEEDS:
        job_url = case["closed"]
        assert any(urlsplit(job_url).hostname.endswith(domain) for domain in ADAPTERS[case["kind"]].search_domains)
        assert watchable_board(job_url) == (case["kind"], case["board"])


@pytest.mark.parametrize(("url", "location", "workplace", "salary", "annual_maximum", "employment"), [
    ("https://channable.recruitee.com/o/senior-engineering-manager-infra-platform-group", "Utrecht, Netherlands",
     "hybrid", "EUR 100,000 – 120,000 per year", 120000, ["full-time"]),
    ("https://hostaway.recruitee.com/o/staff-product-manager-money-movement-100-remote-emea",
     "Armenia | Austria | Belgium | Bosnia and Herzegovina", "remote", "Not disclosed", None, ["full-time"]),
    ("https://1komma5grad.jobs.personio.de/job/2712319", "Münster", None, "EUR 36,000 – 50,000 per year", 50000,
     ["full-time"]),
    ("https://1komma5grad.jobs.personio.de/job/2901011", "Hamburg | Berlin", None, "Not disclosed", None, ["full-time"]),
    ("https://lush.pinpointhq.com/en/postings/2a266a23-0863-447a-be64-41212d6dc7f8", "Villawood - Hybrid", "hybrid",
     "AUD 90,000 – 110,000 per year", 110000, ["full-time", "temporary"]),
    ("https://crcfo.bamboohr.com/careers/109", "Boston, Massachusetts, United States", "remote", "Not disclosed", None,
     None),
    ("https://ats.rippling.com/dlb-associates/jobs/43287c91-dce8-43b8-a750-72bc622a9586", "Remote (United States)",
     "remote", "USD 165,000 – 185,000 per year (Remote (United States))", 185000, ["full-time"]),
])
def test_saved_ats_feed_maps_location_workplace_pay_and_employment(
        monkeypatch, url, location, workplace, salary, annual_maximum, employment):
    case = next(case for case in ATS_FEEDS if case["board"] == ats_lead(url)[0]["url"])
    posting = next(posting for posting in saved_feed(monkeypatch, case) if posting["url"] == url)
    facts = posting["source_facts"]
    assert (posting["location"], posting["workplace"], posting["salary"]) == (location, workplace, salary)
    assert (posting["salary_cap"] or {}).get("annual_maximum") == annual_maximum
    assert (posting_employment(posting["raw"]) or {}).get("types") == employment
    assert len(facts["worksites"]) == len(location.split(" | "))
    assert [fact["value"] for fact in facts.get("workplace", [])] == ([workplace] if workplace else [])
    assert bool(facts.get("pay")) == (salary != "Not disclosed")
    # None of these feeds names a hiring area apart from the worksite, so remote worksites stay worksites.
    assert "applicant_locations" not in facts


def test_personio_malformed_feed_is_a_board_read_failure(monkeypatch):
    monkeypatch.setattr(source_http, "fetch", lambda *_args, **_kwargs: b"<workzag-jobs><position>")
    with pytest.raises(ValueError, match="Invalid Personio feed"):
        collector.collect({"kind": "personio", "url": "https://acme.jobs.personio.de/xml", "name": "Acme"})


@pytest.mark.parametrize("change", ["no_status", "blank_status", "other_opening"])
def test_bamboohr_detail_without_its_own_status_is_not_a_closure(monkeypatch, change):
    case = next(case for case in ATS_FEEDS if case["kind"] == "bamboohr")
    detail = next(url for url in case["responses"] if url.endswith("/detail"))
    payload = json.loads(json.dumps(case["responses"][detail]))
    if change == "no_status":
        del payload["result"]["jobOpening"]["jobOpeningStatus"]
    elif change == "blank_status":
        payload["result"]["jobOpening"]["jobOpeningStatus"] = " "
    else:
        payload["result"]["jobOpening"]["jobOpeningShareUrl"] = case["closed"]
    # The other listed opening reports itself filled, so the read has nothing to keep and fails outright.
    with pytest.raises(ValueError, match="Invalid BambooHR opening response"):
        saved_feed(monkeypatch, {**case, "responses": {**case["responses"], detail: payload}})


@pytest.mark.parametrize("change", ["gone", "foreign_link"])
def test_rippling_listed_opening_without_a_matching_detail_is_a_failed_read(monkeypatch, change):
    case = next(case for case in ATS_FEEDS if case["kind"] == "rippling")
    detail = next(url for url in case["responses"] if "/platform/api/" in url)
    payload = 404 if change == "gone" else {
        **case["responses"][detail], "url": "https://ats.rippling.com/other/jobs/" + detail.rsplit("/", 1)[1]}
    with pytest.raises((HTTPError, ValueError)):
        saved_feed(monkeypatch, {**case, "responses": {**case["responses"], detail: payload}})


def test_bamboohr_remote_flag_outranks_location_type():
    facts = structured_source_facts("bamboohr", {"isRemote": True, "locationType": "0",
                                                 "atsLocation": {"country": "Canada"}})
    assert facts["workplace"] == [{"source": "isRemote", "value": "remote"}]


def test_rippling_detail_locations_are_worksites_when_the_listing_has_none():
    facts = structured_source_facts("rippling", {"locations": [], "workLocations": ["United States"]})
    assert facts["worksites"] == [{"source": "workLocations[0]", "value": {"label": "United States"}}]


def test_incomplete_listing_is_an_error():
    with pytest.raises(ValueError, match="pagination"):
        list(pages(lambda _: {"content": [{"id": 1}], "total": 2}, "content", "total", lambda row: row["id"]))


def test_public_detail_adapters_preserve_remote_brazil_exceptions(monkeypatch):
    workday_board, _ = source("https://test.wd3.myworkdayjobs.com/Careers/job/NY/Engineer_JR1234")
    monkeypatch.setattr(workday, "fetch_json", lambda url, payload=None: {
        "jobPostingInfo": {"jobReqId": "JR1234", "title": "Engineer", "location": "Remote worldwide", "additionalLocations": ["LATAM excluding Brazil"],
                           "jobDescription": "Build systems.", "canApply": True}})
    opening, = collector.collect(workday_board, exact_urls=["https://test.wd3.myworkdayjobs.com/Careers/job/NY/Engineer_JR1234"])
    assert "LATAM excluding Brazil" in opening["location_evidence"]

    breezy, _ = source("https://sample.breezy.hr/p/c4035bc588f101-engineer")
    monkeypatch.setattr(source_http, "fetch_json", lambda _: [{"id": "c4035bc588f101", "friendly_id": "c4035bc588f101-engineer",
        "name": "Engineer", "locations": [{"name": "Remote worldwide except Brazil", "is_remote": True}]}])
    monkeypatch.setattr(source_http, "fetch", lambda *_: b'<div class="description">Build systems.</div>')
    opening, = collector.collect(breezy)
    assert "Remote worldwide except Brazil" in opening["location_evidence"]


@pytest.mark.parametrize(("place", "country", "extra", "remote_type", "workplace", "display_location"), [
    ("Warsaw, Poland", "PL", [], None, None, "Warsaw, Poland"),
    ("India, Bengaluru", "IN", [], None, None, "India, Bengaluru"),
    ("California - San Francisco", "US", [], None, None, "California - San Francisco, United States"),
    ("Liverpool Office Hub", "GB", [], "Partially Remote", "hybrid", "Liverpool Office Hub, United Kingdom"),
    ("Warsaw", "PL", ["Remote, Brazil"], "Hybrid", None, "Warsaw, Poland | Remote, Brazil"),
    ("São Paulo", "BR", [], "Partially Remote", "hybrid", "São Paulo, Brazil"),
    ("Remote", None, [], None, None, "Remote"),
])
def test_workday_country_and_remote_options_reach_screening(
    monkeypatch, place, country, extra, remote_type, workplace, display_location,
):
    from rolewatch.graph import facts_gate

    url = "https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1234"
    board, _ = source(url)
    monkeypatch.setattr(workday, "fetch_json", lambda _: {"jobPostingInfo": {
        "jobReqId": "JR1234", "title": "Engineer", "jobDescription": "Build systems.", "location": place,
        "jobRequisitionLocation": {"country": {"alpha2Code": country}}, "remoteType": remote_type,
        "additionalLocations": extra, "timeType": "Full time"}})
    opening, = collector.collect(board, exact_urls=[url])
    assert opening["workplace"] == workplace
    assert opening["location"] == opening["location_evidence"] == display_location
    assert opening["raw"]["jobPostingInfo"]["jobRequisitionLocation"]["country"]["alpha2Code"] == country
    primary_worksite = {"label": place}
    if country:
        primary_worksite["country"] = country
    assert opening["source_facts"]["worksites"][0] == {
        "source": "jobPostingInfo.location, jobRequisitionLocation.country", "value": primary_worksite,
    }
    assert opening["source_facts"]["employment"] == [{"source": "timeType", "value": "Full time"}]
    if extra:
        assert opening["source_facts"]["worksites"][1]["value"]["label"] == extra[0]
        assert opening["source_facts"]["workplace"] == [
            {"value": "hybrid", "source": "jobPostingInfo.remoteType", "scope": "primary_worksite"},
        ]
    decision = facts_gate(opening, {"criteria": {"residence": "BR"}, "languages": []})
    assert decision is None


@pytest.mark.parametrize(("board_host", "public_host"), [
    ("virtasant.teamtailor.com", "virtasant.teamtailor.com"),
    ("keyrusbrazil.teamtailor.com", "jobs.keyrus.com.br"),
])
def test_teamtailor_feed_and_exact_pages_agree(monkeypatch, board_host, public_host):
    url = f"https://{board_host}/jobs/123-engineer"
    public_url = f"https://{public_host}/jobs/123-engineer"
    board, _ = ats_lead(url)
    assert ats_lead(public_url) == ats_lead(url)
    assert canonical_ats_url(urlsplit(url)) == public_url
    feed_url = f"https://{public_host}/jobs.json"
    job = {"@type": "JobPosting", "identifier": "123", "title": "Engineer", "description": "Build data systems",
           "validThrough": "2000-01-01T23:00:00-03:00",
           "applicantLocationRequirements": {"name": "United States"}, "jobLocationType": "TELECOMMUTE",
           "jobLocation": {"address": {"addressRegion": "Latin America"}},
           "baseSalary": {"currency": "USD", "value": {"minValue": 50000, "maxValue": 60000, "unitText": "YEAR"}}}
    item = {"url": url, "_jobposting": job}
    def feed(items, **fields):
        return {"version": "https://jsonfeed.org/version/1.1", "items": items, **fields}
    pages = {feed_url: feed([item], next_url="?page=2"),
             feed_url + "?page=2": feed([{"url": url.replace("123", "124"),
                                          "_jobposting": {**job, "identifier": 124, "validThrough": "2000-01-01"}}])}
    calls = []
    def fetch(target, accept, payload=None, **_options):
        calls.append(target)
        if target == public_url:
            return f'<script type="application/ld+json">{json.dumps(job)}</script>'.encode()
        return json.dumps(pages[target]).encode()
    monkeypatch.setattr(source_http, "fetch", fetch)
    posting, other = collector.collect(board)
    assert calls == list(pages)
    assert other["url"] == public_url.replace("123", "124")
    assert posting["salary_cap"] == {"currency": "USD", "annual_maximum": 60000} and "60,000" in posting["salary"]
    assert posting["location_evidence"] == "United States" and posting["workplace"] == "remote"
    assert posting["url"] == public_url
    assert collector.collect(board, exact_urls=[public_url]) == [posting]
    assert calls[-1] == public_url
    job["identifier"] = ["123"]
    with pytest.raises(ValueError, match="identifier"):
        collector.collect(board, exact_urls=[url])


@pytest.mark.parametrize("later_page_fails", [False, True])
def test_teamtailor_uses_feed_to_verify_exact_postings_without_schema(monkeypatch, later_page_fails):
    url = "https://weroad.teamtailor.com/jobs/123-engineer"
    board, _ = ats_lead(url)
    feed_url = board["url"] + ".json"
    job = {"@type": "JobPosting", "identifier": "123", "title": "Engineer", "description": "Build data systems"}
    feed = {"version": "https://jsonfeed.org/version/1.1", "items": [
        {"url": url.replace("123", "124"), "_jobposting": None},
        {"url": url, "_jobposting": job},
    ]}
    if later_page_fails:
        feed["next_url"] = "?page=2"
    calls = []

    def fetch(target, _accept, **_options):
        calls.append(target)
        if target == feed_url + "?page=2":
            raise HTTPError(target, 503, "Service Unavailable", {}, None)
        return json.dumps(feed).encode() if target == feed_url else b"<h1>Engineer</h1>"

    monkeypatch.setattr(source_http, "fetch", fetch)
    posting, = collector.collect(board, exact_urls=[url])
    assert posting["url"] == url
    assert calls == [url, feed_url]

    calls.clear()
    with pytest.raises(collector.PartialBoardRead) as failure:
        collector.collect(board, exact_urls=[url, url.replace("123", "125")])
    assert failure.value.postings == [posting]
    assert calls.count(feed_url) == 1
    if later_page_fails:
        assert failure.value.__cause__.code == 503


@pytest.mark.parametrize("next_url", ["https://other.teamtailor.com/jobs.json", "/profile", "?page=2"])
def test_teamtailor_feed_rejects_invalid_or_repeated_pagination(monkeypatch, next_url):
    board, _ = ats_lead("https://virtasant.teamtailor.com/jobs/123-engineer")
    calls = []
    def fetch(url):
        calls.append(url)
        return {"version": "https://jsonfeed.org/version/1.1", "items": [], "next_url": next_url}
    monkeypatch.setattr(source_http, "fetch_json", fetch)
    with pytest.raises(ValueError):
        collector.collect(board)
    assert all(url.startswith(board["url"] + ".json") for url in calls)


@pytest.mark.parametrize(("currency", "value", "expected"), [
    ("USD", {"minValue": 60000, "unitText": "YEAR"}, None),
    ("EUR", {"maxValue": 60000, "unitText": "YEAR"}, ("EUR", 60000)),
    ("USD", {"value": "5000", "unitText": "MONTH"}, ("USD", 60000)),
    ("USD", {"maxValue": 50, "unitText": "HOUR"}, None),
])
def test_structured_pay_keeps_published_terms(currency, value, expected):
    text, top = structured_salary({"currency": currency, "value": value})
    assert currency in text and top == expected


def test_strider_verifies_slug_against_structured_job_and_ignores_unrelated_links(monkeypatch):
    url = "https://www.onstrider.com/jobs/ai-engineer-90e69ec9"
    board, req = ats_lead(url)
    listing = '<a href="/jobs/skills/python">Python</a><a href="/jobs/ai-engineer-90e69ec9">Engineer</a>'
    detail = json.dumps({"@type": "JobPosting", "identifier": {"value": "90e69ec9-aca4-4eb2-b9d6-4bbfe12adafa"},
                         "title": "AI Engineer", "description": "Build production agents.", "jobLocationType": "TELECOMMUTE",
                         "applicantLocationRequirements": [{"name": "Brazil"}], "validThrough": "2000-01-01"})
    monkeypatch.setattr(source_http, "fetch", lambda target, accept: (listing if target == board["url"] else
                        f'<script type="application/ld+json">{detail}</script>').encode())
    job, = collector.collect(board)
    assert job["raw"]["id"] == req and job["workplace"] == "remote"
    with pytest.raises(ValueError, match="identity"):
        collector.collect(board, exact_urls=[url.replace(req, "12345678")])


@pytest.mark.parametrize("terms", ["Remote from Latin America on US time zones.", "Type: Remote | Brazil, Mexico, Chile, or Colombia"])
def test_teamtailor_keeps_explicit_remote_region_alongside_client_metadata(monkeypatch, terms):
    url = "https://careers.flylance.com/jobs/745538-engineer"
    board, _ = ats_lead(url)
    detail = {"@type": "JobPosting", "identifier": {"value": "745538"}, "title": "Engineer",
              "description": "Serve US clients. " + terms,
              "applicantLocationRequirements": {"name": "United States"}, "jobLocationType": "TELECOMMUTE"}
    monkeypatch.setattr(source_http, "fetch", lambda *args:
                        f'<script type="application/ld+json">{json.dumps(detail)}</script>'.encode())
    job, = collector.collect(board, exact_urls=[url])
    assert job["workplace"] == "remote"
    assert "United States" in job["location_evidence"] and terms in job["description"]


@pytest.mark.parametrize("kind, board_url, job_url, identifier, name", [
    ("agileengine", "https://join.agileengine.com/open-positions",
     "https://join.agileengine.com/open-positions/data-engineer-isara-id99990/", "ID99990", "AgileEngine"),
    ("howdy", "https://www.howdylatam.com/careers",
     "https://www.howdylatam.com/careers/senior-voice-ai-engineer-a1ztq000011aaty2ac", "a1ZTQ000011Aaty2AC", "Howdy.com"),
])
def test_public_career_index_and_exact_job_agree(monkeypatch, kind, board_url, job_url, identifier, name):
    board, req = ats_lead(job_url)
    assert (board["kind"], board["url"], req) == (kind, board_url, identifier.lower())
    job = {"@type": "JobPosting", "title": "Engineer", "description": "Build production systems.",
           "identifier": {"value": identifier}, "url": job_url, "validThrough": "2000-01-01",
           "hiringOrganization": {"name": name}, "jobLocationType": "TELECOMMUTE",
           "applicantLocationRequirements": [{"name": "Brazil"}]}
    requests = []

    def fetch(url, accept):
        requests.append(url)
        if url == job_url:
            return f'<script type="application/ld+json">{json.dumps(job)}</script>'.encode()
        assert url.rstrip("/") == board_url
        return (f'<a href="{job_url}?utm_source=a">One</a><a href="{job_url}">Duplicate</a>'
                '<a href="https://unrelated.com/careers/test-a1ztq000011aaty2ac">Unrelated</a>').encode()

    monkeypatch.setattr(source_http, "fetch", fetch)
    listings = collector.collect(board)
    assert requests.count(job_url) == 1
    assert len(listings) == 1
    assert listings == collector.collect(board, exact_urls=[job_url])
    assert listings[0]["company"] == name
    assert listings[0]["workplace"] == "remote"


@pytest.mark.parametrize("kind", ["workday", "smartrecruiters"])
def test_board_detail_failure_keeps_other_openings_and_reports_a_sole_failure(monkeypatch, kind):
    if kind == "workday":
        public = "https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1"
        urls = [public, public.replace("JR1", "JR2")]
    else:
        public = "https://jobs.smartrecruiters.com/Sample/1001-engineer"
        urls = [public, public.replace("1001", "1002")]
    board, _ = source(public)

    def fetch(url, payload=None):
        if payload is not None:
            return {"total": 2, "jobPostings": [{"externalPath": "/job/Engineer_JR1"},
                                                {"externalPath": "/job/Engineer_JR2"}]}
        if "?" in url:
            return {"totalFound": 2, "content": [{"id": "1001"}, {"id": "1002"}]}
        if url.endswith(("JR2", "1002")):
            raise TimeoutError("posting timed out")
        if kind == "workday":
            return {"jobPostingInfo": {"jobReqId": "JR1", "title": "Engineer", "canApply": True,
                                       "jobDescription": "Build systems."}}
        return {"id": "1001", "name": "Engineer", "postingUrl": public,
                "jobAd": {"sections": {"description": {"text": "Build systems."}}}}

    monkeypatch.setattr(workday if kind == "workday" else source_http, "fetch_json", fetch)
    with pytest.raises(collector.PartialBoardRead) as result:
        collector.collect(board)
    assert [row["url"] for row in result.value.postings] == [public]
    assert isinstance(result.value.__cause__, TimeoutError)
    with pytest.raises(TimeoutError, match="posting timed out"):
        collector.collect(board, exact_urls=[urls[1]])


def test_workday_detail_failure_without_success_is_an_error(monkeypatch):
    board, _ = source("https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1")

    def fetch(url, payload=None):
        if payload is not None:
            return {"total": 1, "jobPostings": [{"externalPath": "/job/Engineer_JR1"}]}
        raise TimeoutError("posting timed out")

    monkeypatch.setattr(workday, "fetch_json", fetch)
    with pytest.raises(TimeoutError, match="posting timed out"):
        collector.collect(board)


FORM_JOB_ID = "d8b8eb1d-e278-4cac-b87d-32520b7e10a8"
AUTHORIZATION_QUESTION = "Are you legally eligible to work in the United States?"


# What read_form returns for each saved form: every visible question with the ID of its answer field.
FORM_QUESTIONS = {
    "job-boards.greenhouse.io": [
        ("question_1", AUTHORIZATION_QUESTION, True, ["Yes", "Require sponsorship"]),
        ("questions[1]", "Which engagement option are you applying for?", True,
         ["U.S. employee", "Remote contractor from Brazil"]),
        ("questions[2]", "Select the country for this employment contract.", True, ["United States", "Brazil"]),
        ("questions[3]", "Are you a US citizen?", False, []),
        ("questions[4]", "We hire worldwide; where should we register your employment contract?", True, []),
    ],
    "jobs.ashbyhq.com": [("authorized", AUTHORIZATION_QUESTION, True, [])],
    "jobs.lever.co": [
        ("cards[abc][field0]", AUTHORIZATION_QUESTION, True, ["Require sponsorship"]),
        ("cards[abc][field1]", "Are you a US citizen?", False, []),
        ("cards[abc][field2]", "What is your name?", False, []),
    ],
}


@pytest.mark.parametrize("host", FORM_QUESTIONS)
def test_complete_visible_required_questions_enter_research(monkeypatch, host):
    path = "jobs/123" if host == "job-boards.greenhouse.io" else FORM_JOB_ID
    slug = "Example%20Careers" if host == "jobs.ashbyhq.com" else "example"
    posting = f"https://{host}/{slug}/{path}"
    if host == "job-boards.greenhouse.io":

        def fetch_json(url, **kwargs):
            assert url == "https://boards-api.greenhouse.io/v1/boards/example/jobs/123?questions=true"
            return {"id": 123, "questions": [
                {"label": AUTHORIZATION_QUESTION, "required": True,
                 "fields": [{"name": "question_1", "values": [{"label": "Yes"}, {"label": "Require sponsorship"}]}]},
                {"label": "Which engagement option are you applying for?", "required": True,
                 "fields": [{"values": [{"label": "U.S. employee"}, {"label": "Remote contractor from Brazil"}]}]},
                {"label": "Select the country for this employment contract.", "required": True,
                 "fields": [{"values": [{"label": "United States"}, {"label": "Brazil"}]}]},
                {"label": "Are you a US citizen?", "required": False},
                {"label": "We hire worldwide; where should we register your employment contract?", "required": True},
                # Optional questions with no text are left out instead of failing the read.
                {"label": "Pronouns", "required": False, "fields": [{"values": [{"label": "She/her"}, {"label": None}]}]},
                {"label": " ", "required": False},
            ]}

        monkeypatch.setattr(application, "fetch_json", fetch_json)
    elif host == "jobs.ashbyhq.com":
        def read(request, timeout, *, max_bytes):
            assert request.full_url == application._ASHBY_API
            assert json.loads(request.data)["variables"] == {
                "organizationHostedJobsPageName": "Example Careers", "jobPostingId": FORM_JOB_ID,
            }
            return json.dumps({"data": {"jobPosting": {"id": FORM_JOB_ID, "applicationForm": {"sections": [
                {"fieldEntries": [
                    {"field": {"path": "authorized", "title": AUTHORIZATION_QUESTION}, "isRequired": True},
                    {"field": {"title": "Are you a US citizen?"}, "isRequired": True, "isHidden": True},
                ]},
                {"isHidden": True, "fieldEntries": [
                    {"field": {"title": "What is your citizenship?"}, "isRequired": True},
                ]},
            ]}}}}).encode()

        monkeypatch.setattr(application, "read_response", read)
    else:
        def fetch(url, accept, **kwargs):
            assert url == f"{posting}/apply"
            fields = [
                {"text": AUTHORIZATION_QUESTION, "required": True, "options": [{"text": "Require sponsorship"}]},
                {"text": "Are you a US citizen?", "required": False},
                {"text": "What is your name?", "required": False},
            ]
            return f'<input name="cards[abc][baseTemplate]" value="{escape(json.dumps({"fields": fields}))}">'.encode()

        monkeypatch.setattr(application, "fetch", fetch)

    source = application.application_source(application.application_target(posting))
    assert source["kind"] == "application_form"
    assert AUTHORIZATION_QUESTION in source["text"]
    assert "citizen" not in source["text"] and "your name" not in source["text"]
    if host != "jobs.ashbyhq.com":
        assert "Require sponsorship" in source["text"]
    if host == "job-boards.greenhouse.io":
        assert "Remote contractor from Brazil" in source["text"]
        assert "United States | Brazil" in source["text"]
        assert "We hire worldwide" in source["text"]
    if host == "jobs.ashbyhq.com":
        assert source["url"] == f"{posting}/application"
    # read_form keeps the optional questions that screening skips.
    assert [(question.id, question.label, question.required, question.options)
            for question in application.read_form(posting).questions] == FORM_QUESTIONS[host]


@pytest.mark.parametrize(("url", "cause", "level"), [
    ("https://jobs.smartrecruiters.com/Example/744000012345678-data-engineer", "no_reader", "info"),
    ("https://example.wd5.myworkdayjobs.com/External/job/Remote/Data-Engineer_R123", "no_reader", "info"),
    ("https://job-boards.greenhouse.io/example/jobs/126", "read_failed", "warn"),
])
def test_read_form_logs_why_it_read_no_form(monkeypatch, capsys, url, cause, level):
    def fail(*_args, **_kwargs):
        raise TimeoutError("The form endpoint timed out")

    monkeypatch.setattr(application, "fetch_json", fail)
    capsys.readouterr()
    assert application.read_form(url).state == cause
    logged = json.loads(capsys.readouterr().out)
    assert (logged["message"], logged["level"], logged["host"], logged["cause"]) == (
        "application_form_unread", level, urlsplit(url).hostname, cause)


@pytest.mark.parametrize("read_failed", [False, True])
def test_unreadable_or_oversized_forms_are_incomplete(monkeypatch, read_failed):
    job_id = 125 if read_failed else 124
    url = f"https://job-boards.greenhouse.io/example/jobs/{job_id}"
    choices = ["U.S. employee", "Remote contractor from Brazil", *[f"Remote option {n}" for n in range(300)]]
    def read(*_args, **_kwargs):
        if read_failed:
            raise TimeoutError("The form endpoint timed out")
        return {"id": job_id, "questions": [
            {"label": AUTHORIZATION_QUESTION, "required": True, "fields": []},
            {"label": "Which engagement option are you applying for?", "required": True,
             "fields": [{"values": [{"label": choice} for choice in choices]}]},
        ]}

    monkeypatch.setattr(application, "fetch_json", read)
    result = application.application_source(application.application_target(url))
    assert result["kind"] == "incomplete_application_form"
    assert AUTHORIZATION_QUESTION not in result["text"]



def test_a_required_question_without_text_is_a_cached_failed_read(monkeypatch):
    url = "https://job-boards.greenhouse.io/example/jobs/126"
    reads = []
    monkeypatch.setattr(application, "fetch_json", lambda *_args, **_kwargs: reads.append(1) or {
        "id": 126, "questions": [{"label": " ", "required": True, "fields": []}]})
    forms = [application.read_form(url) for _ in range(2)]
    assert [form.state for form in forms] == ["read_failed", "read_failed"]
    assert len(reads) == 1


# Trimmed from a public Lever apply page with no custom questions.
_LEVER_STANDARD_FORM = """<form id="application-form" method="POST"><input type="file" name="resume">
    <input name="name"><input name="email"><input name="urls[LinkedIn]">{}</form>"""


@pytest.mark.parametrize(("board", "html", "state"), [
    ("standard", _LEVER_STANDARD_FORM.format(""), "read"),
    ("untemplated", _LEVER_STANDARD_FORM.format('<textarea name="cards[a][field0]"></textarea>'), "read_failed"),
    ("partial", """<input name="cards[first][baseTemplate]" value='{"fields":[]}'>
                   <input name="cards[other][baseTemplate]" value="invalid">""", "read_failed"),
    ("not-a-form", "<h1>Something went wrong</h1>", "read_failed"),
])
def test_lever_reads_a_form_only_when_its_custom_questions_are_complete(monkeypatch, board, html, state):
    url = f"https://jobs.lever.co/{board}/d8b8eb1d-e278-4cac-b87d-32520b7e10a8"
    monkeypatch.setattr(application, "fetch", lambda *_args, **_kwargs: html.encode())
    form = application.read_form(url)
    assert (form.state, form.questions) == (state, [])
    # Screening has no hiring questions to cite from a form without any, and says so when the read failed.
    source = application.application_source(application.application_target(url))
    assert (source and source["kind"]) == (None if state == "read" else "incomplete_application_form")



def test_ashby_partial_graphql_response_is_incomplete(monkeypatch):
    url = f"https://jobs.ashbyhq.com/example/{FORM_JOB_ID}"
    monkeypatch.setattr(application, "read_response", lambda *_args, **_kw: json.dumps({
        "data": {"jobPosting": {"id": FORM_JOB_ID, "applicationForm": {"sections": []}}},
        "errors": [{"message": "Partial application response"}],
    }).encode())
    assert application.application_source(application.application_target(url))["kind"] == "incomplete_application_form"


ENTERPRISE = json.loads((Path(__file__).parents[1] / "fixtures/enterprise_sites.json").read_text())
_ICIMS = "https://americas-cookmedical.icims.com/jobs"
_ORACLE = "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001"
_TALEO = "https://aa067.taleo.net/careersection/ex/jobsearch.ftl"
_SUCCESSFACTORS = "https://career2.successfactors.eu/career?company=viegaholdi"


def _enterprise_routes():
    """Saved public responses by URL fragment. An int answers with that HTTP status, and an exception is raised."""
    taleo_page = f"<script>var portal = {{{ENTERPRISE['taleo_portal']}}};</script>"
    return {
        "recruitingCEJobRequisitions?": ENTERPRISE["oracle_listing"],
        "Id=%22210664604%22": ENTERPRISE["oracle_detail"], 'Id="210664604"': ENTERPRISE["oracle_detail"],
        'Id="210668997"': ENTERPRISE["oracle_closed"],
        "/jobs/search?pr=0": ENTERPRISE["icims_listing"], "/jobs/search?pr=1": "<html><body>No jobs</body></html>",
        "/jobs/20736/job": f'<script type="application/ld+json">{json.dumps(ENTERPRISE["icims_detail_ld"])}</script>',
        "/jobs/18242/job": 410,
        "jobsearch.ftl?lang=en": taleo_page, "/rest/jobboard/searchjobs": ENTERPRISE["taleo_listing"],
        "jobdetail.ftl?job=10034215": f"<script>{ENTERPRISE['taleo_detail']}</script>",
        "jobdetail.ftl?job=10036733": f"<script>{ENTERPRISE['taleo_closed']}</script>",
        "career_ns=job_listing_summary": ENTERPRISE["successfactors_listing"],
    }


@pytest.fixture
def enterprise_http(monkeypatch):
    routes, requests = _enterprise_routes(), []

    def open_request(request, *, timeout):
        url = request.full_url
        requests.append(url)
        response = next(value for fragment, value in routes.items() if fragment in url)
        if isinstance(response, int):
            raise HTTPError(url, response, "", {}, BytesIO())
        if isinstance(response, Exception):
            raise response
        return BytesIO(response.encode() if isinstance(response, str) else json.dumps(response).encode())

    monkeypatch.setattr(source_http.OPENER, "open", open_request)
    monkeypatch.setattr(source_http, "PROXY_OPENERS", ())
    return routes, requests


@pytest.mark.parametrize("kind, board, posted, closed, text, place", [
    ("oracle", _ORACLE, "210664604", "210668997", "Private Client Advisor", "Silverthorne, CO, United States"),
    ("icims", _ICIMS, "20736", "18242", "Employee Development and Training Manager", "US"),
    ("taleo", _TALEO, "10034215", "10036733", "Patient Care Assistant I", "United States-California-Duarte"),
    ("successfactors", _SUCCESSFACTORS, "16539", None, "Corporate Auditor", "Attendorn|Cologne"),
])
def test_enterprise_site_reads_listing_details_and_skips_closed_requisitions(
        enterprise_http, kind, board, posted, closed, text, place):
    postings = collector.collect({"kind": kind, "url": board, "name": "Employer"})

    keys = {posting["key"]: posting for posting in postings}
    posting = keys.pop(posting_key(kind, board, posted))
    assert text in posting["title"] and posting["description"]
    assert place in posting["location"] + posting["description"]
    assert ats_lead(posting["url"]) == ({"kind": kind, "name": ats_lead(posting["url"])[0]["name"], "url": board},
                                        posted)
    assert ats_lead(canonical_ats_url(urlsplit(posting["url"]))) == ats_lead(posting["url"])
    if closed:
        assert not keys  # The closed requisition's page says so, and it is not an opening.
    else:
        assert [item["raw"]["id"] for item in keys.values()] == ["17737"]


@pytest.mark.parametrize("kind, board, listing", [
    ("oracle", _ORACLE, "recruitingCEJobRequisitions?"), ("icims", _ICIMS, "/jobs/search?pr=0"),
    ("taleo", _TALEO, "jobsearch.ftl?lang=en"), ("successfactors", _SUCCESSFACTORS, "career_ns=job_listing_summary"),
])
def test_throttled_enterprise_site_gets_a_second_pass_after_other_boards(enterprise_http, kind, board, listing):
    routes, _ = enterprise_http
    saved, routes[listing] = routes[listing], 429
    routes["boards-api.greenhouse.io"] = {"jobs": []}
    other = {"kind": "greenhouse", "url": "https://boards-api.greenhouse.io/v1/boards/acme/jobs", "name": "Acme"}
    order = []

    def read(source):
        order.append(source["kind"])
        if order.count(kind) == 2:
            routes[listing] = saved
        return collector.collect(source)

    results = list(collector.collect_boards([({"kind": kind, "url": board, "name": "Employer"}, {}), (other, {})], read))

    assert sorted(order[:2]) == sorted([kind, "greenhouse"]) and order[2] == kind
    assert [(item[0]["kind"], item[3]) for item in results] == [("greenhouse", None), (kind, None)]
    assert results[-1][2]


def _oracle_detail(routes, req, response):
    routes[f'Id="{req}"'] = routes[f"Id=%22{req}%22"] = response


def test_enterprise_throttle_after_another_detail_failure_still_gets_a_second_pass(enterprise_http):
    routes, _ = enterprise_http
    saved = _enterprise_routes()
    _oracle_detail(routes, "210664604", TimeoutError("timed out"))
    routes['Id="210668997"'] = 429
    reads = []

    def read(source):
        reads.append(source["kind"])
        if len(reads) == 2:
            routes.update(saved)
        return collector.collect(source)

    [(_, _, postings, failure)] = collector.collect_boards([({"kind": "oracle", "url": _ORACLE, "name": "JPMC"}, {})], read)

    assert len(reads) == 2 and failure is None
    assert [posting["raw"]["id"] for posting in postings] == ["210664604"]


def test_failed_second_pass_keeps_postings_read_before_the_throttle(enterprise_http):
    routes, _ = enterprise_http
    routes['Id="210668997"'] = 429
    reads = []

    def read(source):
        reads.append(source["kind"])
        if len(reads) == 2:
            routes["recruitingCEJobRequisitions?"] = TimeoutError("timed out")
        return collector.collect(source)

    [(_, _, postings, failure)] = collector.collect_boards([({"kind": "oracle", "url": _ORACLE, "name": "JPMC"}, {})], read)

    assert isinstance(failure, collector.PartialBoardRead) and isinstance(failure.__cause__, TimeoutError)
    assert [posting["raw"]["id"] for posting in postings] == ["210664604"]


def test_workday_tenant_discovery_registers_each_career_site_in_robots():
    host = "nvidia.wd5.myworkdayjobs.com"

    assert workday.career_sites(host, ENTERPRISE["workday_robots"]) == [
        "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs"]
    assert workday.career_sites("evil.example.com", ENTERPRISE["workday_robots"]) == []


def test_workday_tenant_discovery_reads_robots_once_per_host_the_crawl_index_saw(workday_http):
    responses, calls, _ = workday_http
    responses.extend([ENTERPRISE["workday_robots"].encode(), {"Retry-After": "0"}, {"Retry-After": "0"}, b""])
    urls = ["https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/Engineer_JR1",
            "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite", "https://example.com/careers",
            "https://gone.wd1.myworkdayjobs.com/External", "https://next.wd1.myworkdayjobs.com/External"]

    assert list(workday.tenant_sites(urls)) == [
        ("nvidia.wd5.myworkdayjobs.com", ["https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs"]),
        ("gone.wd1.myworkdayjobs.com", []), ("next.wd1.myworkdayjobs.com", [])]
    # The tenant after the throttled one is read at the lane's pace, not after the throttled tenant's cooldown.
    assert [host for host, _, _ in calls] == ["nvidia.wd5.myworkdayjobs.com", *["gone.wd1.myworkdayjobs.com"] * 2,
                                              "next.wd1.myworkdayjobs.com"]
    assert calls[-1][2] - calls[-2][2] == 0.5


def test_each_known_posting_is_reread_once_every_refresh_cycle_of_crawls():
    from rolewatch import index_crawl

    first = datetime(2026, 12, 8, 5, tzinfo=timezone.utc)
    cycle = [first + timedelta(hours=12 * turn) for turn in range(index_crawl.KNOWN_DETAIL_REFRESH_CRAWLS)]
    for key in ("workday:acme.wd1.myworkdayjobs.com:acme:jr-0042", "oracle:jpmc.fa.oraclecloud.com:cx_1001:1"):
        assert sum(index_crawl.refresh_due(key, slot) for slot in cycle) == 1


def test_crawl_reads_details_only_for_new_requisitions_and_the_refresh_share(enterprise_http):
    _, requests = enterprise_http
    source = {"kind": "oracle", "url": _ORACLE, "name": "JPMorgan"}
    first = collector.collect(source)
    known = {posting["key"]: posting for posting in first}
    details = lambda: [url for url in requests if "recruitingCEJobRequisitionDetails" in url]

    requests.clear()
    again = collector.collect(source, known_postings=known, refresh=lambda key: False)
    assert again == first
    assert len(details()) == 1  # Only the requisition the index does not hold.

    requests.clear()
    collector.collect(source, known_postings=known, refresh=lambda key: True)
    assert len(details()) == 2

    # Workday maps a listing path to the requisition its posting key uses.
    board = "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/Careers/jobs"
    requisition = workday.ADAPTER.target_requisition({"url": board}, "/job/Remote/Engineer_JR-0042")
    assert posting_key("workday", board, requisition) == "workday:acme.wd1.myworkdayjobs.com:acme:jr-0042"


def test_egress_proxy_carries_only_enterprise_career_hosts(monkeypatch):
    from rolewatch.boards import ADAPTERS, ENTERPRISE_KINDS

    assert set(source_http.PROXIED_DOMAINS) == {domain for kind in ENTERPRISE_KINDS
                                                for domain in ADAPTERS[kind].search_domains}
    proxies = (object(), object())
    monkeypatch.setattr(source_http, "PROXY_OPENERS", proxies)
    workday_url = "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/Careers/jobs"
    assert source_http.opener(workday_url) in proxies
    # Every request to a host leaves through the same proxy.
    assert source_http.opener(workday_url) is source_http.opener("https://acme.wd1.myworkdayjobs.com/robots.txt")
    assert source_http.opener("https://jpmc.fa.oraclecloud.com/hcmRestApi/x") in proxies
    assert source_http.opener("https://boards-api.greenhouse.io/v1/boards/acme/jobs") is source_http.OPENER
    assert source_http.opener("https://notoraclecloud.com/") is source_http.OPENER
    lanes = {source_http.egress_lane(f"https://t{n}.wd1.myworkdayjobs.com/") for n in range(20)}
    assert lanes == {0, 1}


# Trimmed public employment-service responses saved from the live feeds.
SERVICES = json.loads((Path(__file__).parents[1] / "fixtures" / "employment_services.json").read_text())
_JOBSTREAM = "https://jobstream.api.jobtechdev.se/v2/stream"
_FOREM = "https://www.odwb.be/api/explore/v2.1/catalog/datasets/offres-d-emploi-forem/exports/json"


def _changes(since):
    return list(collector.collect_changes({"kind": "jobtech", "url": _JOBSTREAM, "name": "Arbetsförmedlingen"}, since))


def test_jobstream_halves_a_window_too_large_to_read(monkeypatch):
    spans = []

    def fetch(url, **_):
        query = parse_qs(urlsplit(url).query)
        span = datetime.fromisoformat(query["updated-before"][0]) - datetime.fromisoformat(query["updated-after"][0])
        spans.append(span)
        if span > timedelta(minutes=20):
            raise source_http.ResponseTooLarge("Too many changes")
        return []

    monkeypatch.setattr(source_http, "fetch_json", fetch)
    since = datetime.now(timezone.utc) - timedelta(hours=1, minutes=50)
    _changes(since)
    # A split window is halved until it reads, and the next window starts at the full width again.
    assert spans[:4] == [jobtech.WINDOW, jobtech.WINDOW / 2, jobtech.WINDOW / 4, jobtech.WINDOW]
    monkeypatch.setattr(jobtech, "MIN_WINDOW", timedelta(hours=1))
    with pytest.raises(source_http.ResponseTooLarge):
        _changes(since)


def test_jobstream_window_maps_ads_and_reports_removed_ones(monkeypatch):
    requests = []
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: requests.append(url) or SERVICES["jobtech"]["window"])
    since = datetime.now(timezone.utc) - timedelta(minutes=30)
    (postings, removed, through), = _changes(since)

    query = parse_qs(urlsplit(requests[0]).query)
    # The stream reads Swedish local time, from a little before the last read.
    start = (since - jobtech.OVERLAP).astimezone(ZoneInfo("Europe/Stockholm"))
    assert query["updated-after"] == [start.strftime("%Y-%m-%dT%H:%M:%S")]
    assert through > since and removed == ["jobtech:jobstream.api.jobtechdev.se:stream:31720797"]
    linked, other, unlinked = postings
    assert linked["key"] == "jobtech:jobstream.api.jobtechdev.se:stream:31821670"
    assert linked["url"] == "https://arbetsformedlingen.se/platsbanken/annonser/31821670"
    assert linked["application_url"] == "https://forenadecare.teamtailor.com/jobs/8848190-personlig-assistent"
    assert linked["company"] == "Hela Sveriges Assistans AB" and linked["title"] == "Personlig assistent till man i Jakobsberg"
    assert linked["location"] == "JÄRFÄLLA, Stockholms län, Sverige"
    assert linked["source_facts"]["worksites"] == [{"source": "workplace_address", "value": {
        "label": "JÄRFÄLLA, Stockholms län, Sverige", "country": "Sverige", "region": "Stockholms län", "city": "JÄRFÄLLA"}}]
    assert linked["description"] and "description" not in linked["raw"]
    assert linked["raw"]["first_published"].endswith("+01:00")
    # Both employer links survive normalization, including the link outside a supported ATS.
    assert ats_lead(linked["application_url"])[0]["kind"] == "teamtailor"
    assert other["application_url"] and not ats_lead(other["application_url"])
    assert unlinked["application_url"] is None


def test_jobstream_reads_each_hour_since_the_last_read_in_its_own_window(monkeypatch):
    requests = []
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: requests.append(parse_qs(urlsplit(url).query)) or [])
    batches = _changes(datetime.now(timezone.utc) - timedelta(hours=3))
    assert len(batches) == len(requests) == 4  # Three hours and the overlap.
    windows = [(query["updated-after"][0], query["updated-before"][0]) for query in requests]
    assert all(end == following for (_, end), (following, _) in zip(windows, windows[1:]))
    assert [through for _, _, through in batches] == sorted(through for _, _, through in batches)


class _Trickle:
    """A response body that arrives a few bytes at a time, splitting characters and items."""

    def __init__(self, body, size=7):
        self.body, self.size = body, size

    def read(self, _limit):
        chunk, self.body = self.body[:self.size], self.body[self.size:]
        return chunk


def test_jobstream_first_read_streams_the_snapshot_in_batches(monkeypatch):
    # A malformed or titleless ad is skipped rather than failing the read.
    ads = [{"id": None, "headline": "Broken"}, {**SERVICES["jobtech"]["window"][0], "id": "1", "headline": " "},
           *SERVICES["jobtech"]["window"][:3]]

    @contextmanager
    def open_response(request, timeout):
        assert request.full_url == "https://jobstream.api.jobtechdev.se/v2/snapshot"
        assert request.get_header("User-agent") == source_http.USER_AGENT
        yield _Trickle(json.dumps(ads, ensure_ascii=False, indent=1).encode())

    monkeypatch.setattr(source_http, "open_response", open_response)
    monkeypatch.setattr(jobtech, "SNAPSHOT_BATCH", 2)
    batches = _changes(None)
    assert [len(postings) for postings, _, _ in batches] == [0, 2, 1]
    # A whole listing reports no removals. Only its last batch reads through, so a snapshot cut short is read again.
    assert all(removed is None for _, removed, _ in batches)
    assert [through is None for _, _, through in batches] == [True, True, False]
    assert [posting["raw"]["id"] for postings, _, _ in batches for posting in postings] == [ad["id"] for ad in ads[2:]]


@pytest.mark.parametrize("body", [b"", b'[{"id": "1"}', b'{"hits": []}', b'[{"id": "1" "x"}' + b" " * 40])
def test_jobstream_snapshot_that_is_not_a_whole_listing_fails_the_read(monkeypatch, body):
    # A malformed item fails once the reader holds more than any ad could need, not at the end of the download.
    monkeypatch.setattr(jobtech, "MAX_PENDING_CHARS", 30)
    with pytest.raises(ValueError):
        list(jobtech.array_items(_Trickle(body)))


def test_forem_export_maps_current_offers_to_le_forem_pages(monkeypatch):
    # Saved offers stay current whatever day the test runs. The expired one ended in 2025.
    current = [{**offer, "datefindiffusion": "9999-12-31"} for offer in SERVICES["forem"][:2]]
    townless = {**current[0], "numerooffreforem": "1", "lieuxtravaillocalite": None, "nomemployeur": None}
    malformed = {**current[0], "numerooffreforem": None}
    monkeypatch.setattr(source_http, "fetch_json",
                        lambda url, **_: [*current, SERVICES["forem"][2], townless, malformed])
    direct, partner, regional = collector.collect({"kind": "forem", "url": _FOREM, "name": "Le Forem"})
    # An offer that names no employer is not credited to Le Forem.
    assert regional["company"] == "Not disclosed"
    assert regional["location"] == "Belgique, Province de Liège, RÉGION WALLONNE"
    assert {posting["key"] for posting in (direct, partner)} == {
        "forem:www.odwb.be:offres-d-emploi-forem:2177353", "forem:www.odwb.be:offres-d-emploi-forem:2177023"}
    assert direct["url"] == "https://www.leforem.be/recherche-offres/offre-detail/2177353"
    assert direct["application_url"] is None and direct["company"] == "S.C.T.R."
    assert "Languages:\nFrançais, Anglais, Néerlandais, Roumain" in direct["description"]
    # The feed repeats a town in another case, and names the partner board the offer came from.
    assert partner["location"] == "BLEGNY" and partner["raw"]["source"] == "Jobat"
    assert partner["source_facts"]["worksites"] == [{"source": "lieuxtravaillocalite[0]",
                                                     "value": {"label": "BLEGNY", "country": "BE"}}]


@pytest.mark.parametrize("url", [_JOBSTREAM, _FOREM])
def test_employment_service_feeds_are_index_sources_that_no_workspace_watches(url):
    from rolewatch.boards import FEEDS

    assert url in {feed for feed, _ in FEEDS.values()}
    with pytest.raises(ValueError):
        watchable_board(url)


def test_egress_proxy_accepts_urls_and_webshare_list_lines():
    assert source_http.proxy_url("http://u:p@1.2.3.4:6000") == "http://u:p@1.2.3.4:6000"
    assert source_http.proxy_url("1.2.3.4:6000:u:p:x") == "http://u:p:x@1.2.3.4:6000"


CAREERS = "https://werkenbij.vanderzee.nl"
CAREERS_SITEMAP = f"{CAREERS}/vacature-sitemap.xml"
WWW = "https://www.vanderzee.nl"


def test_jsonld_read_keeps_complete_live_postings_and_skips_pages_robots_or_the_host_rule_out(jsonld_site):
    reads = jsonld_site.reads
    postings = collector.collect({"kind": "jsonld", "url": CAREERS_SITEMAP, "name": "Van der Zee Logistiek"})

    assert [posting["title"] for posting in postings] == ["Chauffeur CE", "Planner", "Heftruckchauffeur"]
    chauffeur = postings[0]
    assert chauffeur["key"] == posting_key("jsonld", CAREERS_SITEMAP, "/vacatures/chauffeur-ce/")
    assert chauffeur["company"] == "Van der Zee Logistiek"
    assert chauffeur["salary_cap"] == {"currency": "EUR", "annual_maximum": 43200}
    assert chauffeur["source_facts"]["worksites"][0]["value"] == {"country": "NL", "region": "OV", "city": "Zwolle"}
    # The page missing datePosted and hiringOrganization, the expired page, and the filled page that now redirects
    # are not postings.
    assert {f"{CAREERS}/vacatures/{slug}/" for slug in ("magazijnmedewerker", "teamleider", "vervuld")} <= set(reads)
    assert not any("/intern/" in url or "andere-site" in url for url in reads)
    # A new page that fails waits like a page without a posting, without failing the site's read.
    jsonld_site.pages[f"{CAREERS}/vacatures/magazijnmedewerker/"] = 500
    outcomes = {}
    assert len(collector.collect({"kind": "jsonld", "url": CAREERS_SITEMAP, "name": "Van der Zee Logistiek"},
                                 outcomes=outcomes)) == 3
    assert posting_key("jsonld", CAREERS_SITEMAP, "/vacatures/magazijnmedewerker/") in outcomes["without_posting"]
    # Any host is a JobPosting site, so only a validated harvest registers one.
    with pytest.raises(ValueError):
        watchable_board(CAREERS_SITEMAP)


def test_jsonld_crawl_reads_new_pages_up_to_the_limit_and_reuses_known_postings(jsonld_site, monkeypatch):
    reads = jsonld_site.reads
    board = {"kind": "jsonld", "url": CAREERS_SITEMAP, "name": "Van der Zee Logistiek"}
    planner, = [posting for posting in collector.collect(board) if posting["title"] == "Planner"]
    monkeypatch.setitem(ADAPTERS, "jsonld", replace(ADAPTERS["jsonld"], new_detail_limit=1))
    reads.clear()

    postings = collector.collect(board, known_postings={planner["key"]: planner}, refresh=lambda _key: False)

    assert [posting["title"] for posting in postings] == ["Planner", "Chauffeur CE"]
    assert reads == [f"{CAREERS}/robots.txt", CAREERS_SITEMAP, f"{CAREERS}/vacatures/chauffeur-ce/"]

    # A known page that drops its markup keeps its posting until the posting's validThrough passes.
    jsonld_site.pages[f"{CAREERS}/vacatures/planner/"] = "<html><body>Planner</body></html>"
    refreshed = lambda known: collector.collect(board, known_postings={planner["key"]: known},
                                                refresh=lambda _key: True, outcomes=outcomes)
    outcomes = {}
    assert planner in refreshed(planner) and not outcomes.get("gone")
    lapsed = {**planner, "raw": {**planner["raw"], "jobPosting": {**planner["raw"]["jobPosting"],
                                                                  "validThrough": "2026-01-01"}}}
    assert lapsed not in refreshed(lapsed) and outcomes["gone"] == {planner["key"]}


@pytest.mark.parametrize(("valid_through", "now", "is_expired"), [
    ("2026-12-08", datetime(2026, 12, 8, 23, 59, tzinfo=UTC), False),
    ("2026-12-08", datetime(2026, 12, 9, tzinfo=UTC), True),
    ("20261208", datetime(2026, 12, 8, 23, 59, tzinfo=UTC), False),
    ("2026-12-08T12:00:00+01:00", datetime(2026, 12, 8, 11, 30, tzinfo=UTC), True),
    ("2026-12-08T12:00:00", datetime(2026, 12, 8, 11, 30, tzinfo=UTC), False),
    ("9999-12-31", datetime(2026, 12, 8, tzinfo=UTC), False),
    ("soon", datetime(2026, 12, 8, tzinfo=UTC), False),
    (None, datetime(2026, 12, 8, tzinfo=UTC), False),
])
def test_valid_through_expires_a_posting_once_it_has_passed(valid_through, now, is_expired):
    assert jsonld.expired({"validThrough": valid_through}, now) is is_expired


def test_jsonld_posting_repeated_in_an_seo_graph_is_one_posting(jsonld_site):
    pages = jsonld_site.pages
    url = f"{CAREERS}/vacatures/planner/"
    job = json.loads(pages[url].split('<script type="application/ld+json">')[2].split("</script>")[0])
    graph = {"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, {**job, "url": url}]}
    pages[url] = pages[url].replace("</head>", f'<script type="application/ld+json">{json.dumps(graph)}</script></head>')
    assert jsonld.read_page(None, url)["jobPosting"]["url"] == url


@pytest.mark.parametrize(("domain", "sources"), [
    ("werkenbij.vanderzee.nl", [{"kind": "jsonld", "url": CAREERS_SITEMAP, "name": "Van der Zee Logistiek",
                                 "aggregator": False}]),
    # A staffing site whose postings name its clients is an aggregator.
    ("dewolffwerkt.nl", [{"kind": "jsonld", "url": "https://dewolffwerkt.nl/job_listing-sitemap.xml",
                          "name": "dewolffwerkt.nl", "aggregator": True}]),
])
def test_jsonld_validation_registers_job_sitemaps_from_a_sitemap_index(jsonld_site, monkeypatch, domain, sources):
    assert jsonld.discover(domain) == sources
    # Job sitemaps found before the sitemap limit are kept.
    monkeypatch.setattr(jsonld, "MAX_SITEMAP_FILES", 3)
    assert jsonld.discover(domain) == sources


@pytest.mark.parametrize(("domain", "robots", "default_sitemap"), [
    # WordPress answers /sitemap.xml with a redirect to its index.
    ("werkenbij.vanderzee.nl", "User-agent: rolewatch\nDisallow: /vacatures/intern/\n", (301, "/sitemap_index.xml")),
    ("vanderzee.nl", "", (301, f"{WWW}/sitemap.xml")),
    ("vanderzee.nl", f"Sitemap: {WWW}/sitemap_index.xml\n", 404),
    ("werkenbij.vanderzee.nl", "User-agent: *\nDisallow: /vacatures/intern/\n"
                               "Sitemap: http://werkenbij.vanderzee.nl/sitemap_index.xml\n", 404),
    # The bare domain does not resolve.
    ("vanderzee.nl", URLError("Name or service not known"), 404),
])
def test_jsonld_validation_follows_a_site_to_its_sitemaps_on_its_host_or_the_www_host(jsonld_site, domain, robots,
                                                                                     default_sitemap):
    pages = jsonld_site.pages
    pages |= {url.replace(CAREERS, WWW): body.replace(CAREERS, WWW) if isinstance(body, str) else body
              for url, body in list(pages.items()) if url.startswith(CAREERS)}
    pages[f"https://{domain}/robots.txt"] = robots
    pages[f"https://{domain}/sitemap.xml"] = default_sitemap
    found, = jsonld.discover(domain)
    assert found["url"] == (CAREERS if domain.startswith("werkenbij") else WWW) + "/vacature-sitemap.xml"


def test_jsonld_site_whose_robots_txt_refuses_the_crawler_is_blocked(jsonld_site):
    pages = jsonld_site.pages
    pages[f"{CAREERS}/robots.txt"] = 403
    with pytest.raises(jsonld.SiteBlocked):
        jsonld.discover("werkenbij.vanderzee.nl")


@pytest.mark.parametrize(("failure", "raised"), [(503, HTTPError), (TimeoutError(), TimeoutError), (404, ValueError)])
def test_jsonld_validation_tries_again_when_the_job_sitemap_did_not_answer(jsonld_site, failure, raised):
    jsonld_site.pages[CAREERS_SITEMAP] = failure
    jsonld_site.pages["https://www.werkenbij.vanderzee.nl/robots.txt"] = URLError("Name or service not known")
    with pytest.raises(raised):  # The harvest retries a transient failure and rejects a missing sitemap.
        jsonld.discover("werkenbij.vanderzee.nl")


@pytest.mark.parametrize(("broken", "failure"), [
    (f"{CAREERS}/page-sitemap.xml", 503), (f"{CAREERS}/page-sitemap.xml", TimeoutError()), (f"{CAREERS}/", 403),
    (f"{CAREERS}/over-ons/", (302, f"{CAREERS}/")),
])
def test_jsonld_validation_keeps_a_job_sitemap_when_another_part_of_the_site_fails(jsonld_site, broken, failure):
    pages = jsonld_site.pages
    pages[broken] = failure
    found, = jsonld.discover("werkenbij.vanderzee.nl")
    assert found["url"] == CAREERS_SITEMAP
