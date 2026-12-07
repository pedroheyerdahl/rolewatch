from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic

from rolewatch import onboarding
from rolewatch.criteria import SearchCriteria


def test_requests_can_use_recent_catalogue_while_one_request_refreshes_it(monkeypatch):
    cached = ({"key": "cached"},)
    started, release = Event(), Event()
    monkeypatch.setattr(onboarding, "_catalogue", cached)
    monkeypatch.setattr(onboarding, "_refresh_after", monotonic() - 1)

    def collect(*_):
        started.set()
        assert release.wait(5)
        yield None, 0, [{"key": "fresh"}], None

    monkeypatch.setattr(onboarding.collector, "collect_boards", collect)
    with ThreadPoolExecutor(max_workers=2) as pool:
        refresh = pool.submit(onboarding.public_openings)
        try:
            assert started.wait(3)
            assert pool.submit(onboarding.public_openings).result(timeout=1) == cached
        finally:
            release.set()
        assert refresh.result()[0]["key"] == "fresh"


def test_preview_rejects_explicitly_incompatible_regions_and_arrangements():
    criteria = SearchCriteria(titles=["Data Engineer"], residence="BR", work_arrangements=["remote"]).model_dump()
    postings = [
        {"key": str(index), "title": "Data Engineer", "company": "Canonical", "location": location}
        for index, location in enumerate(("Home based - EMEA", "Office Based - Toronto, Canada", "Home based - Worldwide"))
    ]
    assert onboarding.search_openings(criteria, postings) == [postings[2]]


def test_resume_skills_break_ties_between_openings_that_fit_the_search():
    criteria = SearchCriteria(titles=["Data Engineer"], residence="BR").model_dump()
    postings = [
        {"key": str(index), "title": "Data Engineer", "company": "Employer", "location": "Remote",
         "description": description}
        for index, description in enumerate(("Build streaming tools in Scala.", "Build pipelines in Python and SQL."))
    ]
    assert onboarding.search_openings(criteria, postings, profile_skills=["Python"]) == postings[::-1]
    assert onboarding.search_openings(criteria, postings, profile_skills=["Ruby"]) == postings


def test_literal_fallback_keeps_cpp_and_csharp_distinct():
    criteria = SearchCriteria(titles=["C++ Engineer"], residence="BR").model_dump()
    postings = [
        {"key": title, "title": title, "company": "Employer", "location": "Remote"}
        for title in ("C# Engineer", "Senior C++ Engineer")
    ]
    assert onboarding.search_openings(criteria, postings, rank_matches=lambda *_: None) == postings[1:]
    card = onboarding.card({**postings[1], "description": "Experience in C# and C++."},
                           criteria, profile_skills=["C", "C#", "C++"])
    assert card["matched_skills"] == ["C#", "C++"]


def test_preview_prefers_compatible_remote_geography_over_country_restriction():
    criteria = SearchCriteria(titles=["Data Engineer"], residence="BR", work_arrangements=["remote"]).model_dump()
    source = {"kind": "greenhouse", "name": "Employer", "url": "https://boards-api.greenhouse.io/v1/boards/employer/jobs"}
    def opening(identifier, location, description):
        return onboarding.collector._normalize(source, {
            "id": identifier, "title": "Data Engineer", "absolute_url": f"https://boards.greenhouse.io/employer/jobs/{identifier}",
            "location": {"name": location}, "content": description,
        })
    restricted = opening(1, "Remote, United States", "Applicants must live in the United States.")
    unknown = opening(2, "Remote", "Open to remote applicants.")
    worldwide = opening(3, "Remote, Worldwide", "Work from anywhere.")
    brazil = opening(4, "Remote, Brazil", "Applicants in Brazil are welcome.")
    assert onboarding.search_openings(criteria, [restricted, unknown, worldwide, brazil]) == [worldwide, brazil, unknown]
    onsite = {**criteria, "work_arrangements": ["onsite"]}
    assert onboarding.search_openings(onsite, [restricted, worldwide, brazil]) == []


def test_preview_keeps_ambiguous_worksites_and_qualified_locations():
    criteria = SearchCriteria(titles=["Data Engineer"], residence="BR", work_arrangements=["remote"]).model_dump()
    postings = [
        {"key": str(i), "title": "Data Engineer", "company": "Employer", "location": label}
        for i, label in enumerate(("New York, United States", "Remote, United States (preferred)",
                                   "Hybrid, United States | Brazil", "Remote, United States | Remote"))
    ]
    assert onboarding.search_openings(criteria, postings) == postings
