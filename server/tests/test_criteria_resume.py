import os

import pytest

from rolewatch.criteria import SearchCriteria, configured_queries, criteria_from, set_criteria
from rolewatch.resume import ResumeImport, merge, preview, statements

TEXT = """Skills
• Rust, robotics and machine learning benchmarks
Work History
Staff Engineer | Example Company
• Built production retrieval services and
  shipped a hybrid search API.
• Led evaluation for deployed agent workflows.
Education
• Completed a technical course at Example University.
"""
EVIDENCE = [
    "Built production retrieval services and shipped a hybrid search API.",
    "Led evaluation for deployed agent workflows.",
]
PROFILE = {"facts": [{"id": "manual", "text": "Led a data modeling project."}], "languages": ["english"],
           "country": "Brazil", "salary_reference": 144000, "salary_preferred": 185000}


def test_criteria_change_search_terms_without_changing_verified_experience():
    desired = SearchCriteria(titles=[" Staff Data Engineer ", "staff data engineer", "AI Architect"],
                             skills=["MCP", "Agent evaluation"], salary_reference=150000, salary_preferred=185000)
    data = set_criteria(PROFILE, desired)
    assert data["facts"] == PROFILE["facts"] and data["languages"] == ["english"]
    assert criteria_from(data)["titles"] == ["Staff Data Engineer", "AI Architect"]
    assert criteria_from(data)["salary_reference"] == 150000
    assert [lookup[0] for lookup in configured_queries(data)] == ["Target roles", "Target work"]
    assert "MCP" in configured_queries(data)[1][1]


def test_resume_preserves_literal_work_statements_and_skips_skills_lists():
    assert statements(TEXT) == EVIDENCE
    proposed = preview(PROFILE, TEXT, "private/folder/resume.pdf")
    assert proposed["filename"] == "resume.pdf"
    assert proposed["retired"] == []
    assert proposed["candidates"][0]["topics"] == ["Context and retrieval"]
    assert proposed["candidates"][0]["source"] == EVIDENCE[0]


def test_resume_reimport_keeps_corrections_and_manual_facts():
    corrected = "Owned the retrieval API and shipped hybrid search."
    first = ResumeImport(filename="first.pdf", candidates=[
        {"source": EVIDENCE[0], "text": corrected}, {"source": EVIDENCE[1], "text": EVIDENCE[1]},
    ])
    saved = merge(PROFILE, first, "today")
    previewed = preview(saved, TEXT, "first.pdf")
    assert previewed["candidates"][0]["text"] == corrected
    assert all(item["existing"] for item in previewed["candidates"])
    updated = merge(saved, first, "today")
    assert saved["facts"] == updated["facts"]
    # A revised résumé retires the unedited item. The original manual fact
    # and an explicitly corrected item stay as supplemental evidence.
    revision = ResumeImport(filename="next.pdf", candidates=[
        {"source": "Owned the technical design of observability tools.", "text": "Owned the technical design of observability tools."},
    ])
    revised = merge(saved, revision, "tomorrow")
    assert {row["text"] for row in revised["facts"]} == {
        PROFILE["facts"][0]["text"], corrected, revision.candidates[0].text,
    }
    assert [item["preserved"] for item in preview(saved, f"• {revision.candidates[0].text}", "next.pdf")["retired"]] == [True, False]


def test_exact_existing_cv_import_does_not_duplicate_a_saved_fact():
    original = {"id": "cv-kilo-example", "text": "At Kilo Code: " + EVIDENCE[0]}
    profile = {**PROFILE, "facts": [original]}
    row = preview(profile, TEXT, "cv.pdf")["candidates"][0]
    saved = merge(profile, ResumeImport(filename="cv.pdf", candidates=[row]), "today")
    assert saved["facts"] == [original]


@pytest.mark.skipif(not os.getenv("ROLEWATCH_TEST_DB_URL"), reason="requires a disposable Postgres database")
def test_api_import_and_criteria_persist_separately_with_reusable_local_index(monkeypatch):
    from fastapi.testclient import TestClient

    from rolewatch import retrieval
    from rolewatch.api import app
    from rolewatch.store import db

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    values = []
    base = retrieval.local_embedding

    def embed(text):
        values.append(text)
        return base(text)

    monkeypatch.setattr(retrieval, "local_embedding", embed)
    with TestClient(app) as client:
        initial = client.get("/api/profile").json()
        criteria = client.get("/api/criteria").json()
        criteria.update(titles=["AI Architect"], skills=["Knowledge graphs"], salary_reference=146000)
        assert client.put("/api/criteria", json=criteria).json() == criteria
        drafted = client.post("/api/profile/resume/preview", json={"text": TEXT}).json()
        assert client.get("/api/profile").json()["facts"] == initial["facts"]
        request = {"filename": drafted["filename"], "candidates": drafted["candidates"]}
        first = client.put("/api/profile/resume", json=request).json()
        assert first["resume"]["count"] == 2
        assert len(first["facts"]) == len(initial["facts"]) + 2
        assert EVIDENCE[0] in values
        values.clear()
        assert client.put("/api/profile/resume", json=request).status_code == 200
        assert values == []
        assert client.get("/api/criteria").json() == criteria
        with db() as conn:
            assert conn.execute("SELECT count(*) AS n FROM experience_vectors").fetchone()["n"] >= 2
