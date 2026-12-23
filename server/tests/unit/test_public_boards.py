import json
from contextlib import nullcontext
from contextvars import ContextVar, copy_context
from collections import deque
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from html import escape
from io import BytesIO
from pathlib import Path
from threading import Barrier, Event, Semaphore
from time import sleep
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from rolewatch import collector, paid_usage, site_publisher, source_http, telemetry
from rolewatch.boards import (ADAPTERS, application, ats_lead, board_name, jobtech, jsonld, posting_key, validate_source, watchable_board, workday)
from rolewatch.boards.common import MovingListing, pages, public_url
from rolewatch.collector import BoardRead, DetailHistory
from tests.saved_feeds import ATS_FEEDS, card, saved_feed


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
            raise HTTPError(request.full_url, response.pop("status", 429), "Too Many Requests", response, BytesIO())
        return BytesIO(response if response is not None else b"{}")

    monkeypatch.setattr(source_http.OPENER, "open", open_request)
    monkeypatch.setattr(workday, "monotonic", lambda: now[0])
    monkeypatch.setattr(source_http, "time", lambda: 0)
    monkeypatch.setattr(workday, "sleep", advance)
    monkeypatch.setattr(workday, "_lanes", {})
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
    read, = collector.collect_boards([(board, {})], collector.collect, check_cancelled=check_cancelled)
    assert isinstance(read.failure, CancelledError)
    assert [method for _, method, _ in calls] == expected_methods


@pytest.mark.parametrize("retry_after", ["90", "Thu, 01 Jan 1970 00:01:30 GMT"])
def test_an_index_read_waits_out_rests_that_grow_while_429s_continue(workday_http, retry_after):
    responses, calls, _ = workday_http
    responses.extend([{"Retry-After": retry_after}, {}, {}, None, *[None] * 30])
    index_read = workday.request_context(None, max_wait=None)

    assert index_read.run(workday.fetch_json, _WORKDAY_LIST) == {}
    assert [at for _, _, at in calls] == [100.0, 190.0, 310.0, 550.0]
    # Another tenant on the same IP keeps the lane's pace, which the 429s slowed and each success quickens.
    for _ in range(30):
        index_read.run(workday.fetch_json, _WORKDAY_DETAIL)
    gaps = [later - earlier for (_, _, earlier), (_, _, later) in zip(calls[3:], calls[4:])]
    assert gaps[0] == 16 and gaps == sorted(gaps, reverse=True) and gaps[-1] < 8


def test_a_503_fails_only_its_own_request(workday_http):
    responses, calls, _ = workday_http
    responses.extend([{"status": 503}, None])
    with pytest.raises(HTTPError) as outage:
        workday.fetch_json(_WORKDAY_LIST)
    assert outage.value.code == 503
    assert workday.fetch_json(_WORKDAY_DETAIL) == {} and calls[-1][2] == 102.0  # The IP keeps its pace.


def test_429s_already_in_flight_slow_the_lane_once(workday_http, monkeypatch):
    responses, calls, _ = workday_http
    both_sent = Barrier(2, timeout=5)
    open_request = source_http.PROXY_OPENERS[0].open
    # Both requests are sent before either 429 comes back.
    monkeypatch.setattr(source_http, "PROXY_OPENERS", (SimpleNamespace(open=lambda request, *, timeout: (
        both_sent.wait(), open_request(request, timeout=timeout))[1]),))
    responses.extend([{}, {}])
    with ThreadPoolExecutor(max_workers=2) as pool:
        reads = [pool.submit(workday.fetch_json, url) for url in (_WORKDAY_LIST, _WORKDAY_DETAIL)]
    assert all(isinstance(read.exception(), workday.WorkdayRateLimited) for read in reads) and len(calls) == 2
    lane = workday._lanes[0]
    assert (lane.rest, lane.interval) == (60, 4)


def test_a_stopped_index_read_keeps_the_details_it_fetched(workday_http):
    responses, calls, _ = workday_http
    responses.extend([json.dumps({"total": 2, "jobPostings": [
        {"externalPath": f"/job/Engineer_JR{number}", "title": "Engineer"} for number in (1, 2)]}).encode(),
        b'{"jobPostingInfo":{"jobReqId":"JR1","title":"Engineer","jobDescription":"Build pipelines."}}'])
    board, _ = source("https://first.wd1.myworkdayjobs.com/Careers/job/Engineer_JR1")
    index_run = copy_context()
    # The run ends once the first detail is read.
    index_run.run(source_http.stop_reads.set, lambda: len(calls) == 2)

    read, = index_run.run(lambda: list(collector.collect_boards(
        [(board, {})], collector.collect, check_cancelled=lambda: None, workday_wait=None)))
    assert len(calls) == 2 and len(read.postings) == 1
    assert read.stopped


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
    read, = collector.collect_boards([(board, {})], collector.collect, check_cancelled=check_cancelled)
    assert isinstance(read.failure, CancelledError)
    assert len(calls) == 1
    assert 0 < sum(sleeps) <= 1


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


def test_a_throttled_lane_defers_its_boards_to_a_second_pass_after_the_rest(workday_http, monkeypatch, capsys):
    responses, calls, _ = workday_http
    opening = b'{"jobPostingInfo":{"jobReqId":"JR1","title":"Engineer","jobDescription":"Build pipelines."}}'
    responses.extend([{"Retry-After": "60"}, opening, opening, opening, {"Retry-After": "60"}])
    checks = []
    for index in range(4):
        url = f"https://fixture{index}.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1"
        checks.append((source(url)[0], {"exact_urls": [url]}))
    workday_open = source_http.OPENER.open
    monkeypatch.setattr(source_http.OPENER, "open", lambda request, *, timeout: (
        BytesIO(b"[]") if request.host == "api.lever.co" else workday_open(request, timeout=timeout)))
    checks.append((source("https://jobs.lever.co/fixture/engineer")[0], {}))

    with telemetry.context(run_id="test-run", workspace_id="test-workspace"):
        results = list(collector.collect_boards(checks, collector.collect, check_cancelled=lambda: None, concurrency=1))

    # The boards that found the lane resting are read first once it rests out. The one that drew the 429 goes last,
    # and fails at its next rest: the second pass already waited out the one rest it allows in all.
    hosts = [host for host, _, _ in calls]
    assert hosts == [f"fixture{index}.wd3.myworkdayjobs.com" for index in (0, 1, 2, 3, 0)]
    assert calls[1][2] == 160.0
    assert sum(len(read.postings) for read in results) == 3
    failures = [read.failure for read in results if not read.complete]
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
    postings = collector.collect(board)
    assert {posting["key"].rsplit(":", 1)[-1] for posting in postings} == {req.lower() for req in requisitions}
    assert [payload["offset"] for _, payload in calls if payload is not None] == [0, 20, 40]
    assert len([call for call in calls if call[1] is None]) == len(requisitions)
    # A saved opening listed without a link stays, reused as it was last read.
    known, = collector.collect(board, exact_urls=[public.replace("JR1234", "R34097")])
    calls.clear()
    crawled = collector.collect(board, history=DetailHistory({known["key"]: known}, lambda _key: False))
    assert known in crawled and not any(url.endswith("R34097") for url, payload in calls if payload is None)
    calls.clear()
    opening, = collector.collect(board, exact_urls=[public])
    assert opening["key"] == key and opening["description"] == "Own production agent orchestration."
    assert opening["location"] == "Hybrid, United States | Remote, Brazil"
    assert opening["location_evidence"] == "Hybrid, United States | Remote, Brazil"
    assert len(calls) == 1 and calls[0][1] is None and opening["url"] == public
    # A listing whose total changes during every pass is still read for the pages it names, but only as a partial
    # read, so nothing it may have skipped closes.
    rows.append({"externalPath": "/job/NY/Agent-Engineer_JR9999"})

    def moving(url, payload=None):
        if payload is None and url.endswith("JR1234"):
            raise HTTPError(url, 404, "Posting unavailable", None, None)
        return {**fetch(url, payload), "total": len(rows) - 1} if payload and payload["offset"] == 0 else fetch(url, payload)

    monkeypatch.setattr(workday, "fetch_json", moving)
    with pytest.raises(collector.PartialBoardRead) as partial:
        collector.collect(board)
    # Even the saved page that is gone closes nothing, as the listing may have missed its live alternate.
    assert len(partial.value.postings) == len(requisitions) and not partial.value.closed_keys


