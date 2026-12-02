import unittest
from unittest.mock import patch

from rolewatch.collector import _description, _normalize, posting_location, _salary, collect, validate_source


class CollectorTests(unittest.TestCase):
    def test_source_validation_returns_canonical_exact_route(self):
        self.assertEqual(validate_source("lever", "https://api.eu.lever.co/v0/postings/acme/?foo=bar"),
                         "https://api.eu.lever.co/v0/postings/acme")
        self.assertEqual(validate_source("greenhouse", "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"),
                         "https://boards-api.greenhouse.io/v1/boards/acme/jobs")
        for kind, url in [
            ("ashby", "http://api.ashbyhq.com/posting-api/job-board/acme"),
            ("ashby", "https://user@api.ashbyhq.com/posting-api/job-board/acme"),
            ("ashby", "https://api.ashbyhq.com:443/posting-api/job-board/acme"),
            ("ashby", "https://api.ashbyhq.com/posting-api/job-board/a%2Facme"),
            ("ashby", "https://api.ashbyhq.com/posting-api/job-board/../x"),
            ("lever", "https://api.lever.co/v1/postings/acme"),
            ("greenhouse", "https://evil.example/v1/boards/acme/jobs"),
        ]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_source(kind, url)
        self.assertEqual(validate_source("ashby", "https://api.ashbyhq.com/posting-api/job-board/mistral.ai"),
                         "https://api.ashbyhq.com/posting-api/job-board/mistral.ai")
        self.assertEqual(validate_source("ashby", "https://api.ashbyhq.com/posting-api/job-board/Hippocratic%20AI"),
                         "https://api.ashbyhq.com/posting-api/job-board/Hippocratic%20AI")

    def test_normalized_keys_are_namespaced_and_url_fallback_is_stable(self):
        raw = {"id": "same", "title": "AI Engineer", "jobUrl": "https://jobs.lever.co/acme/1", "descriptionPlain": "Build agents"}
        a = _normalize({"kind": "lever", "url": "https://api.lever.co/v0/postings/acme", "name": "Acme"}, raw)
        b = _normalize({"kind": "lever", "url": "https://api.lever.co/v0/postings/other", "name": "Other"}, raw)
        self.assertNotEqual(a["key"], b["key"])
        self.assertTrue(a["key"].startswith("lever:api.lever.co:acme:"))
        del raw["id"]
        c = _normalize({"kind": "lever", "url": "https://api.lever.co/v0/postings/acme", "name": "Acme"}, raw)
        self.assertTrue(c["key"].endswith(c["url"]))
        for value in ("http://jobs.example/a", "https://u:p@jobs.example/a", "https://jobs.example:443/a", "relative"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _normalize({"kind": "lever", "url": "https://api.lever.co/v0/postings/acme", "name": "Acme"}, {**raw, "jobUrl": value})

    def test_collect_fetches_only_the_validated_board_and_rejects_a_malformed_response(self):
        lever = {"id": "x", "name": "Acme", "kind": "lever", "url": "https://api.lever.co/v0/postings/acme?junk=1"}
        with patch("rolewatch.collector._fetch_json", return_value=[]) as fetch:
            self.assertEqual(collect(lever), [])
            fetch.assert_called_once_with("https://api.lever.co/v0/postings/acme?mode=json")
            with self.assertRaises(ValueError):
                collect({**lever, "url": "https://evil.example/v0/postings/acme"})
            self.assertEqual(fetch.call_count, 1)
            fetch.return_value = {"jobs": []}
            with self.assertRaisesRegex(ValueError, "Invalid ATS response"):
                collect(lever)

    def test_each_provider_response_shape_is_read_and_unlisted_ashby_postings_are_skipped(self):
        ashby = {"id": "x", "name": "Acme", "kind": "ashby", "url": "https://api.ashbyhq.com/posting-api/job-board/acme"}
        job = {"id": "1", "title": "Engineer", "jobUrl": "https://jobs.ashbyhq.com/acme/1"}
        with patch("rolewatch.collector._fetch_json", return_value={"jobs": [job, {**job, "id": "2", "isListed": False}]}) as fetch:
            self.assertEqual([posting["title"] for posting in collect(ashby)], ["Engineer"])
            fetch.assert_called_once_with(ashby["url"] + "?includeCompensation=true")
        greenhouse = {"id": "x", "name": "Acme", "kind": "greenhouse", "url": "https://boards-api.greenhouse.io/v1/boards/acme/jobs"}
        listing = {"id": 7, "title": "Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/7"}
        with patch("rolewatch.collector._fetch_json", return_value={"jobs": [listing]}) as fetch:
            self.assertTrue(collect(greenhouse)[0]["key"].endswith(":acme:7"))
            fetch.assert_called_once_with(greenhouse["url"] + "?content=true")

    def test_html_is_visible_plain_text_and_duplicate_format_variants_are_removed(self):
        description = _description("ashby", {"descriptionHtml": "<h2>Responsibilities</h2><p>Build <b>agent systems</b>.</p><script>bad()</script>", "descriptionPlain": "Responsibilities\nBuild agent systems."})
        self.assertIn("Responsibilities", description)
        self.assertIn("Build agent systems.", description)
        self.assertNotIn("bad()", description)
        self.assertEqual(description.count("Build agent systems."), 1)
        lever = _description("lever", {"descriptionPlain": "Core duties", "opening": "Core duties", "lists": [{"text": "Requirements", "content": "Must build systems"}], "additional": "Unique additional note"})
        self.assertEqual(lever.count("Core duties"), 1)
        self.assertIn("Requirements", lever)
        self.assertIn("Unique additional note", lever)

    def test_explicit_work_mode_and_alternate_locations_are_kept(self):
        labels, workplace, evidence = posting_location("ashby", {
            "location": "New York", "workplaceType": "Remote",
            "screening_locations": ["Canada", "Brazil"],
        })
        self.assertEqual((labels, workplace, evidence), (["New York"], "remote", "Canada | Brazil"))

    def test_board_mix_does_not_determine_employer_origin(self):
        source = {"id": "x", "name": "Acme", "kind": "greenhouse", "url": "https://boards-api.greenhouse.io/v1/boards/acme/jobs"}
        job = lambda number, place: {"id": number, "title": "Engineer", "location": {"name": place},
                                     "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{number}"}
        local = [job(number, "Campinas, São Paulo, Brazil") for number in range(5)]
        with patch("rolewatch.collector._fetch_json", return_value={"jobs": [*local, job(9, "Worldwide Remote")]}):
            postings = collect(source)
        self.assertEqual([posting["location"] for posting in postings], ["Campinas, São Paulo, Brazil"] * 5 + ["Worldwide Remote"])

    def test_workable_board_is_read_and_keyed_by_shortcode(self):
        source = {"id": "x", "name": "Acme", "kind": "workable", "url": "https://apply.workable.com/api/v1/widget/accounts/acme"}
        job = {"title": "Engineer", "shortcode": "81B46579FE", "url": "https://apply.workable.com/j/81B46579FE",
               "application_url": "https://apply.workable.com/j/81B46579FE/apply", "telecommuting": True,
               "locations": [{"country": "Brazil"}], "description": "<p>Build agents.</p>"}
        with patch("rolewatch.collector._fetch_json", return_value={"name": "Acme", "jobs": [job]}) as fetch:
            posting, = collect(source)
            fetch.assert_called_once_with(source["url"] + "?details=true")
        self.assertEqual(posting["key"], "workable:apply.workable.com:acme:81b46579fe")
        self.assertEqual((posting["location"], posting["description"]), ("Brazil", "Build agents."))

    def test_workable_city_rows_preserve_all_locations_in_one_posting(self):
        source = {"name": "Acme", "kind": "workable", "url": "https://apply.workable.com/api/v1/widget/accounts/acme"}
        job = {"title": "Engineer", "shortcode": "BABB424268", "url": "https://apply.workable.com/j/BABB424268",
               "telecommuting": True, "description": "Build agents."}
        rows = [{**job, "locations": [{"country": country}]} for country in ("Brazil", "Chile", "Brazil")]
        for order in (rows, rows[::-1], rows[1:]):
            alternated = [{**row, "shortcode": row["shortcode"].lower()} if index == 1 else row
                          for index, row in enumerate(order)]
            with patch("rolewatch.collector._fetch_json", return_value={"jobs": alternated}):
                posting, = collect(source)
            self.assertEqual(posting["location"], "Brazil | Chile")
            self.assertEqual(posting["location_evidence"], "Brazil | Chile")
            self.assertEqual(posting["workplace"], "remote")
            self.assertEqual(posting["workplace"], "remote")

    def test_nested_greenhouse_markup_is_decoded_without_splashing_text_into_location(self):
        from html import escape

        duty = "Ship production AI agents."
        content = escape(escape(f'<div><p>{duty}</p><ul><li data-font="Symbol">Work from anywhere.</li></ul></div>'))
        posting = _normalize({"kind": "greenhouse", "url": "https://boards-api.greenhouse.io/v1/boards/fixture/jobs", "name": "Fixture"},
                             {"id": 1, "title": "FDE", "absolute_url": "https://job-boards.greenhouse.io/fixture/jobs/1",
                              "location": {"name": "Latin America - Remote"}, "content": content})
        self.assertEqual(posting["location"], "Latin America - Remote")
        self.assertEqual(posting["description"], duty + "\nWork from anywhere.")
        self.assertEqual(posting["location_evidence"], "Latin America - Remote")

    def test_salary_is_comparable_only_as_structured_annual_usd_that_applies_to_the_role(self):
        part = lambda **fields: {"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD", "minValue": 150000, "maxValue": 190000, **fields}
        ashby = lambda *tiers: {"compensation": {"compensationTierSummary": "$150K – $190K", "compensationTiers": list(tiers)}}
        self.assertEqual(_salary("ashby", ashby({"title": None, "components": [part()]})), ("$150K – $190K", 190000))
        self.assertIsNone(_salary("ashby", ashby({"components": [part(currencyCode="EUR")]}))[1])
        self.assertIsNone(_salary("ashby", ashby({"components": [part(interval="1 HOUR")]}))[1])
        self.assertIsNone(_salary("ashby", ashby({"components": [part(compensationType="Commission")]}))[1])
        regional = [{"title": "US", "components": [part(maxValue=225000)]}, {"title": "LATAM", "components": [part(maxValue=146250)]}]
        self.assertIsNone(_salary("ashby", ashby(*regional))[1])
        self.assertIsNone(_salary("ashby", ashby(regional[0], {"title": "CAN", "components": [part()]}))[1])
        self.assertIsNone(_salary("ashby", ashby({"title": "United States", "components": [part(maxValue=90000)]}))[1])
        for title in ("LATAM excluding Brazil", "LATAM exceto Brasil"):
            self.assertIsNone(_salary("ashby", ashby({"title": title, "components": [part()]}))[1])
        lever = lambda **pay: {"salaryRange": pay, "salaryDescriptionPlain": "About us. " * 60}
        self.assertEqual(_salary("lever", lever(min=150000, max=190000, currency="USD", interval="per-year-salary")),
                         ("USD 150,000 – 190,000 per year", 190000))
        self.assertEqual(_salary("lever", lever(min=3000, max=4000, currency="USD", interval="per-month-salary")),
                         ("USD 3,000 – 4,000 per month", None))
        # Placeholder ranges and company boilerplate in the pay field are not pay.
        self.assertEqual(_salary("lever", lever(min=1, max=1, currency="USD", interval="per-month-salary")), ("Not disclosed", None))
        self.assertEqual(_salary("greenhouse", {}), ("Not disclosed", None))

    def test_ashby_tiers_are_given_to_model_without_automatically_selecting_a_market(self):
        from rolewatch.collector import _normalize

        raw = {"id": "123", "title": "Engineer", "jobUrl": "https://jobs.ashbyhq.com/test/123",
               "descriptionPlain": "Build systems.", "compensation": {"compensationTiers": [
                   {"title": "LATAM", "components": [{"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD", "minValue": 80000, "maxValue": 95000}]},
                   {"title": "Brazil - Remote", "components": [{"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD", "minValue": 130000, "maxValue": 160000}]},
               ]}}
        posting = _normalize({"kind": "ashby", "url": "https://api.ashbyhq.com/posting-api/job-board/test", "name": "Test"}, raw)
        self.assertIsNone(posting["salary_usd_max"])
        self.assertIn("LATAM: USD 80000 - 95000 per year", posting["description"])
        self.assertIn("Brazil - Remote: USD 130000 - 160000 per year", posting["description"])

        raw["compensation"]["compensationTiers"][1]["components"][0].pop("minValue")
        posting = _normalize({"kind": "ashby", "url": "https://api.ashbyhq.com/posting-api/job-board/test", "name": "Test"}, raw)
        self.assertIn("Brazil - Remote: up to USD 160000 per year", posting["description"])

    def test_board_requests_are_never_redirected_off_the_allowlisted_host(self):
        from rolewatch.collector import OPENER, _NoRedirect

        handler = next(item for item in OPENER.handlers if isinstance(item, _NoRedirect))
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/"))
