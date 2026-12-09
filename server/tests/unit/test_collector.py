from types import SimpleNamespace

import pytest

from rolewatch import boards, source_http
from rolewatch.boards import posting_location, validate_source
from rolewatch.collector import _normalize, collect, without_body


@pytest.fixture
def mock_fetch(monkeypatch):
    def install(response):
        state = SimpleNamespace(return_value=response, calls=[])

        def fetch(url):
            state.calls.append(url)
            return state.return_value

        monkeypatch.setattr(source_http, "fetch_json", fetch)
        return state

    return install


def test_source_validation_returns_canonical_exact_route():
    assert validate_source("lever", "https://api.eu.lever.co/v0/postings/acme/?foo=bar") == "https://api.eu.lever.co/v0/postings/acme"
    assert validate_source("greenhouse", "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true") == "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
    assert validate_source("ashby", "https://api.ashbyhq.com/posting-api/job-board/mistral.ai") == "https://api.ashbyhq.com/posting-api/job-board/mistral.ai"
    assert validate_source("ashby", "https://api.ashbyhq.com/posting-api/job-board/Hippocratic%20AI") == "https://api.ashbyhq.com/posting-api/job-board/Hippocratic%20AI"

@pytest.mark.parametrize(("kind", "url"), [
    ("ashby", "http://api.ashbyhq.com/posting-api/job-board/acme"),
    ("ashby", "https://user@api.ashbyhq.com/posting-api/job-board/acme"),
    ("ashby", "https://api.ashbyhq.com:443/posting-api/job-board/acme"),
    ("ashby", "https://api.ashbyhq.com/posting-api/job-board/a%2Facme"),
    ("ashby", "https://api.ashbyhq.com/posting-api/job-board/../x"),
    ("lever", "https://api.lever.co/v1/postings/acme"),
    ("greenhouse", "https://evil.example/v1/boards/acme/jobs"),
    ("codelitt", "https://hirelitt.codelitt.dev/other"),
    ("recruitee", "https://acme.recruitee.com.evil.example/api/offers"),
    ("personio", "https://acme.jobs.personio.net/xml"),
    ("pinpoint", "https://acme.pinpointhq.com/postings"),
    ("bamboohr", "https://acme.bamboohr.com/careers/1"),
    ("rippling", "https://ats.rippling.com/acme/jobs"),
    ("rippling", "https://api.rippling.com/platform/api/ats/v1/board/../jobs"),
])
def test_source_validation_rejects_unsafe_or_invalid_routes(kind, url):
    with pytest.raises(ValueError):
        validate_source(kind, url)


def test_normalized_keys_are_namespaced_and_url_fallback_is_stable():
    raw = {"id": "same", "title": "AI Engineer", "jobUrl": "https://jobs.lever.co/acme/1", "descriptionPlain": "Build agents"}
    a = _normalize({"kind": "lever", "url": "https://api.lever.co/v0/postings/acme", "name": "Acme"}, raw)
    b = _normalize({"kind": "lever", "url": "https://api.lever.co/v0/postings/other", "name": "Other"}, raw)
    assert a["key"] != b["key"]
    assert a["key"].startswith("lever:api.lever.co:acme:")
    del raw["id"]
    c = _normalize({"kind": "lever", "url": "https://api.lever.co/v0/postings/acme", "name": "Acme"}, raw)
    assert c["key"].endswith(c["url"])


@pytest.mark.parametrize("value", ("http://jobs.example/a", "https://u:p@jobs.example/a", "https://jobs.example:443/a", "relative"))
def test_normalization_rejects_unsafe_posting_urls(value):
    raw = {"title": "AI Engineer", "jobUrl": value}
    with pytest.raises(ValueError):
        _normalize({"kind": "lever", "url": "https://api.lever.co/v0/postings/acme", "name": "Acme"}, raw)


def test_collect_fetches_only_the_validated_board_and_rejects_a_malformed_response(mock_fetch):
    lever = {"id": "x", "name": "Acme", "kind": "lever", "url": "https://api.lever.co/v0/postings/acme?junk=1"}
    fetch = mock_fetch([])
    assert collect(lever) == []
    assert fetch.calls == ["https://api.lever.co/v0/postings/acme?mode=json"]
    with pytest.raises(ValueError):
        collect({**lever, "url": "https://evil.example/v0/postings/acme"})
    assert len(fetch.calls) == 1
    fetch.return_value = {"jobs": []}
    with pytest.raises(ValueError, match="Invalid ATS response"):
        collect(lever)