def test_workday_refresh_treats_missing_saved_postings_as_absent(monkeypatch):
    public = "https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1234"
    board, key = source(public)
    rows = []

    def fetch(url, payload=None):
        if payload is not None:
            return {"total": len(rows), "jobPostings": rows}
        raise HTTPError(url, 404 if url.endswith("JR1234") else 410, "Posting unavailable", None, None)

    monkeypatch.setattr(workday, "fetch_json", fetch)
    rows.append({"externalPath": "/job/Engineer_JR1234"})
    details = BoardRead(board)
    assert collector.collect(board, history=DetailHistory({key: {"url": public}}, lambda _: True), read=details) == []
    assert details.gone == {key}


def test_workday_retry_keeps_verified_postings_without_restoring_rejected_closure_evidence():
    board, _ = source("https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1234")
    failures = iter([
        collector.PartialBoardRead([{"key": "earlier"}], HTTPError(board["url"], 429, "Throttled", None, None),
                                   closed_keys=["closed-on-first-attempt"]),
        collector.PartialBoardRead([{"key": "later"}], TimeoutError("Alternate page unavailable"), closed_keys=["later"]),
    ])

    def read(_board, **_):
        raise next(failures)

    read, = collector.collect_boards([(board, {})], read, check_cancelled=lambda: None)
    assert read.postings == [{"key": "earlier"}, {"key": "later"}]
    assert not read.gone


@pytest.mark.parametrize("exact", [False, True], ids=["listing-alias", "saved-alias"])
def test_workday_preserves_opening_when_an_alternate_link_cannot_be_read(monkeypatch, exact):
    public = "https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1234"
    alternate = "/job/New-Engineer_JR1234-1"
    board, key = source(public)

    def fetch(url, payload=None):
        if payload is not None:
            assert not exact
            return {"total": 1, "jobPostings": [{"externalPath": alternate}]}
        if url.endswith("JR1234"):
            raise HTTPError(url, 404, "Posting unavailable", None, None)
        raise HTTPError(url, 500, "Alternate detail unavailable", None, None)

    monkeypatch.setattr(workday, "fetch_json", fetch)
    options = {"exact_urls": [public.split("/job/")[0] + alternate, public]} if exact else {"history": DetailHistory({key: {"key": key, "url": public}}, lambda _: True)}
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
    assert opening["location"] == "United States | Brazil" and card(opening)[0] == "remote"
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
    assert card(opening)[0] == "hybrid"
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
    assert closed not in {ats_lead(posting["url"])[1] for posting in postings}


def test_ats_job_hosts_feed_the_harvest():
    for case in ATS_FEEDS:
        job_url = case["closed"]
        assert any(urlsplit(job_url).hostname.endswith(domain) for domain in ADAPTERS[case["kind"]].search_domains)
        assert watchable_board(job_url) == (case["kind"], case["board"])


@pytest.mark.parametrize(("url", "location", "workplace", "salary"), [
    ("https://channable.recruitee.com/o/senior-engineering-manager-infra-platform-group", "Utrecht, Netherlands",
     "hybrid", "EUR 100,000 – 120,000 per year"),
    ("https://hostaway.recruitee.com/o/staff-product-manager-money-movement-100-remote-emea",
     "Armenia | Austria | Belgium | Bosnia and Herzegovina", "remote", None),
    ("https://1komma5grad.jobs.personio.de/job/2712319", "Münster", None, "EUR 36,000 – 50,000 per year"),
    ("https://1komma5grad.jobs.personio.de/job/2901011", "Hamburg | Berlin", None, None),
    ("https://lush.pinpointhq.com/en/postings/2a266a23-0863-447a-be64-41212d6dc7f8", "Villawood - Hybrid", "hybrid",
     "AUD 90,000 – 110,000 per year"),
    ("https://crcfo.bamboohr.com/careers/109", "Boston, Massachusetts, United States", "remote", None),
    ("https://ats.rippling.com/dlb-associates/jobs/43287c91-dce8-43b8-a750-72bc622a9586", "Remote (United States)",
     "remote", "USD 165,000 – 185,000 per year (US)"),
])
def test_saved_ats_feed_maps_location_workplace_and_pay(monkeypatch, url, location, workplace, salary):
    case = next(case for case in ATS_FEEDS if case["board"] == ats_lead(url)[0]["url"])
    posting = next(posting for posting in saved_feed(monkeypatch, case) if posting["url"] == url)
    assert (posting["location"], *card(posting)) == (location, workplace, salary)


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
    detail = next(url for url in case["responses"] if not url.endswith("/jobs"))
    payload = 404 if change == "gone" else {
        **case["responses"][detail], "url": "https://ats.rippling.com/other/jobs/" + detail.rsplit("/", 1)[1]}
    with pytest.raises((HTTPError, ValueError)):
        saved_feed(monkeypatch, {**case, "responses": {**case["responses"], detail: payload}})


def test_rippling_reads_an_opening_listed_under_several_locations_once(monkeypatch):
    case = next(case for case in ATS_FEEDS if case["kind"] == "rippling")
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_kwargs: case["responses"][url])
    assert ADAPTERS["rippling"].detail_targets({"url": case["board"]}, set(), exact_only=False) == [
        "43287c91-dce8-43b8-a750-72bc622a9586"]


def test_incomplete_listing_is_an_error():
    with pytest.raises(ValueError, match="pagination"):
        pages(lambda _: {"content": [{"id": 1}], "total": 2}, "content", "total", lambda row: row["id"])


