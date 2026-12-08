import json

from rolewatch import job_search_apis
from rolewatch.evals import recordings
from rolewatch.evals.targets import index_coverage


def test_a_second_audit_build_on_the_same_cache_makes_no_provider_calls(monkeypatch, tmp_path):
    monkeypatch.setenv("SERPAPI_API_KEY", "test-key")
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    monkeypatch.setattr(index_coverage, "AUDIT_COUNTRIES", ("GB",))
    monkeypatch.setattr(index_coverage, "AUDIT_FAMILIES", ("nurse",))
    requests = []

    def read_response(request, **_):
        requests.append(request.full_url)
        return json.dumps({"jobs_results": [
            {"title": "Nurse", "company_name": "NHS Trust", "location": "Leeds",
             "apply_options": [{"link": "https://nhs.example/jobs/1"}]},
            {"title": "Ward nurse", "company_name": "Care Ltd", "location": "York",
             "apply_options": [{"link": "https://uk.indeed.com/viewjob?jk=1"},
                               {"link": "https://job-boards.greenhouse.io/care/jobs/2"}]},
        ]})

    monkeypatch.setattr(job_search_apis, "read_response", read_response)

    first = index_coverage.write_sample("audit", tmp_path / "first", tmp_path / "cache", max_usd=1)
    assert len(requests) == 1 and first["references_by_country"] == {"GB": 2}
    second = index_coverage.write_sample("audit", tmp_path / "second", tmp_path / "cache", max_usd=1)
    assert len(requests) == 1 and second["provider_calls"] == 1
    assert all("test-key" not in path.read_text() for path in (tmp_path / "cache").rglob("*.json"))
    saved = json.loads((tmp_path / "second" / "cases.json").read_text())
    # A result's ATS requisition wins over an aggregator link.
    assert [(row["employer"], row["url"], row["source_kind"]) for row in saved["references"]] == [
        ("NHS Trust", "https://nhs.example/jobs/1", "web"),
        ("Care Ltd", "https://job-boards.greenhouse.io/care/jobs/2", "greenhouse")]
