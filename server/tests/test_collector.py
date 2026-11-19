import json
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

    def test_collect_runs_only_after_source_validation_and_rejects_bad_provider_payload(self):
        with patch("rolewatch.collector.subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = '{"collector":"jobmaxxing","jobs":[]}'
            run.return_value.stderr = ""
            self.assertEqual(collect({"id": "x", "name": "Acme", "kind": "lever", "url": "https://api.lever.co/v0/postings/acme?junk=1"}), [])
            passed = json.loads(run.call_args.kwargs["input"])
            self.assertEqual(passed["url"], "https://api.lever.co/v0/postings/acme")
            with self.assertRaises(ValueError):
                collect({"id": "x", "name": "Acme", "kind": "lever", "url": "https://evil.example/v0/postings/acme"})
            self.assertEqual(run.call_count, 1)
            run.return_value.stdout = '{"collector":"wrong","jobs":[]}'
            with self.assertRaisesRegex(ValueError, "Invalid collector response"):
                collect({"id": "x", "name": "Acme", "kind": "lever", "url": "https://api.lever.co/v0/postings/acme"})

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
                                {"id": "1", "title": "Engineer", "jobUrl": "https://jobs.ashbyhq.com/acme/1", "location": "Remote", "descriptionPlain": "U.S. applicants only."})
        self.assertIn("U.S. applicants only.", normalized["location_evidence"])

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

    def test_malformed_provider_fails(self):
        with patch("rolewatch.collector.subprocess.run") as run:
            run.return_value.returncode = 1
            run.return_value.stderr = "HTTP 503"
            with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
                collect({"id": "x", "name": "Acme", "kind": "ashby", "url": "https://api.ashbyhq.com/posting-api/job-board/acme"})