@pytest.mark.parametrize("first_page_total", [False, True], ids=["total-per-page", "total-on-first-page"])
@pytest.mark.parametrize("change", ["added-before", "added-after", "removed"])
def test_a_listing_that_changes_while_read_is_read_again(change, first_page_total):
    # Rows change after the first page: the pass that saw it starts over, and the next pass reads every live row.
    board, calls = list("ABCDEF"), []

    def fetch(offset):
        if len(calls) == 1:
            {"added-before": lambda: board.insert(0, "N"), "added-after": lambda: board.insert(4, "N"),
             "removed": lambda: board.remove("A")}[change]()
        calls.append(offset)
        total = len(board) if offset == 0 or not first_page_total else 0
        return {"content": [{"id": row} for row in board[offset:offset + 2]], "total": total}

    rows = pages(fetch, "content", "total", lambda row: row["id"], first_page_total=first_page_total, page_size=2)
    assert [row["id"] for row in rows] == board

    # A listing that keeps changing fails, so no read closes a row it skipped.
    def busy(offset):
        board.insert(0, f"N{offset}-{len(board)}")
        return {"content": [{"id": row} for row in board[offset:offset + 2]], "total": len(board)}

    with pytest.raises(MovingListing, match="pagination") as moving:
        pages(busy, "content", "total", lambda row: row["id"], first_page_total=first_page_total, page_size=2)
    # It keeps every row its passes read, for a read that closes nothing.
    assert {row["id"] for row in moving.value.rows} <= set(board) and moving.value.rows
    # Nor does a pass read on without end past a total reported once.
    endless = lambda offset: {"content": [{"id": offset}, {"id": offset + 1}], "total": 4 if offset == 0 else 0}
    with pytest.raises(ValueError, match="pagination"):
        pages(endless, "content", "total", lambda row: row["id"], first_page_total=True, page_size=2)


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
    ("São Paulo", "BR", [], "Hybrid Work", "hybrid", "São Paulo, Brazil"),
    ("Remote", None, [], None, "remote", "Remote"),
])
def test_workday_country_and_remote_options_reach_screening(
    monkeypatch, place, country, extra, remote_type, workplace, display_location,
):

    url = "https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1234"
    board, _ = source(url)
    monkeypatch.setattr(workday, "fetch_json", lambda _: {"jobPostingInfo": {
        "jobReqId": "JR1234", "title": "Engineer", "jobDescription": "Build systems.", "location": place,
        "jobRequisitionLocation": {"country": {"alpha2Code": country}}, "remoteType": remote_type,
        "additionalLocations": extra, "timeType": "Full time"}})
    opening, = collector.collect(board, exact_urls=[url])
    assert card(opening)[0] == workplace
    assert opening["location"] == opening["location_evidence"] == display_location
    assert opening["raw"]["jobPostingInfo"]["jobRequisitionLocation"]["country"]["alpha2Code"] == country


@pytest.mark.parametrize(("board_host", "public_host"), [
    ("virtasant.teamtailor.com", "virtasant.teamtailor.com"),
    ("keyrusbrazil.teamtailor.com", "jobs.keyrus.com.br"),
])
def test_teamtailor_feed_and_exact_pages_agree(monkeypatch, board_host, public_host):
    url = f"https://{board_host}/jobs/123-engineer"
    public_url = f"https://{public_host}/jobs/123-engineer"
    board, _ = ats_lead(url)
    assert ats_lead(public_url) == ats_lead(url)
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
    assert posting["location_evidence"] == "United States" and card(posting) == ("remote", "USD 50,000 – 60,000 per year")
    assert posting["url"] == public_url
    assert collector.collect(board, exact_urls=[public_url]) == [posting]
    assert calls[-1] == public_url
    job["identifier"] = ["123"]
    with pytest.raises(ValueError, match="identifier"):
        collector.collect(board, exact_urls=[url])


def test_a_teamtailor_board_that_links_to_the_companys_own_domain_keeps_its_job_addresses(monkeypatch):
    url = "https://acme.teamtailor.com/jobs/123-engineer"
    board, _ = ats_lead(url)
    job = {"@type": "JobPosting", "identifier": {"value": "123"}, "title": "Engineer", "description": "Build data systems"}
    items = [{"url": "https://careers.acme.example/jobs/123-engineer", "_jobposting": job}]

    def fetch(target, _accept, **_options):
        if target == url:
            raise HTTPError(target, 301, "Moved Permanently", {}, None)
        return json.dumps({"version": "https://jsonfeed.org/version/1.1", "items": items}).encode()

    monkeypatch.setattr(source_http, "fetch", fetch)
    posting, = collector.collect(board)
    assert posting["url"] == url
    assert collector.collect(board, exact_urls=[url]) == [posting]
    # A job in another language keeps its address, and one of a sister company's board is left to that board.
    items[0]["url"] = "https://acme.teamtailor.com/fr/jobs/123-engineer"
    items.append({"url": "https://other.teamtailor.com/jobs/124-engineer", "_jobposting": job})
    posting, = collector.collect(board)
    assert posting["url"] == items[0]["url"] and ats_lead(posting["url"]) == ats_lead(url)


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
    assert job["raw"]["id"] == req and card(job)[0] == "remote"
    with pytest.raises(ValueError, match="identity"):
        collector.collect(board, exact_urls=[url.replace(req, "12345678")])


@pytest.mark.parametrize("terms", ["Remote from Latin America on US time zones.", "Type: Remote | Brazil, Mexico, Chile, or Colombia"])
def test_teamtailor_keeps_explicit_remote_region_alongside_client_metadata(monkeypatch, terms):
    url = "https://careers.flylance.com/jobs/745538-engineer"
    board, _ = ats_lead(url)
    assert board["name"] == board_name("teamtailor", board["url"]) == "Flylance"
    detail = {"@type": "JobPosting", "identifier": {"value": "745538"}, "title": "Engineer",
              "description": "Serve US clients. " + terms,
              "applicantLocationRequirements": {"name": "United States"}, "jobLocationType": "TELECOMMUTE"}
    monkeypatch.setattr(source_http, "fetch", lambda *args:
                        f'<script type="application/ld+json">{json.dumps(detail)}</script>'.encode())
    job, = collector.collect(board, exact_urls=[url])
    assert card(job)[0] == "remote"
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
    # Watching the careers page or a job link labels the board with the site's employer, not its path.
    assert {board_name(kind, board_url, link) for link in (None, board_url, job_url)} == {board["name"]} != {"open-positions", "careers"}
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
    assert card(listings[0])[0] == "remote"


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


