import json

from rolewatch import job_search_apis
from rolewatch.evals import recordings
from rolewatch.evals.targets import index_coverage


def test_a_second_audit_build_on_the_same_cache_makes_no_provider_calls(monkeypatch, tmp_path):
    for name in ("SERPAPI_API_KEY", "ADZUNA_APP_ID", "ADZUNA_APP_KEY", "OPENAI_API_KEY", "EXA_API_KEY"):
        monkeypatch.setenv(name, "test-key")
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    monkeypatch.setattr(index_coverage, "AUDIT_COUNTRIES", ("GB",))
    monkeypatch.setattr(index_coverage, "AUDIT_FAMILIES", ("nurse",))
    monkeypatch.setattr(index_coverage, "AUDIT_SAMPLE_SHARE", 1.0)
    # The page reader has its own cache coverage. Resolve each result to its first link.
    monkeypatch.setattr(index_coverage, "resolve", lambda links: (links[0], None, None, None))
    requests = []

    def read_response(request, **_):
        requests.append(request.full_url)
        if "serpapi" in request.full_url:
            return json.dumps({"jobs_results": [{"title": "Nurse", "company_name": "NHS Trust", "location": "Leeds",
                                                 "apply_options": [{"link": "https://nhs.example/jobs/1"}]}]})
        return json.dumps({"results": [{"title": "Ward nurse", "company": {"display_name": "Care Ltd"},
                                        "location": {"display_name": "York"},
                                        "redirect_url": "https://care.example/jobs/2"}]})

    monkeypatch.setattr(job_search_apis, "read_response", read_response)

    first = index_coverage.write_sample("audit", tmp_path / "first", tmp_path / "cache", max_usd=1)
    assert len(requests) == 2 and first["references"] == 2
    assert first["resolved_by_country"] == {"GB": 2}
    second = index_coverage.write_sample("audit", tmp_path / "second", tmp_path / "cache", max_usd=1)
    assert len(requests) == 2 and second["provider_calls"] == 2
    assert all("test-key" not in path.read_text() for path in (tmp_path / "cache").rglob("*.json"))
    saved = json.loads((tmp_path / "second" / "cases.json").read_text())
    assert [(row["employer"], row["country"], row["family"]) for row in saved["references"]] == [
        ("NHS Trust", "GB", "nurse"), ("Care Ltd", "GB", "nurse")]
