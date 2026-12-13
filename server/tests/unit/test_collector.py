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
    assert without_body({"requisition": {"Id": "1", "ExternalDescriptionStr": "Build.",
                                         "InternalQualificationsStr": "Ship."}}) == {"requisition": {"Id": "1"}}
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


def test_nested_greenhouse_markup_is_decoded_without_splashing_text_into_location():
    from html import escape

    duty = "Ship production AI agents."
    content = escape(escape(f'<div><p>{duty}</p><ul><li data-font="Symbol">Work from anywhere.</li></ul></div>'))
    posting = _normalize({"kind": "greenhouse", "url": "https://boards-api.greenhouse.io/v1/boards/fixture/jobs", "name": "Fixture"},
                         # A site that puts the ad's body in the title gets one line, cut short.
                         {"id": 1, "title": "Remote\nFDE " + "Number of openings: 5. " * 200,
                          "absolute_url": "https://job-boards.greenhouse.io/fixture/jobs/1",
                          "location": {"name": "Latin America - Remote"}, "content": content})
    assert posting["title"].startswith("Remote FDE Number of openings") and len(posting["title"]) == 300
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


def test_lever_and_ashby_postings_keep_their_workplace_and_secondary_locations():
    lever = {"id": "1", "title": "Engineer", "hostedUrl": "https://jobs.lever.co/acme/1",
             "country": "AR", "categories": {"location": "Buenos Aires"}, "workplaceType": "hybrid"}
    normalized = _normalize({"kind": "lever", "url": "https://api.lever.co/v0/postings/acme", "name": "Acme"}, lever)
    assert normalized["workplace"] == "hybrid"
    ashby = {"id": "2", "title": "Engineer", "jobUrl": "https://jobs.ashbyhq.com/acme/2",
             "location": "Remote", "address": {"postalAddress": {"addressCountry": "US"}},
             "secondaryLocations": [{"location": "São Paulo", "address": {"addressCountry": "BR"}}]}
    normalized = _normalize({"kind": "ashby", "url": "https://api.ashbyhq.com/posting-api/job-board/acme", "name": "Acme"}, ashby)
    assert "São Paulo, BR" in normalized["location"]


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
    results = list(collector.collect_boards(checks, read, check_cancelled=lambda: None, concurrency=2))
    assert sorted((source["name"], failure) for source, _, _, failure in results) == [
        ("quick", None), ("slow", None), ("third", None)]