def test_a_crawl_read_stays_complete_when_listed_ads_fail_unless_every_page_does(monkeypatch):
    public = "https://jobs.smartrecruiters.com/Sample/{}-engineer"
    board, _ = source(public.format(1001))
    ids = [str(n) for n in range(1001, 1008)]
    broken = {"1002": "empty", "1003": "timeout"}

    def fetch(url, payload=None):
        if "?" in url:
            return {"totalFound": len(ids), "content": [{"id": req} for req in ids]}
        req = url.rsplit("/", 1)[1]
        if broken.get(req) == "timeout":
            raise TimeoutError("posting timed out")
        text = "" if broken.get(req) == "empty" else "Build systems."
        return {"id": req, "name": "Engineer", "postingUrl": public.format(req),
                "jobAd": {"sections": {"description": {"text": text}}}}

    monkeypatch.setattr(source_http, "fetch_json", fetch)
    key = lambda req: posting_key("smartrecruiters", board["url"], req)
    del broken["1003"]
    known = {posting["key"]: posting for posting in collector.collect(board, exact_urls=[public.format(1003)])}
    broken["1003"] = "timeout"
    # A new ad with an empty body waits like a page without a posting, and a known ad whose page times out keeps its
    # last read, so the read is complete and closes what the board no longer lists.
    details = BoardRead(board)
    postings = collector.collect(board, history=DetailHistory(known, lambda _key: True), read=details)
    assert sorted(posting["key"] for posting in postings) == sorted(key(req) for req in ids if req != "1002")
    assert details.without_posting == {key("1002")}
    # Where no page key matches a saved posting, as on career sites keyed by an ID their pages carry, a failed page may
    # be a known posting, so the read stays partial rather than closing it.
    with pytest.raises(collector.PartialBoardRead):
        collector.collect(board, history=DetailHistory({"saved-elsewhere": known[key("1003")]}, lambda _key: True))
    # A read whose every page fails, at least five, fails: a broken reader, not broken ads.
    broken.update(dict.fromkeys(ids, "empty"))
    details = BoardRead(board)
    with pytest.raises(ValueError, match="Invalid SmartRecruiters posting details"):
        collector.collect(board, history=DetailHistory({}, lambda _key: True), read=details)
    assert details.retry == {key(req) for req in ids} and not details.without_posting  # Retried next crawl, not parked for days.


def test_workday_pages_sharing_a_shortened_requisition_are_two_postings(monkeypatch):
    board, _ = source("https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1")
    paths = ["/job/Engineer_JR1", "/job/Remote/Engineer_JR1-2"]

    failing = set()

    def fetch(url, payload=None):
        if payload is not None:
            return {"total": 2, "jobPostings": [{"externalPath": path, "title": "Engineer"} for path in paths]}
        if url.endswith(tuple(failing)):
            raise ValueError("Invalid Workday posting details")
        return {"jobPostingInfo": {"jobReqId": url.rsplit("_", 1)[1], "title": "Engineer", "canApply": True,
                                   "jobDescription": "Build systems."}}

    monkeypatch.setattr(workday, "fetch_json", fetch)
    first = collector.collect(board)
    assert len(first) == 2
    known = {posting["key"]: posting for posting in first}
    # A reread that refreshes both keeps both, though their pages shorten to the same requisition.
    history = DetailHistory(known, lambda _key: True)
    assert collector.collect(board, history=history) == first
    # A failed Workday page cannot be matched to the posting it saved, so the read stays partial and closes nothing.
    failing.add("JR1-2")
    with pytest.raises(collector.PartialBoardRead):
        collector.collect(board, history=history)


def test_oracle_listing_skips_deleted_requisitions_and_fails_on_a_repeated_page(monkeypatch):
    from rolewatch.boards import oracle

    pages = iter([{"requisitionList": [{"Id": "1"}, {"Id": "2_2_ORA_DELETED"}]}])
    monkeypatch.setattr(oracle, "_listing_page", lambda _source, _offset: next(pages))
    assert oracle._targets({"url": _ORACLE}, (), exact_only=False) == ["1"]
    monkeypatch.setattr(oracle, "LISTING_PAGE_SIZE", 1)
    repeated = {"requisitionList": [{"Id": "1"}]}
    monkeypatch.setattr(oracle, "_listing_page", lambda _source, _offset: repeated)
    with pytest.raises(ValueError, match="repeated a listing page"):
        oracle._targets({"url": _ORACLE}, (), exact_only=False)


def test_a_workday_403_with_the_closed_posting_code_is_a_closed_posting_and_any_other_is_an_error(monkeypatch):
    board = "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/Careers/jobs"
    path = "/job/Remote/Engineer_JR1"

    def forbidden(body):
        def fetch(_url, payload=None):
            raise HTTPError(board, 403, "Forbidden", {}, BytesIO(body))
        return fetch

    monkeypatch.setattr(workday, "fetch_json", forbidden(b'{"errorCode": "S22"}'))
    assert workday._workday_detail({"url": board}, path) is None
    monkeypatch.setattr(workday, "fetch_json", forbidden(b'{"errorCode": "other"}'))
    with pytest.raises(HTTPError):
        workday._workday_detail({"url": board}, path)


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
    "apply.workable.com": [
        ("firstname", "First name", True, []),
        ("QA_1", "Which country will you work from?", True, ["Argentina", "Uruguay"]),
    ],
}


@pytest.mark.parametrize("host", FORM_QUESTIONS)
def test_read_form_keeps_every_visible_question_with_its_options(monkeypatch, host):
    path = {"job-boards.greenhouse.io": "jobs/123", "apply.workable.com": "j/A1B2C3D4E5"}.get(host, FORM_JOB_ID)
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
                    {"field": {"title": "Internal referral notes", "isPrivate": True}, "isRequired": True},
                    {"field": {"title": "Retired question", "isDeactivated": True}, "isRequired": True},
                ]},
                {"isHidden": True, "fieldEntries": [
                    {"field": {"title": "What is your citizenship?"}, "isRequired": True},
                ]},
            ]}}}}).encode()

        monkeypatch.setattr(application, "read_response", read)
    elif host == "apply.workable.com":
        pages = {
            f"https://{host}/api/v1/jobs/A1B2C3D4E5/form": [
                {"name": "Personal information", "fields": [{"id": "firstname", "label": "First name", "required": True}]},
                {"name": "Details", "fields": [
                    {"id": "QA_1", "label": "Which country will you work from?", "required": True,
                     "options": [{"name": "1", "value": "Argentina"}, {"name": "2", "value": "Uruguay"}]}]}],
            f"https://{host}/api/v2/accounts/example/jobs/A1B2C3D4E5": {"workplace": "on_site"},
        }
        monkeypatch.setattr(application, "fetch_json", lambda url, **_kwargs: pages[url])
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

    form = application.read_form(posting)
    assert [(question.id, question.label, question.required, question.options)
            for question in form.questions] == FORM_QUESTIONS[host]
    assert form.workplace == ("on_site" if host == "apply.workable.com" else None)


def test_a_workable_opening_is_applied_to_on_its_accounts_page():
    """Workable's own links leave out the account, and the page that says where the job is worked needs it."""
    posting = {"key": "workable:apply.workable.com:example:A1B2C3D4E5", "url": "https://apply.workable.com/j/A1B2C3D4E5",
               "application_url": "https://apply.workable.com/j/A1B2C3D4E5/apply"}
    page = application.application_page(posting)
    assert application.form_target(page) == ("apply.workable.com", "example", "A1B2C3D4E5")
    lever = {"key": "lever:api.lever.co:example:1", "url": "https://example.test/1", "application_url": "https://example.test/1/apply"}
    assert application.application_page(lever) == lever["application_url"]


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