def test_each_provider_response_shape_is_read_and_unlisted_ashby_postings_are_skipped(mock_fetch):
    ashby = {"id": "x", "name": "Acme", "kind": "ashby", "url": "https://api.ashbyhq.com/posting-api/job-board/acme"}
    job = {"id": "1", "title": "Engineer", "jobUrl": "https://jobs.ashbyhq.com/acme/1"}
    fetch = mock_fetch({"jobs": [job, {**job, "id": "2", "isListed": False}]})
    assert [posting["title"] for posting in collect(ashby)] == ["Engineer"]
    assert fetch.calls == [ashby["url"] + "?includeCompensation=true"]
    greenhouse = {"id": "x", "name": "Acme", "kind": "greenhouse", "url": "https://boards-api.greenhouse.io/v1/boards/acme/jobs"}
    listing = {"id": 7, "title": "Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/7",
               "content": "&lt;p&gt;Build agent systems.&lt;/p&gt;"}
    fetch = mock_fetch({"jobs": [listing]})
    posting, = collect(greenhouse)
    assert posting["key"].endswith(":acme:7")
    # The description owns the body text, so the saved raw payload keeps only the fields read from it later.
    assert posting["description"] == "Build agent systems." and posting["raw"]["id"] == 7 and "content" not in posting["raw"]
    assert without_body({"jobPostingInfo": {"jobReqId": "JR1", "jobDescription": "Build."}}) == {"jobPostingInfo": {"jobReqId": "JR1"}}
    assert fetch.calls == [greenhouse["url"] + "?content=true"]


def test_html_is_visible_plain_text_and_duplicate_format_variants_are_removed():
    description = boards.ADAPTERS["ashby"].description({"descriptionHtml": "<h2>Responsibilities</h2><p>Build <b>agent systems</b>.</p><script>bad()</script>", "descriptionPlain": "Responsibilities\nBuild agent systems."})
    assert "Responsibilities" in description
    assert "Build agent systems." in description
    assert "bad()" not in description
    assert description.count("Build agent systems.") == 1
    lever = boards.ADAPTERS["lever"].description({"descriptionPlain": "Core duties", "opening": "Core duties", "lists": [{"text": "Requirements", "content": "Must build systems"}], "additional": "Unique additional note"})
    assert lever.count("Core duties") == 1
    assert "Requirements" in lever
    assert "Unique additional note" in lever


def test_explicit_work_mode_and_alternate_locations_are_kept():
    labels, workplace, evidence = posting_location("ashby", {
        "location": "New York", "workplaceType": "Remote",
        "screening_locations": ["Canada", "Brazil"],
    })
    assert (labels, workplace, evidence) == (["New York"], "remote", "Canada | Brazil")


def test_board_mix_does_not_determine_employer_origin(mock_fetch):
    source = {"id": "x", "name": "Acme", "kind": "greenhouse", "url": "https://boards-api.greenhouse.io/v1/boards/acme/jobs"}
    job = lambda number, place: {"id": number, "title": "Engineer", "location": {"name": place},
                                 "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{number}"}
    local = [job(number, "Campinas, São Paulo, Brazil") for number in range(5)]
    mock_fetch({"jobs": [*local, job(9, "Worldwide Remote")]})
    postings = collect(source)
    assert [posting["location"] for posting in postings] == ["Campinas, São Paulo, Brazil"] * 5 + ["Worldwide Remote"]


