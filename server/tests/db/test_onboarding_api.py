import pytest

from rolewatch import onboarding, resume, store
from rolewatch.boards import posting_key
from rolewatch.store import posting_id

BOARD = "https://boards-api.greenhouse.io/v1/boards/wikimedia/jobs"


def posting_for(identifier="1234", **changes):
    return {"key": posting_key("greenhouse", BOARD, identifier), "title": "Data Engineer",
            "company": "Wikimedia", "url": f"https://job-boards.greenhouse.io/wikimedia/jobs/{identifier}",
            "description": "Python", "location": "Remote", "workplace": "remote", "salary": "", **changes}


@pytest.mark.parametrize("with_resume", [False, True], ids=["titles-only", "with-resume"])
def test_claiming_a_preview_imports_the_same_posting_and_profile_once(onboarding_client, monkeypatch, with_resume):
    posting = posting_for(title="Senior Data Engineer", company="Wikimedia Foundation",
                          description="Build data platforms with Python.", salary="Not disclosed")
    monkeypatch.setattr(onboarding, "public_openings", lambda: [posting])
    criteria = {
        "titles": ["Data Engineer"], "residence": "BR", "work_arrangements": ["remote"],
    }
    if with_resume:
        monkeypatch.setenv("ROLEWATCH_OPENAI_DAILY_CALL_LIMIT", "100")
        monkeypatch.setattr(onboarding, "rank_preview_openings", lambda _criteria, candidates: candidates)

        def suggest(text, *, anonymous):
            assert anonymous is True
            assert text == "Data Engineer at Example Labs. Python. English."
            return ({
                "work_history": [{"id": "old-role", "title": "Data Engineer", "company": "Example Labs",
                                  "period": "2021–2024", "responsibilities": []}],
                "education": [], "certifications": [],
            }, {}, ["Python"], ["English"])

        monkeypatch.setattr(resume, "model_suggestions", suggest)
        parsed = onboarding_client.post("/api/onboarding/resume", headers={
            "content-type": "text/plain", "x-resume-name": "Sample%20CV.txt",
        }, content="Data Engineer at Example Labs. Python. English.")
        assert parsed.status_code == 200, parsed.text
        assert parsed.json()["skills"] == ["Python"]
        criteria["profile_draft"] = parsed.json()
    response = onboarding_client.post("/api/onboarding/search", json=criteria)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["opening"]["title"] == posting["title"]
    assert preview["opening"]["matched_title"] == "Data Engineer"
    assert preview["opening"]["matched_skills"] == (["Python"] if with_resume else [])
    assert "url" not in preview["opening"]

    path = f"/api/onboarding/search/{preview['search_id']}"
    assert onboarding_client.put(path).json() == onboarding_client.put(path).json() == {"opening_id": posting_id(posting)}
    assert onboarding_client.get(f"/api/jobs/{posting_id(posting)}").json()["posting_url"] == posting["url"]
    assert onboarding_client.get("/api/criteria").json()["skills"] == []
    profile = onboarding_client.get("/api/profile").json()
    if with_resume:
        assert profile["resume"]["filename"] == "Sample CV.txt"
        assert profile["languages"] == ["english"]
        assert profile["work_history"][0]["company"] == "Example Labs"
        with store.db() as conn:
            assessment = conn.execute("SELECT input FROM assessments").fetchone()["input"]
            assert "Skill: Python" in [fact["text"] for fact in assessment["profile"]["facts"]]
    else:
        assert not profile["facts"]
    with store.db(control=True) as conn:
        assert conn.execute("SELECT profile_draft FROM rolewatch_control.onboarding_searches WHERE id=%s",
                            (preview["search_id"],)).fetchone()["profile_draft"] is None
    assert onboarding_client.get("/api/runs/latest?include_onboarding=true").json()["onboarding"]["hidden"]
    with store.db() as conn:
        assert conn.execute("SELECT state,seen,new_versions FROM runs").fetchall() == [
            {"state": "screening", "seen": 1, "new_versions": 1},
        ]
        assert conn.execute("SELECT step_id,seen FROM run_steps").fetchall() == [{"step_id": "onboarding:boards", "seen": 1}]
        assert conn.execute("SELECT count(*) AS total FROM jobs").fetchone()["total"] == 1
        assert conn.execute("SELECT count(*) AS total FROM assessments").fetchone()["total"] == 1