@pytest.mark.parametrize("url, state", [
    # The board answers for another posting.
    ("https://job-boards.greenhouse.io/mismatch/jobs/126", "read_failed"),
    # A requisition that is not a form ID names no form.
    ("https://jobs.lever.co/example/data-engineer", "no_reader"),
    # A Workable page without the workplace it always gave is a failed read, not a job with no workplace.
    ("https://apply.workable.com/example/j/F6A7B8C9D0", "read_failed"),
])
def test_a_form_that_is_incomplete_or_not_the_postings_is_not_read(monkeypatch, url, state):
    monkeypatch.setattr(application, "fetch_json", lambda *_args, **_kwargs: {"id": 127, "questions": []})
    assert application.read_form(url).state == state


def test_an_observed_form_read_is_recorded_as_a_free_call_and_replays_offline(monkeypatch, record_provider_replies):
    url = f"https://jobs.lever.co/observed/{FORM_JOB_ID}"
    html = _LEVER_STANDARD_FORM.format("")
    monkeypatch.setattr(application, "fetch", lambda *_args, **_kwargs: html.encode())
    with record_provider_replies() as (replies, replay):
        form = application.read_form(url)
    [(provider, step, request)] = replies
    assert (provider, step, json.loads(request)) == ("ats_form", "application_requirements", {
        "host": "jobs.lever.co", "board": "observed", "job": FORM_JOB_ID, "format": "form_questions"})
    monkeypatch.setattr(application, "fetch", lambda *_args, **_kwargs: pytest.fail("replay read the form"))
    with paid_usage.replay_provider_calls(replay, providers={"ats_form"}):
        assert application.read_form(url) == form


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



def test_ashby_partial_graphql_response_is_incomplete(monkeypatch):
    url = f"https://jobs.ashbyhq.com/example/{FORM_JOB_ID}"
    monkeypatch.setattr(application, "read_response", lambda *_args, **_kw: json.dumps({
        "data": {"jobPosting": {"id": FORM_JOB_ID, "applicationForm": {"sections": []}}},
        "errors": [{"message": "Partial application response"}],
    }).encode())
    assert application.read_form(url).state == "read_failed"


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
        # Some sections list the job number after a description field too, so the title is the plain value before it.
        "jobdetail.ftl?job=10034215": "<script>{}</script>".format(ENTERPRISE["taleo_detail"].replace(
            "['235666',", "['235666','!*!%3Cp%3EAbout us%3C/p%3E','10034215',", 1)),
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


@pytest.mark.parametrize(("address", "header", "labels"), [
    ({"@type": "PostalAddress", "addressLocality": "UNAVAILABLE", "addressCountry": "UNAVAILABLE"}, "US", ["US"]),
    ("UNAVAILABLE", "US", ["US"]),
    # A country the markup states as an object of its own is no placeholder, so the header doesn't replace it.
    ({"@type": "PostalAddress", "addressLocality": "UNAVAILABLE", "addressCountry": {"@type": "Country", "name": "US"}},
     "Remote", ["US"]),
])
def test_icims_reads_the_page_header_locations_where_the_markup_addresses_are_placeholders(
        monkeypatch, address, header, labels):
    from rolewatch.boards import icims

    job = {**ENTERPRISE["icims_detail_ld"], "url": f"{_ICIMS}/20736/job",
           "jobLocation": [{"@type": "Place", "address": address}]}
    page = (f'<span class="sr-only field-label">Job Locations</span>\n<span >\n{header}</span>'
            f'<script type="application/ld+json">{json.dumps(job)}</script>')
    monkeypatch.setattr(source_http, "fetch_text", lambda _url: page)
    posting = icims._detail({"url": _ICIMS}, "20736")
    assert posting["place_labels"] == labels


@pytest.mark.parametrize("kind, board, posted, closed, text, place", [
    ("oracle", _ORACLE, "210664604", "210668997", "Private Client Advisor", "Silverthorne, CO, United States"),
    ("icims", _ICIMS, "20736", "18242", "Employee Development and Training Manager", "US"),
    ("taleo", _TALEO, "10034215", "10036733", "Patient Care Assistant I", "United States-California-Duarte"),
    ("successfactors", _SUCCESSFACTORS, "16539", None, "Corporate Auditor", "Attendorn|Cologne"),
])
def test_enterprise_site_reads_listing_details_and_skips_closed_keys(
        enterprise_http, kind, board, posted, closed, text, place):
    postings = collector.collect({"kind": kind, "url": board, "name": "Employer"})

    keys = {posting["key"]: posting for posting in postings}
    posting = keys.pop(posting_key(kind, board, posted))
    assert text in posting["title"] and posting["description"]
    assert place in posting["location"] + posting["description"]
    assert ats_lead(posting["url"]) == ({"kind": kind, "name": ats_lead(posting["url"])[0]["name"], "url": board},
                                        posted)
    if closed:
        assert not keys  # The closed requisition's page says so, and it is not an opening.
    else:
        assert [item["raw"]["id"] for item in keys.values()] == ["17737"]


def test_oracle_reads_past_a_slow_detail_and_keeps_listing_order(monkeypatch):
    from rolewatch.boards import oracle

    requisitions = [str(req) for req in range(100, 108)]
    later_page_started = Event()

    def fetch(url, **_kwargs):
        finder = parse_qs(urlsplit(url).query)["finder"][0]
        if "findReqs" in finder:
            offset = int(finder.split("offset=")[1].split(",")[0])
            return {"items": [{"requisitionList": [{"Id": req} for req in requisitions[offset:offset + 2]]}]}
        req = finder.split('Id="')[1].split('"')[0]
        if req == requisitions[0]:
            assert later_page_started.wait(5)
        if req == requisitions[-1]:
            later_page_started.set()
        return {"items": [{"Id": req, "Title": f"Engineer {req}", "ExternalDescriptionStr": "Build pipelines."}]}

    monkeypatch.setattr(oracle, "LISTING_PAGE_SIZE", 2)
    monkeypatch.setattr(source_http, "fetch_json", fetch)
    board = {"kind": "oracle", "url": _ORACLE, "name": "Employer"}
    assert [row["raw"]["id"] for row in collector.collect(board)] == requisitions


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

    def read(source, *, read):
        order.append(source["kind"])
        if order.count(kind) == 2:
            routes[listing] = saved
        return collector.collect(source, read=read)

    results = list(collector.collect_boards([({"kind": kind, "url": board, "name": "Employer"}, {}), (other, {})], read, check_cancelled=lambda: None))

    assert sorted(order[:2]) == sorted([kind, "greenhouse"]) and order[2] == kind
    assert [(item.source["kind"], item.failure) for item in results] == [("greenhouse", None), (kind, None)]
    assert results[-1].postings


def _oracle_detail(routes, req, response):
    routes[f'Id="{req}"'] = routes[f"Id=%22{req}%22"] = response


