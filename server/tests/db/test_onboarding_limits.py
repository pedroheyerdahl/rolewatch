from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from rolewatch import onboarding, store, worker


def test_resume_attempts_are_limited_per_client_before_parsing(onboarding_client, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_OPENAI_DAILY_CALL_LIMIT", "200")
    first = {"x-rolewatch-preview-client": "a" * 64, "content-type": "application/octet-stream"}
    second = {"x-rolewatch-preview-client": "b" * 64, "content-type": "text/plain"}
    for _ in range(3):
        assert onboarding_client.post("/api/onboarding/resume", headers=first, content=b"file").status_code == 415
    assert onboarding_client.post("/api/onboarding/resume", headers=first, content=b"file").status_code == 429
    response = onboarding_client.post("/api/onboarding/resume", headers=second, content="\u00ad".encode())
    assert response.status_code == 422
    assert response.json()["detail"] == "This résumé has no readable text."
    with store.db(control=True) as conn:
        assert conn.execute("SELECT calls FROM rolewatch_control.onboarding_resume_usage").fetchone() is None


def test_search_attempts_are_limited_per_client_even_without_matches(onboarding_client, monkeypatch):
    monkeypatch.setattr(onboarding, "public_openings", lambda: [])
    data = {"titles": ["Data Engineer"], "residence": "BR"}
    first = {"x-rolewatch-preview-client": "a" * 64}
    second = {"x-rolewatch-preview-client": "b" * 64}
    for _ in range(12):
        assert onboarding_client.post("/api/onboarding/search", headers=first, json=data).status_code == 200
    assert onboarding_client.post("/api/onboarding/search", headers=first, json=data).status_code == 429
    assert onboarding_client.post("/api/onboarding/search", headers=second, json=data).status_code == 200


def test_worker_removes_abandoned_resume_drafts_without_new_searches(workspace_database, monkeypatch):
    expired, current = uuid4(), uuid4()
    with store.db(control=True) as conn:
        conn.execute("""INSERT INTO rolewatch_control.onboarding_searches
                        (id,created_at,criteria,postings,profile_draft)
                        VALUES (%s,now()-interval '2 days','{}','[]','{"facts":[]}'),
                               (%s,now()-interval '2 hours','{}','[]','{"facts":[]}')""", (expired, current))
    monkeypatch.setattr(worker, "check_schedule", lambda: False)
    monkeypatch.setattr(worker, "workspace_turn", lambda *_: False)
    with ThreadPoolExecutor() as pool:
        for turn in worker.WorkspaceDispatcher(pool, pool).dispatch(0):
            turn.result()
    with store.db(control=True) as conn:
        assert conn.execute("SELECT id FROM rolewatch_control.onboarding_searches").fetchall() == [{"id": current}]