def test_workable_board_is_read_and_keyed_by_shortcode(mock_fetch):
    source = {"id": "x", "name": "Acme", "kind": "workable", "url": "https://apply.workable.com/api/v1/widget/accounts/acme"}
    job = {"title": "Engineer", "shortcode": "81B46579FE", "url": "https://apply.workable.com/j/81B46579FE",
           "application_url": "https://apply.workable.com/j/81B46579FE/apply", "telecommuting": True,
           "locations": [{"country": "Brazil"}], "description": "<p>Build agents.</p>"}
    fetch = mock_fetch({"name": "Acme", "jobs": [job]})
    posting, = collect(source)
    assert fetch.calls == [source["url"] + "?details=true"]
    assert posting["key"] == "workable:apply.workable.com:acme:81b46579fe"
    assert (posting["location"], posting["description"]) == ("Brazil", "Build agents.")


def test_workable_city_rows_preserve_all_locations_in_one_posting(mock_fetch):
    source = {"name": "Acme", "kind": "workable", "url": "https://apply.workable.com/api/v1/widget/accounts/acme"}
    job = {"title": "Engineer", "shortcode": "BABB424268", "url": "https://apply.workable.com/j/BABB424268",
           "telecommuting": True, "description": "Build agents."}
    rows = [{**job, "locations": [{"country": country}]} for country in ("Brazil", "Chile", "Brazil")]
    for order in (rows, rows[::-1], rows[1:]):
        alternated = [{**row, "shortcode": row["shortcode"].lower()} if index == 1 else row
                      for index, row in enumerate(order)]
        mock_fetch({"jobs": alternated})
        posting, = collect(source)
        assert posting["location"] == "Brazil | Chile"
        assert posting["location_evidence"] == "Brazil | Chile"
        assert posting["workplace"] == "remote"
        assert posting["workplace"] == "remote"


def test_nested_greenhouse_markup_is_decoded_without_splashing_text_into_location():
    from html import escape

    duty = "Ship production AI agents."
    content = escape(escape(f'<div><p>{duty}</p><ul><li data-font="Symbol">Work from anywhere.</li></ul></div>'))
    posting = _normalize({"kind": "greenhouse", "url": "https://boards-api.greenhouse.io/v1/boards/fixture/jobs", "name": "Fixture"},
                         {"id": 1, "title": "FDE", "absolute_url": "https://job-boards.greenhouse.io/fixture/jobs/1",
                          "location": {"name": "Latin America - Remote"}, "content": content})
    assert posting["location"] == "Latin America - Remote"
    assert posting["description"] == duty + "\nWork from anywhere."
    assert posting["location_evidence"] == "Latin America - Remote"


def test_structured_pay_retains_currency_and_annualizes_applicable_amounts():
    ashby_salary = boards.ADAPTERS["ashby"].salary
    part = lambda **fields: {"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD", "minValue": 150000, "maxValue": 190000, **fields}
    ashby = lambda *tiers: {"compensation": {"compensationTierSummary": "$150K – $190K", "compensationTiers": list(tiers)}}
    assert ashby_salary(ashby({"title": None, "components": [part()]})) == ("$150K – $190K", ("USD", 190000))
    assert ashby_salary(ashby({"components": [part(currencyCode="EUR")]}))[1] == ("EUR", 190000)
    assert ashby_salary(ashby({"components": [part(interval="1 HOUR")]}))[1] is None
    assert ashby_salary(ashby({"components": [part(compensationType="Commission")]}))[1] is None
    regional = [{"title": "US", "components": [part(maxValue=225000)]}, {"title": "LATAM", "components": [part(maxValue=146250)]}]
    assert ashby_salary(ashby(*regional))[1] is None
    assert ashby_salary(ashby(regional[0], {"title": "CAN", "components": [part()]}))[1] is None
    assert ashby_salary(ashby({"title": "United States", "components": [part(maxValue=90000)]}))[1] is None
    for title in ("LATAM excluding Brazil", "LATAM exceto Brasil"):
        assert ashby_salary(ashby({"title": title, "components": [part()]}))[1] is None
    lever_salary = boards.ADAPTERS["lever"].salary
    lever = lambda **pay: {"salaryRange": pay, "salaryDescriptionPlain": "About us. " * 60}
    assert lever_salary(lever(min=150000, max=190000, currency="USD", interval="per-year-salary")) == ("USD 150,000 – 190,000 per year", ("USD", 190000))
    assert lever_salary(lever(min=3000, max=4000, currency="USD", interval="per-month-salary")) == ("USD 3,000 – 4,000 per month", ("USD", 48000))
    # Placeholder ranges and company boilerplate in the pay field are not pay.
    assert lever_salary(lever(min=1, max=1, currency="USD", interval="per-month-salary")) == ("Not disclosed", None)
    assert boards.ADAPTERS["greenhouse"].salary({}) == ("Not disclosed", None)