def test_enterprise_throttle_after_another_detail_failure_still_gets_a_second_pass(enterprise_http):
    routes, _ = enterprise_http
    saved = _enterprise_routes()
    _oracle_detail(routes, "210664604", TimeoutError("timed out"))
    routes['Id="210668997"'] = 429
    reads = []

    def read(source, *, read):
        reads.append(source["kind"])
        if len(reads) == 2:
            routes.update(saved)
        return collector.collect(source, read=read)

    result, = collector.collect_boards([({"kind": "oracle", "url": _ORACLE, "name": "JPMC"}, {})], read, check_cancelled=lambda: None)

    assert len(reads) == 2 and result.complete
    assert [posting["raw"]["id"] for posting in result.postings] == ["210664604"]


def test_failed_second_pass_keeps_postings_read_before_the_throttle(enterprise_http):
    routes, _ = enterprise_http
    routes['Id="210668997"'] = 429
    reads = []

    def read(source, *, read):
        reads.append(source["kind"])
        if len(reads) == 2:
            routes["recruitingCEJobRequisitions?"] = TimeoutError("timed out")
        return collector.collect(source, read=read)

    result, = collector.collect_boards([({"kind": "oracle", "url": _ORACLE, "name": "JPMC"}, {})], read, check_cancelled=lambda: None)

    assert isinstance(result.failure, TimeoutError)
    assert [posting["raw"]["id"] for posting in result.postings] == ["210664604"]


def test_workday_tenant_discovery_registers_each_career_site_in_robots():
    host = "nvidia.wd5.myworkdayjobs.com"

    assert workday.career_sites(host, ENTERPRISE["workday_robots"]) == [
        "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs"]
    assert workday.career_sites("evil.example.com", ENTERPRISE["workday_robots"]) == []


def test_workday_tenant_discovery_reads_robots_once_per_host_the_crawl_index_saw(workday_http):
    responses, calls, _ = workday_http
    responses.extend([ENTERPRISE["workday_robots"].encode(), {"Retry-After": "0"}, {"Retry-After": "0"}])
    urls = ["https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/Engineer_JR1",
            "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite", "https://example.com/careers",
            "https://gone.wd1.myworkdayjobs.com/External", "https://next.wd1.myworkdayjobs.com/External"]

    assert list(workday.tenant_sites(urls)) == [
        ("nvidia.wd5.myworkdayjobs.com", ["https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs"]),
        ("gone.wd1.myworkdayjobs.com", []), ("next.wd1.myworkdayjobs.com", [])]
    # A throttled tenant is asked again after one rest. Its IP then rests longer than the harvest waits, so the
    # next tenant registers nothing this harvest rather than draw more 429s.
    assert [host for host, _, _ in calls] == ["nvidia.wd5.myworkdayjobs.com", *["gone.wd1.myworkdayjobs.com"] * 2]
    assert calls[-1][2] - calls[-2][2] == 60


def test_workday_listing_path_maps_to_the_saved_posting_key():
    board = "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/Careers/jobs"
    requisition = workday.ADAPTER.target_requisition({"url": board}, "/job/Remote/Engineer_JR-0042")
    assert posting_key("workday", board, requisition) == "workday:acme.wd1.myworkdayjobs.com:acme:jr-0042"


def test_egress_proxy_carries_only_enterprise_career_hosts(monkeypatch):
    from rolewatch.boards import ENTERPRISE_KINDS

    assert {"workday", "icims", "oracle", "taleo", "successfactors", "rippling"} == ENTERPRISE_KINDS
    proxies = (object(), object())
    monkeypatch.setattr(source_http, "PROXY_OPENERS", proxies)
    workday_url = "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/Careers/jobs"
    assert source_http.opener(workday_url) in proxies
    # Every request to a host leaves through the same proxy.
    assert source_http.opener(workday_url) is source_http.opener("https://acme.wd1.myworkdayjobs.com/robots.txt")
    assert source_http.opener("https://jpmc.fa.oraclecloud.com/hcmRestApi/x") in proxies
    # A proxied domain covers its subdomains: Rippling's api host refuses Railway's egress.
    assert source_http.opener("https://api.rippling.com/platform/api/ats/v1/board/acme/jobs") in proxies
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
    since = datetime.now(UTC) - timedelta(hours=1, minutes=50)
    _changes(since)
    # A split window is halved until it reads, and the next window starts at the full width again.
    assert spans[:4] == [jobtech.WINDOW, jobtech.WINDOW / 2, jobtech.WINDOW / 4, jobtech.WINDOW]
    monkeypatch.setattr(jobtech, "MIN_WINDOW", timedelta(hours=1))
    with pytest.raises(source_http.ResponseTooLarge):
        _changes(since)


def test_jobstream_window_maps_ads_and_reports_removed_ones(monkeypatch):
    requests = []
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: requests.append(url) or SERVICES["jobtech"]["window"])
    since = datetime.now(UTC) - timedelta(minutes=30)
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
    assert linked["description"] and "description" not in linked["raw"]
    assert linked["raw"]["first_published"].endswith("+01:00")
    # Both employer links survive normalization, including the link outside a supported ATS.
    assert ats_lead(linked["application_url"])[0]["kind"] == "teamtailor"
    assert other["application_url"] and not ats_lead(other["application_url"])
    assert unlinked["application_url"] is None


def test_jobstream_reads_each_hour_since_the_last_read_in_its_own_window(monkeypatch):
    requests = []
    monkeypatch.setattr(source_http, "fetch_json", lambda url, **_: requests.append(parse_qs(urlsplit(url).query)) or [])
    batches = _changes(datetime.now(UTC) - timedelta(hours=3))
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
    assert partner["location"] == "BLEGNY"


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
    assert card(chauffeur)[1] == "EUR 3,000 – 3,600 per month"
    # The page missing datePosted and hiringOrganization, the expired page, and the filled page that now redirects
    # are not postings.
    assert {f"{CAREERS}/vacatures/{slug}/" for slug in ("magazijnmedewerker", "teamleider", "vervuld")} <= set(reads)
    assert not any("/intern/" in url or "andere-site" in url for url in reads)
    # A new page that fails never fails the site's read. One gone for good waits like a page without a posting, and
    # one that may answer next time, such as a server error or a cut reply, is retried by the next crawl.
    key = posting_key("jsonld", CAREERS_SITEMAP, "/vacatures/magazijnmedewerker/")
    for failure, parked in ((404, True), (500, False), (source_http.TruncatedResponse("cut"), False)):
        jsonld_site.pages[f"{CAREERS}/vacatures/magazijnmedewerker/"] = failure
        details = BoardRead({"kind": "jsonld", "url": CAREERS_SITEMAP, "name": "Van der Zee Logistiek"})
        assert len(collector.collect(details.source, read=details)) == 3
        assert [name for name in ("without_posting", "retry") if key in getattr(details, name)] == [
            "without_posting" if parked else "retry"]
    # Any host is a JobPosting site, so only a validated harvest registers one.
    with pytest.raises(ValueError):
        watchable_board(CAREERS_SITEMAP)


