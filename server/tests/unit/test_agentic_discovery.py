from rolewatch.discovery import DiscoveryQuery, choose_leads, next_searches


def test_agent_can_choose_only_fresh_observed_leads():
    rows = [
        {"url": "https://jobs.example.com/a", "state": "candidate"},
        {"url": "https://jobs.example.com/b", "state": "known"},
        {"url": "https://jobs.example.com/c", "state": "candidate"},
    ]
    assert choose_leads(rows, [3, 3, 9, 2, 1], 1) == ["https://jobs.example.com/c"]


def test_repeat_query_is_skipped_even_when_whitespace_and_case_change():
    boards = DiscoveryQuery(scope="boards", query=" Remote  data jobs ")
    web = DiscoveryQuery(scope="web", query="Remote data jobs")
    receipts = [{"id": "exa:abc", "query": "remote data jobs", "domains": ["jobs.lever.co"]}]
    assert next_searches([boards, web, web], receipts, 2) == [
        {"query": "Remote data jobs", "domains": [], "seen": 0, "error": None},
    ]
    assert next_searches([web], receipts, 0) == []


def test_search_target_suggestions_use_profile_and_prompt_without_saving(monkeypatch):
    import json
    from contextlib import nullcontext
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from rolewatch import api, config, discovery

    profile = {
        "facts": [{"id": "skill-manual-1", "text": "Skill: Python"}],
        "work_history": [{"title": "Platform Engineer", "company": "Private Company",
                          "responsibilities": ["Built a production retrieval service."]}],
        "resume": {"filename": "private.pdf", "target_work": ["Old imported work."]},
    }
    wanted = {"titles": ["Applied AI Engineer"], "work": ["Own production retrieval systems."]}
    calls = []
    monkeypatch.setattr(api, "db", nullcontext)
    monkeypatch.setattr(api, "profile_data", lambda _: profile)
    monkeypatch.setattr(api, "saved_criteria", lambda _: {"titles": []})

    def reviewer(model, _schema):
        assert model == config.SEARCH_MODEL
        return SimpleNamespace(invoke=lambda messages: calls.append(messages) or {"parsed": wanted})

    monkeypatch.setattr(discovery, "reviewer", reviewer)
    monkeypatch.setenv("ROLEWATCH_ENABLE_SEARCH_AI", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    client = TestClient(api.app)
    response = client.post("/api/profile/work-suggestions", json={"prompt": "Focus on AI roles"})
    assert response.status_code == 200
    assert response.json() == wanted
    payload = json.loads(calls[0][-1][1])
    assert payload["direction"] == "Focus on AI roles"
    assert payload["skills"] == ["Python"]
    assert payload["work_history"] == [
        {"title": "Platform Engineer", "responsibilities": ["Built a production retrieval service."]},
    ]
    assert client.get("/api/criteria").json()["titles"] == []


def test_search_target_suggestions_require_provider_credentials(monkeypatch):
    from contextlib import nullcontext

    from fastapi.testclient import TestClient
    from rolewatch import api

    monkeypatch.setenv("OPENAI_API_KEY", " ")
    monkeypatch.setenv("ROLEWATCH_ENABLE_SEARCH_AI", "1")
    monkeypatch.setenv("ROLEWATCH_MODEL", "fixture")
    monkeypatch.setattr(api, "db", nullcontext)
    monkeypatch.setattr(api, "profile_data", lambda _: {})
    assert TestClient(api.app).post("/api/profile/work-suggestions", json={}).status_code == 503


def test_resume_credentials_alone_keep_screening_manual(monkeypatch):
    from rolewatch import store

    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.delenv("ROLEWATCH_ENABLE_SEARCH_AI", raising=False)
    assert store.assessment_mode("search") == "manual"

    monkeypatch.setenv("ROLEWATCH_ENABLE_SEARCH_AI", "1")
    assert store.assessment_mode("search") == "model"