def test_ashby_tiers_are_given_to_model_without_automatically_selecting_a_market():
    from rolewatch.collector import _normalize

    raw = {"id": "123", "title": "Engineer", "jobUrl": "https://jobs.ashbyhq.com/test/123",
           "descriptionPlain": "Build systems.", "compensation": {"compensationTiers": [
               {"title": "LATAM", "components": [{"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD", "minValue": 80000, "maxValue": 95000}]},
               {"title": "Brazil - Remote", "components": [{"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD", "minValue": 130000, "maxValue": 160000}]},
           ]}}
    posting = _normalize({"kind": "ashby", "url": "https://api.ashbyhq.com/posting-api/job-board/test", "name": "Test"}, raw)
    assert posting["salary_cap"] is None
    assert "LATAM: USD 80000 - 95000 per year" in posting["description"]
    assert "Brazil - Remote: USD 130000 - 160000 per year" in posting["description"]

    raw["compensation"]["compensationTiers"][1]["components"][0].pop("minValue")
    posting = _normalize({"kind": "ashby", "url": "https://api.ashbyhq.com/posting-api/job-board/test", "name": "Test"}, raw)
    assert "Brazil - Remote: up to USD 160000 per year" in posting["description"]


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "169.254.169.254", "10.0.0.1", "[::1]", "[::ffff:127.0.0.1]"])
def test_board_requests_stay_on_public_hosts(host):
    from rolewatch.source_http import OPENER, _NoRedirect, fetch

    handler = next(item for item in OPENER.handlers if isinstance(item, _NoRedirect))
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/") is None
    with pytest.raises(OSError, match="non-public"):
        fetch(f"https://{host}/", "text/html", timeout=3)


def test_structured_facts_preserve_lever_and_ashby_location_scope():
    lever = {"id": "1", "title": "Engineer", "hostedUrl": "https://jobs.lever.co/acme/1",
             "country": "AR", "categories": {"location": "Buenos Aires"}, "workplaceType": "hybrid"}
    normalized = _normalize({"kind": "lever", "url": "https://api.lever.co/v0/postings/acme", "name": "Acme"}, lever)
    assert {"value": {"label": "Buenos Aires", "country": "AR"}, "source": "categories.location, country"} in normalized["source_facts"]["worksites"]
    assert normalized["workplace"] == "hybrid"
    ashby = {"id": "2", "title": "Engineer", "jobUrl": "https://jobs.ashbyhq.com/acme/2",
             "location": "Remote", "address": {"postalAddress": {"addressCountry": "US"}},
             "secondaryLocations": [{"location": "São Paulo", "address": {"addressCountry": "BR"}}]}
    normalized = _normalize({"kind": "ashby", "url": "https://api.ashbyhq.com/posting-api/job-board/acme", "name": "Acme"}, ashby)
    assert "São Paulo, BR" in normalized["location"]
    assert {"value": {"label": "São Paulo", "country": "BR"}, "source": "secondaryLocations[0].address"} in normalized["source_facts"]["worksites"]
    assert "applicant_locations" not in normalized["source_facts"]


def test_structured_careers_fields_keep_remote_eligibility_separate_from_office():
    raw = {"id": "1", "title": "Engineer", "url": "https://www.onstrider.com/jobs/engineer-12345678",
           "jobPosting": {"jobLocationType": "TELECOMMUTE", "jobLocation": {
               "address": {"addressLocality": "New York", "addressCountry": "US"}},
               "applicantLocationRequirements": [{"name": "Brazil"}],
               "baseSalary": {"currency": "USD", "value": {"minValue": 100000, "unitText": "YEAR"}}}}
    source = {"kind": "strider", "url": "https://www.onstrider.com/jobs", "name": "Strider"}
    facts = _normalize(source, raw)["source_facts"]
    assert facts["worksites"][0]["value"] == {"city": "New York", "country": "US"}
    assert facts["applicant_locations"][0]["value"] == {"label": "Brazil"}
    assert facts["workplace"][0]["value"] == "remote"
    assert facts["pay"][0]["value"]["currency"] == "USD"


