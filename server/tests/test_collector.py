import unittest
from unittest.mock import patch

from rolewatch.collector import _description, _languages, _location_proof, _normalize, _salary, collect, validate_source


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

    def test_location_proof_does_not_treat_foreign_city_or_employer_address_as_exclusion(self):
        self.assertEqual(_location_proof({"location": "Remote", "address": {"addressCountry": "US"}}, "Remote"), ([], "unknown"))
        self.assertEqual(_location_proof({"location": "Seattle, Washington"}, "Remote"), ([], "unknown"))
        countries, scope = _location_proof({"location": {"name": "Remote", "address": {"addressCountry": "Brasil"}}}, "")
        self.assertEqual(scope, "brazil")
        self.assertIn("BR", countries)
        self.assertEqual(_location_proof({"location": "Remote"}, "Remote. U.S. applicants only." )[1], "excluded")
        self.assertEqual(_location_proof({"secondaryLocations": [{"name": "New York", "country": "US"}]}, "Remote" )[1], "excluded")
        self.assertEqual(_location_proof({"location": "Remote", "secondaryLocations": [{"name": "New York", "country": "US"}]}, "Brazil is eligible." )[1], "brazil")
        self.assertEqual(_location_proof({"location": "Remote"}, "Our customers worldwide rely on our product. Clients in Brazil use it." )[1], "unknown")
        self.assertEqual(_location_proof({"location": "Remote"}, "Work from anywhere in the world." )[1], "brazil")
        self.assertEqual(_location_proof({"location": "Remote"}, "Work from anywhere in the world. U.S. applicants only." )[1], "unknown")
        self.assertEqual(_location_proof({"location": "Remote"}, "Applicants from Brazil are not eligible." )[1], "excluded")
        self.assertEqual(_location_proof({"location": "Remote"}, "Remote worldwide, excluding Brazil." )[1], "excluded")
        normalized = _normalize({"kind": "ashby", "url": "https://api.ashbyhq.com/posting-api/job-board/acme", "name": "Acme"},
                                {"id": "1", "title": "Engineer", "jobUrl": "https://jobs.ashbyhq.com/acme/1", "applyUrl": "https://jobs.ashbyhq.com/acme/1/application", "location": {"name": "Remote"}, "descriptionPlain": "U.S. applicants only."})
        self.assertTrue(normalized["location_evidence"].startswith("Remote | "))
        self.assertIn("U.S. applicants only.", normalized["location_evidence"])
        self.assertTrue(normalized["application_url"].endswith("/application"))

    def test_nested_greenhouse_markup_is_decoded_without_splashing_text_into_location(self):
        from html import escape

        duty = "Ship production AI agents."
        content = escape(escape(f'<div><p>{duty}</p><ul><li data-font="Symbol">Work from anywhere.</li></ul></div>'))
        posting = _normalize({"kind": "greenhouse", "url": "https://boards-api.greenhouse.io/v1/boards/fixture/jobs", "name": "Fixture"},
                             {"id": 1, "title": "FDE", "absolute_url": "https://job-boards.greenhouse.io/fixture/jobs/1",
                              "location": {"name": "Latin America - Remote"}, "content": content})
        self.assertEqual(posting["location"], "Latin America - Remote")
        self.assertEqual(posting["description"], duty + "\nWork from anywhere.")
        self.assertIn("Work from anywhere.", posting["location_evidence"])

    def test_role_location_beats_company_remote_boilerplate_and_labels_hybrid_buenos_aires(self):
        mx = {"location": {"name": "MEXICO"}}
        auth = "This position requires current legal authorization to work in the country where this position is located."
        self.assertEqual(_location_proof(mx, "We are a fully remote global company. " + auth), (["MX"], "excluded"))
        self.assertEqual(_location_proof(mx, "Remote work available."), (["MX"], "unknown"))
        argentina = {"categories": {"location": "Ciudad Autónoma de Buenos Aires"}, "workplaceType": "hybrid"}
        self.assertEqual(_location_proof(argentina, "Híbrido en CABA (2 días presenciales por semana)."), (["AR"], "excluded"))

    def test_remote_regions_are_eligible_when_they_include_brazil(self):
        for location in ("Brazil", "Remote – LATAM", "Latin America", "Worldwide", "Global", "Anywhere", "Remote (Global)"):
            with self.subTest(location=location):
                self.assertEqual(_location_proof({"location": location}, ""), (["BR"], "brazil"))
        self.assertEqual(_location_proof({}, "Work remotely. Remote — LATAM."), (["BR"], "brazil"))
        self.assertEqual(_location_proof({}, "You can work from anywhere."), (["BR"], "brazil"))
        self.assertEqual(_location_proof({}, "You can work from anywhere in Canada.")[1], "unknown")
        self.assertEqual(_location_proof({"location": "Remote – LATAM", "eligibleCountries": ["MX", "CO"]}, "")[1], "excluded")
        self.assertEqual(_location_proof({"location": "Remote – LATAM"}, "We hire across LATAM, excluding Brazil.")[1], "excluded")

    def test_hybrid_metadata_requires_an_eligible_office_even_with_remote_flag(self):
        posting = {"location": "New York", "workplaceType": "Hybrid", "isRemote": True,
                   "address": {"postalAddress": {"addressCountry": "United States"}}, "secondaryLocations": []}
        self.assertEqual(_location_proof(posting, ""), (["US"], "excluded"))
        self.assertEqual(_location_proof({**posting, "workplaceType": "Remote"}, ""), ([], "unknown"))
        self.assertEqual(_location_proof(posting, "Work from anywhere in the world.")[1], "unknown")
        self.assertEqual(_location_proof({**posting, "secondaryLocations": [{"location": "São Paulo", "country": "BR"}]}, "")[1], "brazil")
        self.assertEqual(_location_proof({**posting, "secondaryLocations": [{"location": "São Paulo"}]}, "")[1], "unknown")
        alternate = {"location": "San Mateo", "address": {"postalAddress": {"addressCountry": "United States"}}}
        self.assertEqual(_location_proof({**posting, "secondaryLocations": [alternate]}, "")[1], "excluded")

    def test_explicit_remote_scopes_use_the_role_and_all_allowed_locations(self):
        for location in ("US Remote", "United States", "North America", "Remote (USA)", "United States, Remote"):
            with self.subTest(location=location):
                self.assertEqual(_location_proof({"location": location}, "We are a global remote company.")[1], "excluded")
        lever = {"country": "US", "categories": {"location": "Remote USA", "allLocations": ["Remote USA", "Brazil"]}}
        self.assertEqual(_location_proof(lever, "")[1], "brazil")
        lever["categories"]["allLocations"] = ["Remote USA", "Rio de Janeiro"]
        self.assertEqual(_location_proof(lever, "Candidates must reside exclusively in the United States or Brazil.")[1], "unknown")
        self.assertEqual(_location_proof({"location": "US Remote"}, "You can work from anywhere in the world.")[1], "unknown")
        self.assertEqual(_location_proof({"location": "South America"}, "")[1], "brazil")
        required = "We do require successful candidates to be located in the United States."
        self.assertEqual(_location_proof({"location": "Remote"}, required)[1], "excluded")
        india = {"location": {"name": "Bengaluru, Karnataka, India"}}
        self.assertEqual(_location_proof(india, "Bengaluru, hybrid, two days a week in office.")[1], "excluded")
        self.assertEqual(_location_proof(india, "Benefits include hybrid flexibility.")[1], "unknown")

    def test_specific_required_office_and_country_overrule_employer_perk(self):
        assert _location_proof({"location": {"name": "San Francisco"}}, "This role requires in-office attendance 5 days a week.")[1] == "excluded"
        assert _location_proof({"location": "Sydney, Australia", "workplaceType": "Hybrid"}, "") == (["AU"], "excluded")
        assert _location_proof({"location": "United States"}, "Our team members can work from anywhere.")[1] == "excluded"

    def test_languages_require_mandatory_wording(self):
        self.assertEqual(_languages("Fluent German required. Spanish is a plus; English preferred."), ["german"])
        self.assertEqual(_languages("Professional level in Portuguese is required; French fluency is required. Must be fluent in German."), ["portuguese", "french", "german"])

    def test_salary_only_normalizes_usd_annual_brazil_or_global_tier(self):
        raw = {"compensation": {"compensationTiers": [{"title": "Brazil", "tierSummary": "USD 150,000 - USD 190,000 per year"}]}}
        self.assertEqual(_salary(raw, "", "brazil")[1], 190000)
        foreign = {"compensation": {"compensationTiers": [{"title": "United States", "tierSummary": "USD 205,000 - USD 300,000 per year"}]}}
        self.assertIsNone(_salary(foreign, "", "brazil")[1])
        self.assertIsNone(_salary({"salary": "USD 190000 annually"}, "", "unknown")[1])
        self.assertIsNone(_salary({"salary": "USD 190000 OTE annually"}, "Brazil eligible", "brazil")[1])

    def test_board_requests_are_never_redirected_off_the_allowlisted_host(self):
        from rolewatch.collector import OPENER, _NoRedirect

        handler = next(item for item in OPENER.handlers if isinstance(item, _NoRedirect))
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/"))