@pytest.mark.parametrize("check", ["live", "closed", "failed", "failed_with_newer_posting"])
def test_claim_rechecks_old_preview_without_importing_profile(onboarding_client, monkeypatch, check):
    from datetime import datetime, timedelta, timezone

    seen = datetime.now(timezone.utc) - timedelta(hours=1)
    posting = posting_for(_onboarding_seen_at=seen.isoformat())
    monkeypatch.setattr(onboarding, "public_openings", lambda: [posting])
    def collect(source, **kwargs):
        if check.startswith("failed"):
            raise OSError("unavailable")
        return [posting] if check == "live" else []
    monkeypatch.setattr(onboarding.collector, "collect", collect)
    before = onboarding_client.get("/api/profile").json()
    preview = onboarding_client.post("/api/onboarding/search", json={
        "titles": ["Data Engineer"], "residence": "BR", "profile_draft": {"languages": ["English"]},
    }).json()
    expected_sighting = seen
    newer = None
    if check in ("closed", "failed_with_newer_posting"):
        expected_sighting = seen + timedelta(minutes=30)
        with store.db() as conn:
            run_id = store.enqueue_run(conn, "search")
            workspace_posting = {**posting, "description": "Build new data platforms with Rust.", "salary": "$120,000"}
            job_id, _, _ = store.ingest_posting(conn, workspace_posting, store.profile_data(conn), run_id)
            store.record_presence(conn, store.digest(BOARD)[:20], [job_id], seen_at=expected_sighting)
            newer = conn.execute("SELECT posting,current_version FROM jobs WHERE id=%s", (job_id,)).fetchone()
    response = onboarding_client.put(f"/api/onboarding/search/{preview['search_id']}?import_profile=false")
    assert response.json()["opening_id"] == posting_id(posting)
    assert onboarding_client.put(f"/api/onboarding/search/{preview['search_id']}?import_profile=false").json() == response.json()
    assert onboarding_client.get(f"/api/jobs/{posting_id(posting)}").json()["listing_closed"] is (check == "closed")
    assert onboarding_client.get("/api/profile").json() == before
    with store.db() as conn:
        source = conn.execute("SELECT last_seen_at,on_board,last_check_present FROM job_sources WHERE job_id=%s", (posting_id(posting),)).fetchone()
        if newer:
            assert conn.execute("SELECT posting,current_version FROM jobs WHERE id=%s", (posting_id(posting),)).fetchone() == newer
    assert source["on_board"] is (check != "closed")
    assert source["last_check_present"] is (check != "closed")
    if check != "live":
        assert abs((source["last_seen_at"] - expected_sighting).total_seconds()) < 1
    else:
        assert source["last_seen_at"] > seen + timedelta(minutes=50)


def test_new_account_claim_imports_all_previews_with_one_recheck_per_board(onboarding_client, monkeypatch):
    from datetime import datetime, timedelta, timezone

    seen = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    postings = [posting_for(str(i), _onboarding_seen_at=seen) for i in (1, 2)]
    monkeypatch.setattr(onboarding, "public_openings", lambda: postings)
    calls = []
    def collect(source, **kwargs):
        calls.append(source)
        return postings
    monkeypatch.setattr(onboarding.collector, "collect", collect)
    preview = onboarding_client.post("/api/onboarding/search", json={"titles": ["Data Engineer"], "residence": "BR"}).json()
    result = onboarding_client.put(f"/api/onboarding/search/{preview['search_id']}")
    assert result.json()["opening_id"] == posting_id(postings[0])
    with store.db() as conn:
        assert conn.execute("SELECT count(*) AS total FROM jobs").fetchone()["total"] == 2
    assert len(calls) == 1


def test_claim_does_not_lock_preview_during_board_read(workspace_database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta, timezone
    from threading import Event
    from fastapi.testclient import TestClient
    from rolewatch import api

    posting = posting_for(_onboarding_seen_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
    with store.db(control=True) as conn:
        identifier = onboarding.save_results(conn, {"titles": ["Data Engineer"], "residence": "BR"}, [posting])
    checking, both_checking, proceed = Event(), Event(), Event()
    calls = []
    def collect(source, **kwargs):
        calls.append(source)
        checking.set()
        if len(calls) == 2:
            both_checking.set()
        assert proceed.wait(10)
        return [posting]
    monkeypatch.setattr(onboarding.collector, "collect", collect)
    with TestClient(api.app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(client.put, f"/api/onboarding/search/{identifier}")
        try:
            assert checking.wait(5)
            with store.db(control=True) as conn:
                assert conn.execute("SELECT id FROM rolewatch_control.onboarding_searches WHERE id=%s FOR UPDATE NOWAIT", (identifier,)).fetchone()
            concurrent = pool.submit(client.put, f"/api/onboarding/search/{identifier}")
            assert both_checking.wait(5)
        finally:
            proceed.set()
        assert pending.result(timeout=10).json()["opening_id"] == posting_id(posting)
        assert concurrent.result(timeout=10).json()["opening_id"] == posting_id(posting)
        assert client.put(f"/api/onboarding/search/{identifier}").json()["opening_id"] == posting_id(posting)
        assert len(calls) == 2
    with store.db() as conn:
        assert conn.execute("SELECT count(*) AS total FROM runs").fetchone()["total"] == 1
        assert conn.execute("SELECT id FROM rolewatch_control.onboarding_searches").fetchall() == []
    other_workspace, _ = store.provision_workspace("user_other", "other@example.test")
    with store.bind_workspace(other_workspace), store.db() as conn:
        assert onboarding.claim_snapshot(conn, identifier) is None
        assert onboarding.claim_results(conn, identifier, []) is None