@pytest.fixture
def host_waits(monkeypatch):
    """Make index_crawl's host slots advance a fake clock instead of waiting, and record each wait."""
    from rolewatch import index_crawl

    clock, waits = [0.0], []

    class Clock:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def wait(self, seconds):
            waits.append(seconds)
            clock[0] += seconds

        def notify_all(self):
            pass

    monkeypatch.setattr(index_crawl, "monotonic", lambda: clock[0])
    monkeypatch.setattr(index_crawl, "Condition", Clock)
    return waits


def test_index_crawl_backs_off_and_narrows_a_host_that_rate_limits_it(host_waits):
    from urllib.error import HTTPError

    from rolewatch import index_crawl

    url = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
    host_slot = index_crawl.HostSlots({"boards-api.greenhouse.io": 8})
    with pytest.raises(HTTPError), host_slot(url):
        raise HTTPError(url, 429, "Too many requests", {"Retry-After": "90"}, None)
    # Another board on the same host waits out the backoff, and the host now takes half as many requests at once.
    with host_slot("https://boards-api.greenhouse.io/v1/boards/globex/jobs"):
        assert host_waits == [90] and host_slot._hosts["boards-api.greenhouse.io"]["limit"] == 4
    for _ in range(7):
        with host_slot(url):
            pass
    assert host_slot._hosts["boards-api.greenhouse.io"]["limit"] == 5  # Eight successes widen it by one.
    # A long Retry-After is capped, and a later shorter one does not shorten the backoff.
    with pytest.raises(HTTPError), host_slot(url):
        raise HTTPError(url, 503, "Unavailable", {"Retry-After": "86400"}, None)
    with pytest.raises(HTTPError), host_slot(url):
        raise HTTPError(url, 429, "Too many requests", {"Retry-After": "0"}, None)
    assert host_waits == [90, index_crawl.CRAWL_HOST_BACKOFF_MAX_SECONDS]