def test_jsonld_crawl_reads_new_pages_up_to_the_limit_and_reuses_known_postings(jsonld_site, monkeypatch):
    reads = jsonld_site.reads
    board = {"kind": "jsonld", "url": CAREERS_SITEMAP, "name": "Van der Zee Logistiek"}
    planner, = [posting for posting in collector.collect(board) if posting["title"] == "Planner"]
    monkeypatch.setitem(ADAPTERS, "jsonld", replace(ADAPTERS["jsonld"], new_detail_limit=1))
    reads.clear()

    details = BoardRead(board)
    postings = collector.collect(board, history=DetailHistory({planner["key"]: planner}, lambda _key: False),
                                 read=details)

    assert [posting["title"] for posting in postings] == ["Planner", "Chauffeur CE"]
    assert details.unread_details is True
    assert reads == [f"{CAREERS}/robots.txt", CAREERS_SITEMAP, f"{CAREERS}/vacatures/chauffeur-ce/"]

    # The longest waiting pages to retry get a reserved share of the budget, and untried pages the rest, so neither
    # pages that keep failing nor a batch of newer pages keeps the others unread.
    # Pages listed twice, as in two child sitemaps, are still one read each.
    listed = ADAPTERS["jsonld"].detail_targets
    monkeypatch.setitem(ADAPTERS, "jsonld", replace(ADAPTERS["jsonld"], new_detail_limit=2,
                                                    detail_targets=lambda *args, **kwargs: listed(*args, **kwargs) * 2))
    pages = {posting_key("jsonld", CAREERS_SITEMAP, f"/vacatures/{slug}/"): retry
             for slug, retry in (("heftruckchauffeur", False), ("vervuld", True), ("teamleider", True))}
    reads.clear()
    history = DetailHistory({planner["key"]: planner}, lambda _key: False, pages)
    collector.collect(board, history=history)
    assert reads[2:] == [f"{CAREERS}/vacatures/chauffeur-ce/", f"{CAREERS}/vacatures/vervuld/"]

    # A known page that drops its markup keeps its posting until the posting's validThrough passes.
    jsonld_site.pages[f"{CAREERS}/vacatures/planner/"] = "<html><body>Planner</body></html>"
    def refreshed(known):
        return collector.collect(board, history=DetailHistory({planner["key"]: known}, lambda _key: True),
                                 read=details)

    details = BoardRead(board)
    assert planner in refreshed(planner) and not details.gone
    lapsed = {**planner, "raw": {**planner["raw"], "jobPosting": {**planner["raw"]["jobPosting"],
                                                                  "validThrough": "2026-01-01"}}}
    assert lapsed not in refreshed(lapsed) and details.gone == {planner["key"]}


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


def test_only_two_sitemaps_are_parsed_at_once(monkeypatch):
    free = Semaphore(2)

    def parse(*_):
        assert free.acquire(blocking=False)
        sleep(0.05)  # Time for a third parse to start beside this one.
        free.release()
        return "urlset", {}

    monkeypatch.setattr(jsonld, "_fetch", lambda url, _accept: (url, b""))
    monkeypatch.setattr(jsonld, "_parse_sitemap", parse)
    with ThreadPoolExecutor(3) as pool:
        assert len(list(pool.map(jsonld._sitemap, "abc"))) == 3


def test_a_read_drops_its_listing_before_it_fetches_the_pages(jsonld_site, monkeypatch):
    adapter, dropped = ADAPTERS["jsonld"], Event()

    class Listing(list):
        def __del__(self):
            dropped.set()

    def detail(source, url):
        assert dropped.wait(timeout=5)
        return adapter.fetch_detail(source, url)

    monkeypatch.setitem(ADAPTERS, "jsonld", replace(
        adapter, detail_targets=lambda *args, **options: Listing(adapter.detail_targets(*args, **options)),
        fetch_detail=detail))
    board = {"kind": "jsonld", "url": CAREERS_SITEMAP, "name": "Van der Zee Logistiek"}
    assert len(collector.collect(board, history=DetailHistory({}, lambda _key: False))) == 3


@pytest.mark.parametrize(("domain", "sources"), [
    ("werkenbij.vanderzee.nl", [{"kind": "jsonld", "url": CAREERS_SITEMAP, "name": "Van der Zee Logistiek",
                                 "aggregator": False}]),
    # A staffing site whose postings name its clients is an aggregator.
    ("dewolffwerkt.nl", [{"kind": "jsonld", "url": "https://dewolffwerkt.nl/job_listing-sitemap.xml",
                          "name": "dewolffwerkt.nl", "aggregator": True}]),
])
def test_jsonld_validation_registers_job_sitemaps_from_a_sitemap_index(jsonld_site, monkeypatch, domain, sources):
    assert jsonld.discover(domain, site_publisher.reposts) == sources
    # Job sitemaps found before the sitemap limit are kept.
    monkeypatch.setattr(jsonld, "MAX_SITEMAP_FILES", 3)
    assert jsonld.discover(domain, site_publisher.reposts) == sources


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
    found, = jsonld.discover(domain, site_publisher.reposts)
    assert found["url"] == (CAREERS if domain.startswith("werkenbij") else WWW) + "/vacature-sitemap.xml"


def test_jsonld_site_respects_robots_for_the_site_and_linked_postings(jsonld_site):
    pages = jsonld_site.pages
    pages[f"{CAREERS}/robots.txt"] = 403
    with pytest.raises(jsonld.SiteBlocked):
        jsonld.discover("werkenbij.vanderzee.nl", site_publisher.reposts)

    host = "werkenbij.vanderzee.nl"
    lead = f"https://{host}/vacatures/planner/"
    jsonld_site.pages[f"https://{host}/robots.txt"] = "User-agent: *\nDisallow: /vacatures/"
    with pytest.raises(jsonld.PageWithoutPosting):
        jsonld.discover(host, site_publisher.reposts, job_leads=[lead])
    assert lead not in jsonld_site.reads


def test_invalid_linked_posting_does_not_reject_its_employer_site(jsonld_site):
    from rolewatch import index_harvest

    host = "werkenbij.vanderzee.nl"
    lead = f"{CAREERS}/about/"
    jsonld_site.pages[lead] = source_http.ResponseTooLarge()
    with pytest.raises(jsonld.PageWithoutPosting) as caught:
        jsonld.discover(host, site_publisher.reposts, job_leads=[lead])
    assert index_harvest._outcome(caught.value) == "unverified_lead"
    source, = jsonld.discover(host, site_publisher.reposts)
    assert source["url"] == CAREERS_SITEMAP


def test_jsonld_site_with_no_robots_txt_is_open_and_one_that_cannot_answer_is_tried_again(jsonld_site):
    host = "werkenbij.vanderzee.nl"
    jsonld_site.pages[f"{CAREERS}/robots.txt"] = 400
    assert jsonld._robots(host).can_fetch(f"{CAREERS}/vacatures/intern/", source_http.ROBOTS_AGENT)
    jsonld_site.pages[f"{CAREERS}/robots.txt"] = 429
    with pytest.raises(source_http.RobotsUnavailable):
        jsonld._robots(host)
    # Discovery keeps that temporary failure when the other host has no sitemap, so the harvest tries again.
    jsonld_site.pages["https://www.werkenbij.vanderzee.nl/robots.txt"] = 404
    jsonld_site.pages["https://www.werkenbij.vanderzee.nl/sitemap.xml"] = 404
    with pytest.raises(source_http.RobotsUnavailable):
        jsonld.discover(host, site_publisher.reposts)
    # A refusal from the other host does not turn that temporary failure into a block.
    jsonld_site.pages["https://www.werkenbij.vanderzee.nl/robots.txt"] = 403
    with pytest.raises(source_http.RobotsUnavailable):
        jsonld.discover(host, site_publisher.reposts)


