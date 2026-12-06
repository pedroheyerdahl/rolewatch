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


def test_feedback_queries_require_observed_ids_and_run_one_at_a_time():
    ungrounded = DiscoveryQuery(scope="web", query="invented reference", feedback_ids=["skip:999"])
    guided = DiscoveryQuery(scope="web", query="explicit Brazil eligibility",
                            feedback_ids=["skip:3", "skip:3"])
    overflow = DiscoveryQuery(scope="web", query="second guided query", feedback_ids=["skip:3"])
    broad = DiscoveryQuery(scope="boards", query="broad jobs")
    searches = next_searches([ungrounded, broad, guided, overflow], [], 2, feedback_ids={"skip:3"})
    assert [search["query"] for search in searches] == [guided.query]
    assert searches[0]["feedback_ids"] == ["skip:3"]
    assert next_searches([guided], [], 2) == []


def test_search_target_suggestions_use_profile_and_prompt_without_saving(monkeypatch):
    monkeypatch.setenv("ROLEWATCH_AI_ENGINE", "jev")
    import json
    from contextlib import nullcontext
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from rolewatch import api, config, discovery, paid_usage

    profile = {
        "facts": [{"id": "skill-manual-1", "text": "Skill: Python"}],
        "work_history": [{"title": "Platform Engineer", "company": "Private Company",
                          "responsibilities": ["Built a production retrieval service."]}],
        "resume": {"filename": "private.pdf", "target_work": ["Old imported work."]},
    }
    wanted = {"titles": ["Applied AI Engineer"], "work": ["Own production retrieval systems."]}
    calls = []
    monkeypatch.setattr(api, "db", nullcontext)
    monkeypatch.setattr(paid_usage, "reserve_call", lambda *_: None)
    monkeypatch.setattr(api, "profile_data", lambda _: profile)
    monkeypatch.setattr(api, "saved_criteria", lambda _: {"titles": []})

    def structured_model(model, schema, _prompt, *, timeout, include_raw):
        assert model == config.OPENAI_MODEL
        assert schema is discovery.SearchTargetSuggestions and timeout == 40 and include_raw
        return SimpleNamespace(invoke=lambda messages: calls.append(messages) or {"parsed": wanted})

    monkeypatch.setattr(discovery, "structured_model", structured_model)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    client = TestClient(api.app)
    direction = "Foco em posições de IA"
    response = client.post("/api/profile/work-suggestions", json={"prompt": direction})
    assert response.status_code == 200
    assert response.json() == wanted
    content = calls[0][-1][1]
    assert direction in content
    payload = json.loads(content)
    assert payload["direction"] == direction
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
    monkeypatch.setattr(api, "db", nullcontext)
    monkeypatch.setattr(api, "profile_data", lambda _: {})
    assert TestClient(api.app).post("/api/profile/work-suggestions", json={}).status_code == 503


def test_site_queries_scope_to_observed_public_employer_and_share_search_budget():
    rows = [
        {"url": "https://www.tulipsoftware.com/careers", "state": "unverified"},
        {"url": "https://nordicwidgets.com/careers", "state": "candidate"},
        {"url": "https://blockedemployer.com/careers", "state": "excluded"},
        {"url": "https://jobs.ashbyhq.com/tulip", "state": "candidate"},
        {"url": "https://127.0.0.1/jobs", "state": "candidate"},
    ]
    previous = [{"query": "backend systems jobs", "domains": []}]
    requests = [DiscoveryQuery.model_validate({"scope": "site", "site_lead": i, "query": "Backend systems jobs"})
                for i in (99, 3, 4, 5, 1, 1, 2)]
    assert next_searches(requests, [], 3, rows=rows) == []
    results = next_searches(requests, previous, 2, rows=rows)
    assert [search["domains"] for search in results] == [["tulipsoftware.com"], ["nordicwidgets.com"]]
    assert all(search["scope"] == "site" for search in results)
    assert next_searches(requests, [*previous, *results], 2, rows=rows) == []