def test_a_throttled_crawl_request_is_sent_again_after_its_hosts_backoff(host_waits, monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError

    from rolewatch import index_crawl

    url = "https://apply.workable.com/api/v1/widget/accounts/acme"
    answers = [HTTPError(url, 429, "Too many requests", {"Retry-After": "30"}, None), BytesIO(b"{}")]

    def answer(*_args, **_kwargs):
        if isinstance(answers[0], Exception):
            raise answers.pop(0)
        return answers.pop(0)

    monkeypatch.setattr(source_http, "opener", lambda _url: SimpleNamespace(open=answer))
    slots = source_http.request_slot.set(index_crawl.HostSlots())
    try:
        assert source_http.fetch_json(url) == {} and host_waits == [index_crawl.CRAWL_HOST_BACKOFF_SECONDS]
    finally:
        source_http.request_slot.reset(slots)


def test_harvest_finds_boards_of_a_new_adapter_with_no_edit_to_the_harvester(monkeypatch):
    import re

    from rolewatch import index_harvest
    from rolewatch.boards.common import Adapter

    adapter = Adapter((re.compile(r"([a-z0-9-]+)\.acmeats\.example"), re.compile(r"/(jobs)/?"), ""),
                      opening=(r"/jobs/(?P<req>\d+)", "https://{host}/jobs", None),
                      search_domains=("acmeats.example",))
    monkeypatch.setitem(boards.ADAPTERS, "acmeats", adapter)
    assert "acmeats.example" in index_harvest.harvest_domains()
    assert index_harvest.candidate_board("https://globex.acmeats.example/jobs/42") == {
        "kind": "acmeats", "url": "https://globex.acmeats.example/jobs", "name": "globex"}
    # Board index pages resolve too.
    assert index_harvest.candidate_board("https://jobs.lever.co/acme")["url"] == "https://api.lever.co/v0/postings/acme"



def test_harvest_reads_only_index_blocks_that_can_hold_a_harvested_domain(monkeypatch):
    import gzip
    from io import BytesIO

    from rolewatch import index_harvest

    def capture(surt, url):
        return f'{surt} 20261110000000 {{"url": "{url}", "status": "200"}}'

    blocks = [[capture("co,lever,api)/v0", "https://api.lever.co/v0")],
              [capture("co,lever,dash)/", "https://dash.lever.co/")],
              [capture("co,lever,jobs)/acme", "https://jobs.lever.co/acme"),
               capture("co,lever,jobsearch)/x", "https://jobsearch.lever.co/x")],
              [capture("co,lever,jobs)/globex/1a2b", "http://jobs.lever.co/globex/1a2b"),
               capture("com,example)/", "https://example.com/")],
              [capture("com,zeta)/", "https://zeta.com/")]]
    files, cluster, offset = b"", [], 0
    for number, lines in enumerate(blocks):
        body = gzip.compress("\n".join(lines).encode())
        cluster.append(f"{lines[0].split(' ')[0]} 20261110000000\tcdx-00000.gz\t{offset}\t{len(body)}\t{number}\n")
        files, offset = files + body, offset + len(body)
    reads = []

    def read(url, parse, *, headers=(), stream=False):
        if url.endswith("cluster.idx"):
            return parse(BytesIO("".join(cluster).encode()))
        start, end = map(int, dict(headers)["Range"].removeprefix("bytes=").split("-"))
        reads.append(start)
        return parse(files[start:end + 1])

    monkeypatch.setattr(index_harvest, "_read", read)
    assert list(index_harvest.captured_urls("CC-MAIN-2026-47", ["jobs.lever.co"])) == [
        "https://jobs.lever.co/acme", "https://jobs.lever.co/globex/1a2b"]
    # The first block ends before the domain could start, and the last starts after it.
    assert len(reads) == 3


def test_harvest_reads_an_index_block_again_when_the_reply_is_cut_short(monkeypatch):
    import gzip

    from rolewatch import index_harvest

    body = gzip.compress(b"block")
    replies = iter([body[:-5], body])
    monkeypatch.setattr(source_http, "read_response", lambda *_: next(replies))
    monkeypatch.setattr(index_harvest, "sleep", lambda _: None)
    assert index_harvest._read("https://data.commoncrawl.org/block", gzip.decompress) == b"block"


def test_harvest_reads_an_index_file_again_when_its_stream_ends_early(monkeypatch):
    from io import BytesIO

    from rolewatch import index_harvest

    class Stream(BytesIO):
        def __init__(self, body, missing):
            super().__init__(body)
            self.length = missing

    streams = iter([Stream(b"a\n", 40), Stream(b"a\nb\n", 0)])
    monkeypatch.setattr(source_http.OPENER, "open", lambda *_, **__: next(streams))
    monkeypatch.setattr(index_harvest, "sleep", lambda _: None)
    assert index_harvest._read("https://data.commoncrawl.org/cluster.idx", list, stream=True) == [b"a\n", b"b\n"]


def test_harvest_takes_the_newest_wdc_release_and_skips_years_not_yet_published(monkeypatch):
    from datetime import datetime
    from urllib.error import HTTPError

    from rolewatch import index_harvest

    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 8, tzinfo=tz)

    def read(url, parse, **_options):
        if "/2024-12/" not in url:
            raise HTTPError(url, 403, "Forbidden", {}, None)  # The server's answer for an unpublished release.
        return parse(b"p")

    monkeypatch.setattr(index_harvest, "datetime", Now)
    monkeypatch.setattr(index_harvest, "_read", read)
    assert index_harvest.newest_wdc_release() == "WDC-2024-12"


def test_a_slow_board_holds_only_its_own_slot():
    from threading import Event

    from rolewatch import collector

    third_started = Event()

    def read(source):
        if source["name"] == "slow":
            assert third_started.wait(5), "the third board waited for the slow one"
        if source["name"] == "third":
            third_started.set()
        return []

    checks = [({"name": name, "kind": "greenhouse"}, {}) for name in ("slow", "quick", "third")]
    results = list(collector.collect_boards(checks, read, concurrency=2))
    assert sorted((source["name"], failure) for source, _, _, failure in results) == [
        ("quick", None), ("slow", None), ("third", None)]