def test_a_sitemap_listing_more_urls_than_the_protocol_allows_is_invalid(monkeypatch):
    urls = "".join(f"<url><loc>{CAREERS}/vacatures/{n}/</loc></url>" for n in range(jsonld.MAX_SITEMAP_ENTRIES + 1))
    monkeypatch.setattr(source_http, "fetch", lambda *_args, **_kwargs: f"<urlset>{urls}</urlset>".encode())
    with pytest.raises(ValueError, match="more than 50000 URLs"):
        jsonld._sitemap(CAREERS_SITEMAP)


def test_jsonld_discovery_samples_no_page_of_a_sitemap_it_cannot_register(jsonld_site, monkeypatch):
    sampled = []
    jsonld_site.pages["https://www.werkenbij.vanderzee.nl/robots.txt"] = URLError("Name or service not known")
    monkeypatch.setattr(jsonld, "_registrable", lambda _sitemap: False)
    monkeypatch.setattr(jsonld, "read_page", lambda _source, url: sampled.append(url))
    with pytest.raises(ValueError, match="lists no JobPosting pages"):
        jsonld.discover("werkenbij.vanderzee.nl", site_publisher.reposts)
    assert sampled == []


@pytest.mark.parametrize(("failure", "raised"), [(503, HTTPError), (TimeoutError(), TimeoutError), (404, ValueError)])
def test_jsonld_validation_tries_again_when_the_job_sitemap_did_not_answer(jsonld_site, failure, raised):
    jsonld_site.pages[CAREERS_SITEMAP] = failure
    jsonld_site.pages["https://www.werkenbij.vanderzee.nl/robots.txt"] = URLError("Name or service not known")
    with pytest.raises(raised):  # The harvest retries a transient failure and rejects a missing sitemap.
        jsonld.discover("werkenbij.vanderzee.nl", site_publisher.reposts)


def test_a_corrupt_gzip_sitemap_is_an_invalid_sitemap(monkeypatch):
    monkeypatch.setattr(source_http, "fetch", lambda *_args, **_kwargs: b"\x1f\x8b\x09\x00corrupt")
    with pytest.raises(ValueError, match="Invalid gzip sitemap"):
        jsonld._sitemap(CAREERS_SITEMAP)


@pytest.mark.parametrize(("broken", "failure"), [
    (f"{CAREERS}/page-sitemap.xml", 503), (f"{CAREERS}/page-sitemap.xml", TimeoutError()), (f"{CAREERS}/", 403),
    (f"{CAREERS}/over-ons/", (302, f"{CAREERS}/")),
])
def test_jsonld_validation_keeps_a_job_sitemap_when_another_part_of_the_site_fails(jsonld_site, broken, failure):
    pages = jsonld_site.pages
    pages[broken] = failure
    found, = jsonld.discover("werkenbij.vanderzee.nl", site_publisher.reposts)
    assert found["url"] == CAREERS_SITEMAP


@pytest.mark.parametrize(("url", "code", "reply", "state"), [
    ("https://job-boards.greenhouse.io/gone/jobs/127", 404, None, "no_reader"),
    ("https://job-boards.greenhouse.io/gone/jobs/128", 500, None, "read_failed"),
    (f"https://jobs.lever.co/gone/{FORM_JOB_ID}", 410, None, "no_reader"),
    # Ashby answers a removed posting with a null jobPosting; any other shape is a failed read.
    (f"https://jobs.ashbyhq.com/gone/{FORM_JOB_ID}", None, b'{"data": {"jobPosting": null}}', "no_reader"),
    (f"https://jobs.ashbyhq.com/empty/{FORM_JOB_ID}", None, b'{"data": {}}', "read_failed"),
    (f"https://jobs.ashbyhq.com/nodata/{FORM_JOB_ID}", None, b'{"data": null}', "read_failed"),
    # Ashby's shared endpoint answering 404 says nothing about the posting.
    (f"https://jobs.ashbyhq.com/down/{FORM_JOB_ID}", 404, None, "read_failed"),
])
def test_a_posting_gone_from_its_board_is_never_read(monkeypatch, url, code, reply, state):
    from urllib.error import HTTPError

    def gone(*_args, **_kwargs):
        raise HTTPError(url, code, "gone", {}, None)

    for name in ("fetch", "fetch_json"):
        monkeypatch.setattr(application, name, gone)
    monkeypatch.setattr(application, "read_response", lambda *args, **kw: gone() if reply is None else reply)
    assert application.read_form(url).state == state


def test_public_url_preserves_identity_and_removes_tracking():
    assert public_url("https://Jobs.Example.com/role?id=42&utm_source=x#apply") == "https://jobs.example.com/role?id=42"
    assert public_url("https://example.com/job?source=team&ref=123&gh_src=board") == "https://example.com/job?source=team&ref=123"
    assert public_url("https://acme.com/jobs?id=" + "é" * 400) is None


@pytest.mark.parametrize("url", ["http://example.com/a", "https://localhost/a", "https://127.0.0.1/a", "https://192.168.1.1/a",
                                 "https://user@example.com/a", "https://example.com:443/a", "https://intranet.local/a", "https://example.invalid/a"])
def test_public_url_rejects_unsafe_or_implausible_hosts(url):
    assert public_url(url) is None


def test_closure_audit_reads_json_ld_samples_page_by_page(monkeypatch):
    from rolewatch import closure_audit
    from rolewatch.boards import jsonld

    pages = {f"{CAREERS}/vacatures/{n}/": n for n in range(60)}
    answers = {0: None, 1: OSError("down"), 2: [{"@type": "JobPosting"}] * 2}  # Gone, failed, no single posting.
    posting = {"@type": "JobPosting", "title": "Planner", "description": "Plan.", "datePosted": "2026-12-01",
               "hiringOrganization": {"name": "Van der Zee"}, "jobLocation": {"address": "Utrecht"}}

    def page_job_postings(url):
        answer = answers.get(pages[url], [posting])
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(jsonld, "page_job_postings", page_job_postings)
    monkeypatch.setattr(jsonld, "_complete", lambda _job: True)
    rows = [{"source_id": 1, "kind": "jsonld", "source_url": CAREERS_SITEMAP, "name": "Van der Zee",
             "aggregator": False, "url": url, "posting_key": url} for url in pages]
    verdicts = [row["live"] for row in closure_audit.check(rows, lambda: None)]
    # Every sampled page is read, past the crawl's 50-page budget.
    assert verdicts[:3] == [False, None, None] and verdicts[3:] == [True] * 57
