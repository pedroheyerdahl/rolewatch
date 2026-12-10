import json
from types import SimpleNamespace

import pytest

from rolewatch import index_coverage, job_search_apis
from rolewatch.evals import recordings
from rolewatch.evals.targets import index_coverage as coverage_target


def test_a_second_audit_build_on_the_same_cache_makes_no_provider_calls(monkeypatch, tmp_path):
    monkeypatch.setenv("SERPAPI_API_KEY", "test-key")
    monkeypatch.setenv("ADZUNA_APP_ID", "test-id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "test-key")
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    monkeypatch.setattr(index_coverage, "AUDIT_COUNTRIES", ("GB",))
    monkeypatch.setattr(index_coverage, "AUDIT_FAMILIES", ("nurse",))
    requests = []

    def read_response(request, **_):
        requests.append(request.full_url)
        if "adzuna" in request.full_url:
            return json.dumps({"results": [
                # Google Jobs lists this opening too, so it counts once.
                {"title": "Nurse", "company": {"display_name": "NHS Trust"}, "location": {"display_name": "Leeds"},
                 "redirect_url": "https://www.adzuna.co.uk/jobs/details/1"},
                {"title": "Night nurse", "company": {"display_name": "Care Ltd"},
                 "location": {"display_name": "Hull, East Riding"}, "redirect_url": "https://www.adzuna.co.uk/jobs/details/2"},
                # A second listing from the same engine is its own opening, here named by its town.
                {"title": "Night nurse", "company": {"display_name": "Care Ltd"},
                 "location": {"display_name": "Sutton, Hull", "area": ["UK", "Yorkshire", "East Riding", "Hull", "Sutton"]},
                 "redirect_url": "https://www.adzuna.co.uk/jobs/details/3"},
            ]})
        return json.dumps({"jobs_results": [
            {"title": "Nurse", "company_name": "NHS Trust", "location": "Leeds",
             "apply_options": [{"link": "https://nhs.example/jobs/1"}]},
            {"title": "Ward nurse", "company_name": "Care Ltd", "location": "York",
             "apply_options": [{"link": "https://uk.indeed.com/viewjob?jk=1"},
                               {"link": "https://job-boards.greenhouse.io/care/jobs/2"}]},
        ]})

    monkeypatch.setattr(job_search_apis, "read_response", read_response)

    first = coverage_target.write_sample("audit", tmp_path / "first", tmp_path / "cache", max_usd=1)
    assert len(requests) == 2 and first["references_by_country"] == {"GB": 4}
    second = coverage_target.write_sample("audit", tmp_path / "second", tmp_path / "cache", max_usd=1)
    assert len(requests) == 2 and second["provider_calls"] == 2
    assert all("test-key" not in path.read_text() and "test-id" not in path.read_text()
               for path in (tmp_path / "cache").rglob("*.json"))
    saved = json.loads((tmp_path / "second" / "cases.json").read_text())
    # A result's ATS requisition wins over an aggregator link.
    assert [(row["employer"], row["url"], row["source_kind"]) for row in saved["references"]] == [
        ("NHS Trust", "https://nhs.example/jobs/1", "web"),
        ("Care Ltd", "https://job-boards.greenhouse.io/care/jobs/2", "greenhouse"),
        ("Care Ltd", "https://www.adzuna.co.uk/jobs/details/2", "web"),
        ("Care Ltd", "https://www.adzuna.co.uk/jobs/details/3", "web")]
    assert saved["references"][-1]["location"] == "Hull"


def coverage_row(sample, url, title, location, found=False):
    ref = index_coverage.reference(sample, url, "Acme", title, location, country="GB")
    return index_coverage.scored(ref, {"found": found})


def test_capture_recapture_pairs_each_opening_once():
    rows = [coverage_row("audit", "https://acme.example/a", "Nurse", "Leeds", found=True),
            coverage_row("audit", "https://acme.example/b", "Nurse", "Leeds"),
            coverage_row("licensed", "https://board.example/c", "Nurse", "York, England | Leeds, England")]
    cell, = index_coverage.capture_recapture(rows)
    assert (cell["overlap"], cell["estimated_total"], cell["index_share"]) == (1, 2.0, 0.5)


def test_capture_recapture_pairs_requisitions_first_whatever_the_order():
    audit = [coverage_row("audit", "https://acme.example/x", "Nurse", "Leeds"),
             coverage_row("audit", "https://acme.example/y", "Nurse", "York")]
    licensed = [coverage_row("licensed", "https://acme.example/y", "Nurse", "York | Leeds"),
                coverage_row("licensed", "https://board.example/w", "Nurse", "Leeds")]
    for rows in (audit + licensed, audit[::-1] + licensed[::-1]):
        cell, = index_coverage.capture_recapture(rows)
        assert (cell["overlap"], cell["estimated_total"]) == (2, 2.0)


def test_fallback_location_matches_whole_places():
    assert index_coverage._location_agrees("York, England", "Leeds, England | York, England")
    assert not index_coverage._location_agrees("York, England", "New York, NY, USA")
    assert index_coverage._location_agrees("york ,  England", "Not disclosed")
    # A shared work mode is no shared place.
    assert not index_coverage._location_agrees("Remote, Canada", "Warsaw, Poland | Remote, Brazil")
    assert index_coverage._location_agrees("Remote, Canada", "Remote, Canada")
    assert index_coverage._location_agrees("Remote", "Warsaw, Poland")


def test_an_audit_with_a_failed_cell_is_incomplete(monkeypatch, tmp_path):
    monkeypatch.setenv("SERPAPI_API_KEY", "test-key")
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    monkeypatch.setattr(index_coverage, "AUDIT_COUNTRIES", ("GB", "US"))
    monkeypatch.setattr(index_coverage, "AUDIT_FAMILIES", ("nurse",))

    def read_response(request, **_):
        if "gl=us" in request.full_url:
            raise OSError("SerpApi unavailable")
        return json.dumps({"jobs_results": [{"title": "Nurse", "company_name": "NHS Trust",
                                             "apply_options": [{"link": "https://nhs.example/jobs/1"}]}]})

    monkeypatch.setattr(job_search_apis, "read_response", read_response)
    built = coverage_target.write_sample("audit", tmp_path / "panel", tmp_path / "cache", max_usd=1)
    assert built["references_by_country"] == {"GB": 1, "US": 0} and built["complete"] is False


def test_cases_reject_an_unknown_sample(tmp_path):
    (tmp_path / "cases.json").write_text(json.dumps({"references": [{"sample": "../escape", "url": "x"}]}))
    with pytest.raises(ValueError, match="Unknown sample"):
        list(coverage_target.cases(SimpleNamespace(dataset=tmp_path / "cases.json")))


def test_licensed_references_score_employer_openings_and_name_unmeasured_countries(tmp_path, monkeypatch):
    record = {"company": "Acme", "job_title": "Nurse", "discovered_at": "2026-12-09T00:00:00", "country_code": "AU",
              "company_domain": "acme.example"}
    posting = [{"@type": "JobPosting", "validThrough": "2099-01-31"}]
    # A page that names one opening without JobPosting markup (like IVB's) is not scored: the sample measures ATS
    # requisitions and structured-data postings only.
    pages = {"https://jobs.acme.example/offene-stellen/helfer-fahrzeugvorbereitung-bus": [],
             "https://jobs.acme.example/stellen/fahrer": posting,
             "https://jobs.acme.example/vacatures/jurist-regres/": posting,
             "https://careers.acme.example/registered-nurse-52297": posting,
             "https://recrutement.lapostegroupe.com/offre/7": posting,
             "https://jobs.acme.example/pro/cleaner-signup": [],
             "https://jobs.acme.example/careers": posting * 2,
             "https://jobs.acme.example/vacatures/expired/": [{"@type": "JobPosting", "validThrough": "2026-12-01"}],
             "https://jobs.acme.example/jobs/9": None}
    fetched = []

    def page_job_postings(url):
        fetched.append(url)
        if url not in pages:
            raise OSError("unreachable")
        return pages[url]

    monkeypatch.setattr(coverage_target.career, "page_job_postings", page_job_postings)
    (tmp_path / "page.json").write_text(json.dumps({"data": [
        {**record, "final_url": "https://apply.workable.com/acme/j/ABC123/"},
        *({**record, "final_url": url} for url in pages if "lapostegroupe" not in url),
        {**record, "company": "Colissimo", "company_domain": "colissimo.fr",
         "final_url": "https://recrutement.lapostegroupe.com/offre/7"},
        {**record, "final_url": "https://jobs.acme.example/jobs/8"},
        {**record, "final_url": "https://www.mycareersfuture.gov.sg/job/3"},
        {**record, "final_url": "http://[malformed/job/6"},
        {**record, "final_url": "https://jobs.acme.example/jobs/4", "closed_at": "2026-12-09T12:00:00"},
        {**record, "country_code": "BR", "url": "https://www.linkedin.com/jobs/view/5"}]}))
    references, notes = coverage_target.licensed_references(tmp_path)
    assert [ref["url"] for ref in references] == ["https://apply.workable.com/acme/j/ABC123/",
                                                   "https://jobs.acme.example/stellen/fahrer",
                                                   "https://jobs.acme.example/vacatures/jurist-regres/",
                                                   "https://careers.acme.example/registered-nurse-52297",
                                                   "https://recrutement.lapostegroupe.com/offre/7"]
    assert notes == {"unscored_links": {"jobs.acme.example": 6, "mycareersfuture.gov.sg": 1, "no link": 1,
                                        "linkedin.com": 1},
                     "references_by_country": {"AU": 5}, "unmeasured_countries": {"BR": 1}}
    assert sorted(fetched) == sorted([*pages, "https://jobs.acme.example/jobs/8"])

    checked = json.loads((tmp_path / coverage_target.POSTING_CHECKS).read_text())
    assert checked["https://jobs.acme.example/vacatures/expired/"] == {"validThrough": "2026-12-01"}
    assert checked["https://jobs.acme.example/pro/cleaner-signup"] is False

    fetched.clear()  # A rebuild reads checked pages from the sample's cache and retries only the unreachable one.
    assert coverage_target.licensed_references(tmp_path) == (references, notes)
    assert fetched == ["https://jobs.acme.example/jobs/8"]

    brazil_find = index_coverage.reference("user_finds", "https://jobs.lever.co/acme/1", "Acme", "Nurse",
                                           country="BR")
    (tmp_path / "cases.json").write_text(json.dumps({"sample": "licensed", "references": [*references, brazil_find],
                                                     **notes}))
    monkeypatch.setattr(index_coverage, "index_metrics", lambda conn: {})
    rows = [coverage_target.score(case, {"found": True} if "url" in case["input"] else coverage_target.run(case))
            for case in coverage_target.cases(SimpleNamespace(dataset=tmp_path / "cases.json"))]
    card = coverage_target.scorecard(None, rows)
    assert card["recall_by"]["country"]["BR"] == {"found": 1, "references": 1, "recall": 1.0,
                                                  "unmeasured": {"licensed": 1}}
    assert card["recall_by"]["country"]["AU"]["references"] == 5
    assert card["unscored_links"] == {"licensed": notes["unscored_links"]}
