from contextlib import nullcontext
from concurrent.futures import CancelledError
from types import SimpleNamespace
from urllib.error import HTTPError

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import RateLimitError
from psycopg.types.json import Jsonb

from rolewatch import api, collector, discovery_leads, screening_runs, store, worker
from rolewatch.boards import workday
from rolewatch.store import add_source, digest, enqueue_run, profile_data, record_presence, record_status, version_posting

from tests.search_fixtures import POSTING, insert_legacy_run, queue_discovery_leads, verify_discovery_leads


def test_search_requires_model_credentials_and_rejects_retired_run_types(api_client, conn, monkeypatch):
    assert api_client.post("/api/runs", json={"kind": "demo"}).status_code == 422
    assert api_client.post("/api/runs", json={"kind": "links"}).status_code == 422
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert api_client.put("/api/criteria", json={
        "residence": "BR", "salary_minimum": 90000, "skills": ["Build production AI systems"],
    }).status_code == 200
    assert api_client.post("/api/runs", json={"kind": "search"}).status_code == 503
    assert conn.execute("SELECT count(*) AS total FROM runs").fetchone()["total"] == 0


def test_run_history_keeps_latest_full_search_after_newer_live_updates(api_client, conn):
    search_id = enqueue_run(conn, "search")
    conn.execute("""
        INSERT INTO runs (id, kind, state, created_at)
        SELECT gen_random_uuid(), 'live', 'complete', now() + n * interval '1 second'
        FROM generate_series(1, 51) n
    """)

    history = api_client.get("/api/runs").json()

    assert len(history) == 51
    assert all(run["kind"] == "live" for run in history[:-1])
    assert history[-1]["id"] == str(search_id)


@pytest.mark.parametrize("in_flight", ["collection", "screening", None])
def test_inbox_cancel_targets_active_work_or_leaves_the_choice_to_the_user(api_client, conn, profile, in_flight):
    older = enqueue_run(conn, "search")
    newer = enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET created_at=now()+interval '1 second' WHERE id=%s", (newer,))
    if in_flight == "collection":
        assert screening_runs.claim_run(conn)["id"] == older
    elif in_flight == "screening":
        conn.execute("UPDATE runs SET state='screening'")
        assert version_posting(conn, POSTING, profile, older)
        record_presence(conn, "cancel-target-fixture", [store.posting_id(POSTING)])
        task, = screening_runs.claim_assessments(conn)
        assert task["run_id"] == older and task["actionable"]

    summary = api_client.get("/api/runs/latest?include_onboarding=true").json()
    assert summary["watching"]
    assert summary["active_run_id"] == (str(older) if in_flight else None)
    assert summary.get("multiple_cancel_targets", False) is (in_flight is None)
    if in_flight:
        assert api_client.post(f"/api/runs/{summary['active_run_id']}/cancel").status_code == 200
        assert conn.execute("SELECT state FROM runs WHERE id=%s", (newer,)).fetchone()["state"] != "cancelled"


def test_active_run_reads_include_pending_assessments_after_failed_collection(api_client, conn, profile):
    finished = enqueue_run(conn, "live")
    conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (finished,))
    run_id = enqueue_run(conn, "search")
    assert screening_runs.claim_run(conn)["id"] == run_id
    assert version_posting(conn, POSTING, profile, run_id)
    screening_runs.mark_run_failed(conn, run_id)

    active, = api_client.get("/api/runs?active_only=true").json()
    assert (active["id"], active["phase"], active["pending_assessments"]) == (str(run_id), "error", 1)
    task, = screening_runs.claim_assessments(conn)
    screening_runs.record_assessment_result(conn, task, {"outcome": "strong"})
    assert api_client.get("/api/runs?active_only=true").json() == []
    history = {item["id"]: item for item in api_client.get("/api/runs").json()}
    assert set(history) == {str(run_id), str(finished)}
    assert (history[str(run_id)]["phase"], history[str(run_id)]["matches"]) == ("error", 1)


def test_run_summary_backs_off_during_screening_wait_and_signals_new_results(api_client, conn, profile):
    run_id = enqueue_run(conn, "rescreen")
    assert version_posting(conn, POSTING, profile, run_id)
    screening_runs.settle_run(conn, run_id, collected=True)
    conn.execute("""UPDATE assessments SET retry_at=now()+interval '1 hour',budget_deferred=true
                    WHERE run_id=%s""", (run_id,))

    waiting = api_client.get("/api/runs/latest").json()
    assert waiting["watching"] and not waiting["polling"]
    screening_runs.record_run_progress(conn, run_id, receipts=[])
    assert api_client.get("/api/runs/latest").json()["inbox_revision"] == waiting["inbox_revision"]

    conn.execute("UPDATE assessments SET retry_at=now() WHERE run_id=%s", (run_id,))
    assert api_client.get("/api/runs/latest").json()["polling"]
    task, = screening_runs.claim_assessments(conn)
    screening_runs.record_assessment_result(conn, task, {"outcome": "strong"})
    complete = api_client.get("/api/runs/latest").json()
    assert complete["inbox_revision"] != waiting["inbox_revision"]
    assert not complete["watching"] and not complete["polling"]


def test_cancelling_an_empty_queued_run_is_repeatable_and_prevents_claims(api_client, conn):
    run_id = enqueue_run(conn, "search")
    for _ in range(2):
        response = api_client.post(f"/api/runs/{run_id}/cancel")
        assert response.status_code == 200, response.text
    screening_runs.recover_work(conn)
    assert screening_runs.claim_run(conn) is None
    latest = api_client.get("/api/runs/latest").json()
    assert latest["latest"]["phase"] == "cancelled"
    assert latest["latest"]["finished_at"]
    assert not latest["watching"]


def test_paused_screening_stays_in_history_and_can_resume_or_cancel(api_client, conn, profile, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_AI_ENGINE", "jev")
    run_id = enqueue_run(conn, "live")
    assert version_posting(conn, POSTING, profile, run_id)
    screening_runs.settle_run(conn, run_id, collected=True)
    conn.execute("""
        INSERT INTO runs (id, kind, state, created_at)
        SELECT gen_random_uuid(), 'live', 'complete', now() + n * interval '1 second'
        FROM generate_series(1, 51) n
    """)

    path = f"/api/runs/{run_id}"
    response = api_client.put(f"{path}/screening", json={"paused": True})
    assert response.status_code == 200, response.text
    run = next(row for row in api_client.get("/api/runs").json() if row["id"] == str(run_id))
    assert (run["phase"], run["pending_assessments"]) == ("paused", 1)
    assert not api_client.get("/api/runs/latest").json()["watching"]
    screening_runs.recover_work(conn)
    assert not screening_runs.claim_assessments(conn)

    assert api_client.put(f"{path}/screening", json={"paused": False}).status_code == 200
    task, = screening_runs.claim_assessments(conn)
    assert task["run_id"] == run_id
    assert api_client.put(f"{path}/screening", json={"paused": True}).status_code == 200
    error = HTTPError("https://ai-gateway.vercel.sh/v1/evaluate", 402, "Provider error", {}, None)
    screening_runs.record_assessment_failure(conn, task, error)
    monkeypatch.setenv("ROLEWATCH_AI_ENGINE", "openai")
    screening_runs.recover_work(conn)
    assert not screening_runs.claim_assessments(conn)
    assert not api_client.get("/api/runs/latest?include_onboarding=true").json()["screening_billing_blocked"]
    assert api_client.post(f"{path}/cancel").status_code == 200
    assert conn.execute("SELECT state,cancelled_after_collection FROM runs WHERE id=%s", (run_id,)).fetchone() == {
        "state": "cancelled", "cancelled_after_collection": True,
    }


def test_resuming_a_paused_run_with_no_remaining_assessments_closes_it(api_client, conn):
    run_id = enqueue_run(conn, "search")
    conn.execute("""UPDATE runs SET state='paused', sources='[{"id":"board","state":"ok"}]'
                    WHERE id=%s""", (run_id,))

    response = api_client.put(f"/api/runs/{run_id}/screening", json={"paused": False})
    assert response.status_code == 200
    assert response.json() == {"paused": False, "phase": "ready"}
    run, = api_client.get("/api/runs").json()
    assert run["phase"] == "ready"
    assert run["finished_at"]
    assert api_client.get("/api/runs/latest").json()["active_run_id"] is None
    assert api_client.put(f"/api/runs/{run_id}/screening", json={"paused": True}).status_code == 409
    assert api_client.post(f"/api/runs/{run_id}/cancel").status_code == 409


@pytest.mark.parametrize("engine", ["openai", "jev"])
def test_screening_billing_pause_follows_the_active_provider(api_client, conn, profile, monkeypatch, engine):
    monkeypatch.setenv("ROLEWATCH_AI_ENGINE", engine)
    reason = f"{engine}_billing"
    run_id = enqueue_run(conn, "live")
    assert version_posting(conn, POSTING, profile, run_id)
    screening_runs.settle_run(conn, run_id, collected=True)
    task, = screening_runs.claim_assessments(conn)
    if engine == "jev":
        error = HTTPError("https://ai-gateway.vercel.sh/v1/evaluate", 402, "Provider error", {}, None)
    else:
        response = httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
        message = "You have no credits remaining. Add credits to continue using the API."
        error = RateLimitError(f"Error code: 429 - {message}", response=response, body={"message": message})
    screening_runs.record_assessment_failure(conn, task, error)

    run, = api_client.get("/api/runs").json()
    assert run["screening_billing_blocked"] and run["phase"] == "paused"
    assert run["pending_assessments"] == 1
    summary = api_client.get("/api/runs/latest?include_onboarding=true").json()
    assert summary["screening_billing_blocked"] and summary["screening_billing_issue"] == reason
    screening_runs.recover_work(conn)
    assert screening_runs.claim_assessments(conn) == []
    monkeypatch.setenv("ROLEWATCH_AI_ENGINE", "jev" if engine == "openai" else "openai")
    screening_runs.recover_work(conn)
    resumed, = screening_runs.claim_assessments(conn)
    assert resumed["version"] == task["version"] and resumed["attempt"] == task["attempt"]
    assert not api_client.get("/api/runs").json()[0]["screening_billing_blocked"]


def test_hosted_pause_persists_without_a_worker_and_billing_status_stays_in_its_workspace(pilot_client, token):
    store.allow_workspace_email("alice@example.test")
    workspace, _ = store.provision_workspace("user_alice", "alice@example.test")
    with store.bind_workspace(workspace), store.db() as conn:
        run_id = enqueue_run(conn, "search")
        conn.execute("UPDATE runs SET state='screening' WHERE id=%s", (run_id,))

    headers = token()
    response = pilot_client.put(f"/api/runs/{run_id}/screening", headers=headers, json={"paused": True})
    assert response.status_code == 200, response.text
    assert pilot_client.get("/api/runs", headers=headers).json()[0]["phase"] == "paused"
    with store.bind_workspace(workspace), store.db() as conn:
        conn.execute("UPDATE runs SET error='openai_billing' WHERE id=%s", (run_id,))

    store.allow_workspace_email("bob@example.test")
    store.provision_workspace("user_bob", "bob@example.test")
    bob = token("user_bob", "bob@example.test")
    inbox_status = "/api/runs/latest?include_onboarding=true"
    assert pilot_client.get(inbox_status, headers=headers).json()["screening_billing_blocked"]
    assert not pilot_client.get(inbox_status, headers=bob).json()["screening_billing_blocked"]
    assert pilot_client.get("/api/runs", headers=bob).json() == []
    assert pilot_client.put(f"/api/runs/{run_id}/screening", headers=bob, json={"paused": False}).status_code == 404


@pytest.mark.parametrize(("used_today", "engine"), [(2500, "openai"), (2000, "openai"), (0, "openai"), (2500, "jev")],
                         ids=["current-cap", "old-cap", "past-day", "engine-switch"])
def test_workspace_upgrade_and_worker_recovery_preserve_applicable_budget_waits(
    unmigrated_database, local_workspace, monkeypatch, profile, used_today, engine,
):
    with monkeypatch.context() as old_version:
        old_version.setattr(store, "WORKSPACE_MIGRATIONS", store.WORKSPACE_MIGRATIONS[:12])  # Through v15.
        store.migrate(provision_local=True)
        with store.db() as conn:
            run_id = insert_legacy_run(conn, "live", state="screening")
            for kind in ("workspace", "provider", "timeout"):
                posting = {**POSTING, "key": f"fixture:{kind}"}
                job_id = store.posting_id(posting)
                version = store.assessment_version(posting, profile, store.POLICY)
                conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                                VALUES (%s,%s,%s,%s,%s,%s)""",
                             (job_id, posting["title"], posting["company"], posting["url"], version, Jsonb(posting)))
                assert store.queue_assessment(conn, version, job_id, run_id,
                                              {"posting": posting, "profile": profile, "policy": store.POLICY})
            conn.execute("""
                INSERT INTO screening_usage(day,used) VALUES ((now() AT TIME ZONE 'UTC')::date-%s,%s)
            """, (0 if used_today else 1, used_today or 2000))
            conn.execute("UPDATE assessments SET error=%s WHERE job_id=%s", (
                "Daily screening limit reached. Screening resumes at 00:00 UTC.",
                store.posting_id({**POSTING, "key": "fixture:workspace"}),
            ))
            for kind, error in (
                ("provider", "Rolewatch reached its daily openai call limit. Try again after midnight UTC."),
                ("timeout", "TimeoutError: Request timed out"),
            ):
                conn.execute("""UPDATE assessments SET error=%s,retry_at=now()+interval '1 hour'
                                WHERE job_id=%s""",
                             (error, store.posting_id({**POSTING, "key": f"fixture:{kind}"})))
            existing_retries = conn.execute(
                "SELECT job_id,retry_at FROM assessments WHERE retry_at IS NOT NULL ORDER BY job_id"
            ).fetchall()

    store.migrate(provision_local=True)
    run, = TestClient(api.app).get("/api/runs").json()
    assert run["screening_budget_deferred"] == 1 + bool(used_today)
    monkeypatch.setenv("ROLEWATCH_AI_ENGINE", engine)
    worker.prepare_workspace()
    with store.db() as conn:
        if engine == "jev":
            resumed, = screening_runs.claim_assessments(conn)
            assert resumed["job_id"] == store.posting_id({**POSTING, "key": "fixture:provider"})
            assert not screening_runs.claim_assessments(conn)
            return
        assert conn.execute(
            "SELECT job_id,retry_at FROM assessments WHERE error LIKE 'Rolewatch%%' OR error LIKE 'TimeoutError%%' ORDER BY job_id"
        ).fetchall() == existing_retries
        workspace_id = store.posting_id({**POSTING, "key": "fixture:workspace"})
        if used_today == screening_runs.DAILY_SCREENING_CALLS:
            assert not screening_runs.claim_assessments(conn)
            conn.execute("UPDATE assessments SET retry_at=now() WHERE job_id=%s", (workspace_id,))
        resumed, = screening_runs.claim_assessments(conn)
        assert resumed["job_id"] == workspace_id


def test_failed_inbox_update_can_be_retried_without_saving_preferences(api_client, conn, monkeypatch):
    run_id = enqueue_run(conn, "rescreen")
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))

    def fail_preparation(*_args, **_kwargs):
        raise ValueError("simulated preparation failure")

    with monkeypatch.context() as failure:
        failure.setattr(screening_runs, "version_posting", fail_preparation)
        original = enqueue_run(conn, "search")
        profile = profile_data(conn)
        assert version_posting(conn, POSTING, profile, original)
        store.save_profile(conn, {**profile, "criteria": {"residence": "BR", "skills": ["Build systems"]}})
        record_presence(conn, "criteria-fixture", [store.posting_id(POSTING)])
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (original,))
        assert worker.work_once(None)
    failed, = [run for run in api_client.get("/api/runs").json() if run["id"] == str(run_id)]
    assert failed["phase"] == "error"

    response = api_client.post(f"/api/runs/{run_id}/retry")
    assert response.status_code == 202, response.text
    assert worker.work_once(None)
    run, = [run for run in api_client.get("/api/runs").json() if run["id"] == str(run_id)]
    assert (run["phase"], run["pending_assessments"], run["error"]) == ("screening", 1, None)


def test_cancelling_an_older_rescreen_keeps_the_previously_active_match(api_client, conn, monkeypatch):
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    criteria = {"residence": "BR", "salary_minimum": 90000, "skills": ["Build data platforms"]}
    assert api_client.put("/api/criteria", json=criteria).status_code == 200
    initial_run = enqueue_run(conn, "search")
    assert version_posting(conn, POSTING, profile_data(conn), initial_run)
    job_id = digest(POSTING["key"])[:24]
    record_presence(conn, "cancel-fixture", [job_id])
    conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"strong"}'
                    WHERE run_id=%s""", (initial_run,))
    conn.execute("UPDATE runs SET state='complete',created_at=now()-interval '1 day' WHERE id=%s", (initial_run,))

    # A search with the restored preferences reuses the older match.
    assert api_client.put("/api/criteria", json={**criteria, "salary_minimum": 150000}).status_code == 200
    assert worker.work_once(None)
    exclusion_run = conn.execute("SELECT id FROM runs WHERE kind='rescreen'").fetchone()["id"]
    conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"excluded"}' WHERE run_id=%s""", (exclusion_run,))
    screening_runs.settle_run(conn, exclusion_run)
    assert api_client.put("/api/criteria", json=criteria).status_code == 200
    assert worker.work_once(None)
    assert api_client.get(f"/api/jobs/{job_id}").json()["outcome"] == "strong"
    assert api_client.put("/api/criteria", json={**criteria, "skills": ["Design data platforms"]}).status_code == 200
    assert worker.work_once(None)
    rescreen, = [run for run in api_client.get("/api/runs").json() if run["phase"] == "screening"]
    rescreen_id = rescreen["id"]
    newer_search = enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET state='complete', created_at=now()+interval '1 second' WHERE id=%s", (newer_search,))
    latest = api_client.get("/api/runs/latest?include_onboarding=true").json()
    assert latest["latest"]["phase"] == latest["latest_search"]["phase"] == "ready"

    assert api_client.post(f"/api/runs/{rescreen_id}/cancel").status_code == 200
    screening_runs.settle_run(conn, rescreen_id, collected=True)
    assert not screening_runs.claim_assessments(conn)
    jobs = api_client.get("/api/jobs/browse?queue=review").json()["jobs"]
    assert [(job["id"], job["outcome"], job["previous_assessment"]) for job in jobs] == [(job_id, "strong", True)]
    assert latest["active_run_id"] == rescreen_id
    assert api_client.get("/api/runs/latest").json()["active_run_id"] is None
    assert version_posting(conn, POSTING, profile_data(conn), enqueue_run(conn, "search"))


@pytest.mark.parametrize(("note", "restored"), [
    pytest.param("", False, id="default-reason"),
    pytest.param("I led that work.", True, id="restored-with-note"),
])
def test_accepting_a_waiting_review_records_the_user_result(api_client, conn, profile, note, restored):
    run_id = enqueue_run(conn, "rescreen")
    assert version_posting(conn, POSTING, profile, run_id)
    screening_runs.settle_run(conn, run_id, collected=True)
    job_id = digest(POSTING["key"])[:24]
    record_presence(conn, "review-source", [job_id])
    prior = {"outcome": "needs_review", "review_question": "Did you lead this work?",
             "evidence": [{"quote": "Lead this work."}]}
    version = conn.execute("UPDATE assessments SET state='review',result=%s RETURNING version",
                           (Jsonb(prior),)).fetchone()["version"]
    path = f"/api/jobs/{job_id}"
    if restored:
        assert api_client.post(f"{path}/skip", json={"version": version}).status_code == 200
        assert store.record_absences(conn, "review-source", []) == 1
        assert api_client.post(f"{path}/restore", json={"version": version}).status_code == 200
        job, = api_client.get("/api/jobs/browse?queue=review").json()["jobs"]
        assert job["id"] == job_id and job["review_pending"]
    before = api_client.get("/api/runs/latest").json()["inbox_revision"]
    answer = {"decision": "accept", "version": version, "note": note}

    assert api_client.post(f"{path}/review", json=answer).json() == {"accepted": True}
    expected = {"outcome": "plausible", "reason": note or "User chose to accept this assessment.",
                "evidence": prior["evidence"], "reviewed_by_user": True}
    assert conn.execute("SELECT state,review,result FROM assessments").fetchone() == {
        "state": "complete", "review": {"decision": "accept", "note": note}, "result": expected,
    }
    accepted = api_client.get(path).json()
    assert not accepted["review_pending"] and accepted["review_question"] is None
    assert api_client.get("/api/runs/latest").json()["inbox_revision"] != before
    assert api_client.get("/api/runs").json()[0]["phase"] == "ready"
    assert api_client.post(f"{path}/review", json=answer).status_code == 409


@pytest.mark.parametrize("answered", [False, True])
def test_rescreen_keeps_a_previous_review_visible_without_accepting_its_answer(api_client, conn, profile, answered, monkeypatch):
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    initial = enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET state='screening' WHERE id=%s", (initial,))
    assert version_posting(conn, POSTING, profile, initial)
    job_id = digest(POSTING["key"])[:24]
    record_presence(conn, "review-source", [job_id])
    question = "Did you lead this work?"
    result = '{"outcome":"needs_review","review_question":"Did you lead this work?"}'
    original = conn.execute("UPDATE assessments SET state='review',result=%s WHERE run_id=%s RETURNING version",
                            (result, initial)).fetchone()["version"]
    conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (initial,))
    if answered:
        assert api_client.post(f"/api/jobs/{job_id}/review", json={"decision": "accept", "version": original}).status_code == 200
    assert api_client.put("/api/criteria", json={
        "residence": "BR", "salary_minimum": 95000, "skills": ["Build data platforms"],
    }).status_code == 200
    assert worker.work_once(None)
    job, = api_client.get("/api/jobs/browse?queue=review").json()["jobs"]
    assert (job["id"], job["outcome"], job["previous_assessment"]) == (
        job_id, "plausible" if answered else "needs_review", True,
    )
    detail = api_client.get(f"/api/jobs/{job_id}").json()
    assert detail["review_question"] == (None if answered else question) and not detail["review_pending"]
    assert api_client.post(f"/api/jobs/{job_id}/review", json={"decision": "accept", "version": detail["version"]}).status_code == 409
    new_question = "Which part of the work did you lead?"
    conn.execute("UPDATE assessments SET state='review',result=%s WHERE version=%s",
                 (result.replace(question, new_question), detail["version"]))
    detail = api_client.get(f"/api/jobs/{job_id}").json()
    assert detail["review_pending"] and detail["previous_assessment"]
    assert detail["review_question"] == new_question
    path = f"/api/jobs/{job_id}/review"
    answer = {"decision": "accept", "version": detail["version"]}
    store.record_absences(conn, "review-source")
    assert api_client.post(path, json=answer).status_code == 409
    record_presence(conn, "review-source", [job_id])
    assert api_client.post(path, json=answer).status_code == 200


@pytest.fixture
def job_with_profile_question(conn, profile):
    initial = enqueue_run(conn, "search")
    assert version_posting(conn, POSTING, profile, initial)
    job_id = digest(POSTING["key"])[:24]
    record_presence(conn, "review-source", [job_id])
    experience = "maintaining production APIs"
    question = {"experience": experience, "quote": "Required: maintaining production APIs.",
                "fact_id": api.resume.experience_fact_id(experience)}
    version = conn.execute("UPDATE assessments SET state='complete',result=%s WHERE run_id=%s RETURNING version",
                           (Jsonb({"outcome": "needs_review", "profile_question": question}), initial)).fetchone()["version"]
    return f"/api/jobs/{job_id}", version, question


@pytest.mark.parametrize("legacy", [False, True])
def test_stale_profile_draft_keeps_an_answer_saved_from_the_inbox(api_client, job_with_profile_question, legacy):
    detail_path, version, _ = job_with_profile_question
    draft = api_client.get("/api/profile").json()
    if legacy:
        draft.pop("revision")

    assert api_client.post(f"{detail_path}/review", json={"decision": "no", "version": version}).status_code == 200
    response = api_client.put("/api/profile", json={**draft, "languages": ["English"]})

    assert response.status_code == 200
    assert response.json()["languages"] == ["english"]
    note, = response.json()["facts"]
    assert note["text"] == "No experience with maintaining production APIs."


def test_rewriting_an_experience_note_releases_the_original_question(api_client, conn, profile, job_with_profile_question):
    detail_path, version, question = job_with_profile_question
    original = {"id": question["fact_id"], "text": f"Experience with {question['experience']}."}
    before_answer = api_client.get("/api/profile").json()
    store.save_profile(conn, {**profile, "facts": [original]})
    assert api_client.get(detail_path).json()["profile_question"] is None
    draft = api_client.get("/api/profile").json()

    response = api_client.put("/api/profile", json={**draft, "facts": [
        {**original, "text": "Designed dashboards for finance teams."},
    ]})

    assert response.status_code == 200
    note, = response.json()["facts"]
    assert note["id"] != original["id"]
    assert note["text"] == "Designed dashboards for finance teams."
    assert api_client.put("/api/profile", json={**draft, "facts": []}).status_code == 409
    assert api_client.put("/api/profile", json={**before_answer, "languages": ["English"]}).status_code == 409
    assert api_client.get("/api/profile").json()["facts"] == [note]
    assert api_client.get(detail_path).json()["profile_question"] == question
    assert api_client.post(f"{detail_path}/review", json={"decision": "no", "version": version}).status_code == 200


def test_cancelling_during_a_board_read_discards_the_late_postings(api_client, conn, monkeypatch):
    run_id = enqueue_run(conn, "search")
    add_source(conn, "Fixture", "ashby", "https://api.ashbyhq.com/posting-api/job-board/fixture")
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    monkeypatch.setattr(worker, "discovery_run", lambda _: pytest.fail("Discovery started after cancellation"))

    def collect_results(checks, collect, *, check_cancelled):
        check_cancelled()
        response = api_client.post(f"/api/runs/{run_id}/cancel")
        assert response.status_code == 200, response.text
        yield checks[0][0], 0, [POSTING], None

    monkeypatch.setattr(worker, "collect_boards", collect_results)
    assert worker.work_once(None)
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (run_id,)).fetchone()["state"] == "cancelled"
    assert conn.execute("SELECT count(*) AS total FROM jobs").fetchone()["total"] == 0


@pytest.mark.parametrize("provider_error", [False, True], ids=["result", "retry"])
def test_cancelling_during_screening_discards_the_late_result_or_retry(api_client, conn, profile, monkeypatch, provider_error):
    run_id = enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET state='screening' WHERE id=%s", (run_id,))
    assert version_posting(conn, POSTING, profile, run_id)
    record_presence(conn, "cancel-fixture", [digest(POSTING["key"])[:24]])
    task, = screening_runs.claim_assessments(conn)
    assert task["actionable"]
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))

    def invoke(*_args, **_kwargs):
        response = api_client.post(f"/api/runs/{run_id}/cancel")
        assert response.status_code == 200, response.text
        with pytest.raises(CancelledError):
            worker.screening_call_guard.get()()
        if provider_error:
            raise TimeoutError("The in-flight provider request failed")
        return {"result": {"outcome": "strong"}}

    graph = SimpleNamespace(invoke=invoke)
    worker.assess(task, graph)
    saved = conn.execute("SELECT state,result,retry_at FROM assessments WHERE version=%s", (task["version"],)).fetchone()
    assert saved == {"state": "cancelled", "result": None, "retry_at": None}
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (run_id,)).fetchone()["state"] == "cancelled"


def test_personal_import_routes_and_workspace_query_are_absent(api_client):
    paths = api_client.get("/openapi.json").json()["paths"]
    assert "/api/sources" not in paths
    assert all(
        param["name"] != "workspace"
        for methods in paths.values()
        for operation in methods.values()
        for param in operation.get("parameters", [])
    )


@pytest.fixture
def preset_jobs(conn, profile):
    from psycopg.types.json import Jsonb

    run_id = enqueue_run(conn, "live")
    locations = {"open": "Remote anywhere", "review": "Remote · Location unclear",
                 "submitted": "Remote · São Paulo / Rio de Janeiro", "skipped": "Remote · Latin America"}
    for name, status in (("open", "Not applied yet"), ("review", "Not applied yet"),
                         ("submitted", "Submitted"), ("skipped", "Decided not to apply")):
        posting = {**POSTING, "key": f"fixture:preset:{name}", "company": "Preset test",
                   "location": {"open": "US", "review": "Remote"}.get(name, "Mexico"), "workplace": "remote"}
        result = {"outcome": "plausible", "location_scope": "eligible"}
        if name == "open":
            result.update(primary_work="target", requirements_fit="met")
        if name == "submitted":
            posting["salary"] = "US$120,000 per year"
            result["work_location"] = {"arrangement": "remote", "places": ["São Paulo", "Rio de Janeiro"],
                                       "evidence": {"quote": "Remote from São Paulo or Rio de Janeiro",
                                                    "source_url": "https://example.test/remote-cities"}}
        elif name == "skipped":
            posting["salary"] = "Not disclosed"
            result["work_location"] = {"arrangement": "remote", "places": ["Latin America"]}
        elif name == "review":
            posting["location_evidence"] = "Remote"
            result["remote_evidence"] = {"quote": "Remote", "source_url": "https://example.test/remote-policy"}
        else:
            result["work_location"] = {"arrangement": "remote", "places": ["Anywhere"]}
        assert version_posting(conn, posting, profile, run_id)
        job_id = digest(posting["key"])[:24]
        record_presence(conn, "preset-fixture", [job_id])
        state = "review" if name == "review" else "complete"
        conn.execute("UPDATE assessments SET state=%s,result=%s WHERE job_id=%s",
                     (state, Jsonb(result), job_id))
        record_status(conn, job_id, status)
    return locations


def test_published_pay_uses_the_current_ad_after_a_refresh(api_client, conn, profile):
    pay = "USD 150,000 per year"
    posting = {**POSTING, "description": f"Build production systems. Salary: {pay}.", "salary": "Not disclosed"}
    run = enqueue_run(conn, "live")
    assert version_posting(conn, posting, profile, run)
    job_id = digest(posting["key"])[:24]
    record_status(conn, job_id, "Submitted")
    conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s",
                 (Jsonb({"outcome": "plausible", "published_pay_quote": pay}), job_id))

    def published():
        return api_client.get("/api/jobs/browse", params={"queue": "applications", "pay": "published"}).json()["jobs"]

    assert [job["salary"] for job in published()] == [pay]
    assert not version_posting(conn, {**posting, "description": "Build production systems. Ask about pay."}, profile, run)
    assert api_client.get(f"/api/jobs/{job_id}").json()["salary"] is None
    assert published() == []


def test_job_presets_keep_status_filters_combinable_and_skip_history_out_of_applications(api_client, conn, preset_jobs):
    def total(queue, **filters):
        metadata = api_client.get("/api/jobs/metadata", params={"queue": queue, "scope": "filtered", **filters})
        assert metadata.status_code == 200, metadata.text
        return metadata.json()["total"]

    assert total("review") == 2
    assert total("review", status="Needs review", title="AI Engineer", place="Remote · Location unclear") == 1
    assert total("review", status="Assessment unavailable") == 0
    assert total("applications") == 1
    assert total("all") == 4
    undisclosed = api_client.get("/api/jobs/browse", params={
        "queue": "skipped", "q": "Preset test", "pay": "undisclosed",
    }).json()["jobs"]
    assert [job["salary"] for job in undisclosed] == [None]
    assert api_client.get(f"/api/jobs/{undisclosed[0]['id']}").json()["salary"] is None
    published = api_client.get("/api/jobs/browse", params={"queue": "applications", "pay": "published"}).json()
    assert [job["salary"] for job in published["jobs"]] == ["US$120,000 per year"]
    assert total("review", pay="published") == 0
    assert total("review", eligibility="eligible") == 2
    assert total("review", eligibility="unknown") == 0
    applications = api_client.get("/api/jobs/metadata", params={"queue": "applications"}).json()
    assert applications["facets"]["status"] == [{"value": "Submitted", "count": 1}]
    filters = {"queue": "review", "status": "Needs review"}
    filtered = api_client.get("/api/jobs/metadata", params={**filters, "scope": "filtered"}).json()
    assert filtered.keys() == {"total", "facets"}
    assert filtered["total"] == 1
    shortlist = {"queue": "review", "shortlist": "true"}
    match, = api_client.get("/api/jobs/browse", params=shortlist).json()["jobs"]
    assert match["fit"]["requirements"] == "met"
    assert total("review", shortlist="true") == 1
    conn.execute("UPDATE assessments SET result=result || %s WHERE job_id=%s",
                 (Jsonb({"requirements_fit": "unknown"}), match["id"]))
    assert api_client.get("/api/jobs/browse", params=shortlist).json()["jobs"] == []
    assert total("review", shortlist="true") == 0
    totals = {"review": 2, "applications": 1, "screened_out": 0, "skipped": 1}
    assert api_client.get("/api/jobs/metadata", params={**filters, "scope": "queues"}).json() == {"totals": totals}
    assert api_client.get("/api/jobs/metadata", params=filters).json() == {
        "totals": totals, "facets": filtered["facets"],
    }
    assert filtered["facets"]["status"] == [
        {"value": "Needs review", "count": 1}, {"value": "Ready to review", "count": 1},
    ]
    assert filtered["facets"]["place"] == [
        {"value": "Remote · Location unclear", "count": 1}, {"value": "Remote anywhere", "count": 0},
    ]
    submitted = digest("fixture:preset:submitted")[:24]
    path = f"/api/jobs/{submitted}/application"
    stale = api_client.put(path, json={"status": "Decided not to apply", "expected_status": "Not applied yet"})
    assert stale.status_code == 409
    assert total("applications") == 1
    retry = api_client.put(path, json={"status": "Submitted", "expected_status": "Not applied yet"})
    assert retry.status_code == 200


def test_application_undo_requires_the_latest_submission_event(api_client, preset_jobs):
    job_id = digest("fixture:preset:open")[:24]
    path = f"/api/jobs/{job_id}/application"
    submit = {"status": "Submitted", "expected_status": "Not applied yet"}
    first = api_client.put(path, json=submit).json()["event_id"]
    repeated = api_client.put(path, json=submit)
    assert repeated.status_code == 200 and repeated.json()["event_id"] is None
    assert api_client.put(path, json={"status": "Not applied yet"}).status_code == 200
    latest = api_client.put(path, json=submit).json()["event_id"]
    assert latest > first

    undo = {"status": "Not applied yet", "expected_status": "Submitted"}
    assert api_client.put(path, json={**undo, "expected_event_id": first}).status_code == 409
    assert api_client.put(path, json={**undo, "expected_event_id": latest}).status_code == 200
    assert api_client.get(f"/api/jobs/{job_id}").json()["status"] == "Not applied yet"


@pytest.mark.parametrize("stage,outcome", [
    ("Recruiter screen", "Declined"),
    ("Technical interview", "Rejected"),
    ("Final interview", "Rejected"),
])
def test_closed_application_retains_its_stage_in_applications(api_client, preset_jobs, stage, outcome):
    job_id = digest("fixture:preset:submitted")[:24]
    detail_path = f"/api/jobs/{job_id}"
    path = f"{detail_path}/application"
    advance = api_client.put(path, json={"status": stage, "expected_status": "Submitted"})
    assert advance.status_code == 200
    assert api_client.get(detail_path).json()["status"] == stage

    close = api_client.put(path, json={"status": outcome, "expected_status": stage})
    assert close.status_code == 200
    detail = api_client.get(detail_path).json()
    assert (detail["status"], detail["closed_at_stage"]) == (outcome, stage)
    applications = api_client.get("/api/jobs/browse", params={"queue": "applications", "status": outcome}).json()
    card, = applications["jobs"]
    assert (card["id"], card["status"], card["closed_at_stage"]) == (job_id, outcome, stage)


def test_can_correct_a_closed_stage_without_changing_the_outcome(api_client, preset_jobs):
    job_id = digest("fixture:preset:submitted")[:24]
    detail_path = f"/api/jobs/{job_id}"
    path = f"{detail_path}/application"
    initial = api_client.put(path, json={"status": "Rejected", "closed_at_stage": None})
    assert initial.status_code == 200
    assert api_client.get(detail_path).json()["closed_at_stage"] is None

    correction = {"status": "Rejected", "closed_at_stage": "Technical interview"}
    first_event = initial.json()["event_id"]
    corrected = api_client.patch(path, json={**correction, "expected_event_id": first_event})
    assert corrected.status_code == 200 and corrected.json()["event_id"] > first_event
    assert api_client.get(detail_path).json()["closed_at_stage"] == "Technical interview"
    assert api_client.put(path, json={**correction, "expected_event_id": first_event}).status_code == 409
    assert api_client.put(path, json=correction).json()["event_id"] is None
    assert api_client.put(path, json={**correction, "status": "Submitted"}).status_code == 422


def test_stale_stage_edit_cannot_overwrite_an_import_without_events(api_client, conn, preset_jobs):
    job_id = digest("fixture:preset:open")[:24]
    detail_path = f"/api/jobs/{job_id}"
    path = f"{detail_path}/application"
    conn.execute("UPDATE jobs SET status='Rejected' WHERE id=%s", (job_id,))
    assert api_client.get(detail_path).json()["application_event_id"] is None

    edit = {"status": "Rejected", "expected_status": "Rejected", "expected_event_id": None}
    assert api_client.put(path, json={**edit, "closed_at_stage": "Technical interview"}).status_code == 200
    assert api_client.put(path, json={**edit, "closed_at_stage": "Final interview"}).status_code == 409
    assert api_client.get(detail_path).json()["closed_at_stage"] == "Technical interview"


def test_browse_and_detail_show_the_saved_work_location(api_client, preset_jobs):
    for name, location in preset_jobs.items():
        job_id = digest(f"fixture:preset:{name}")[:24]
        detail = api_client.get(f"/api/jobs/{job_id}").json()
        assert detail["location"] == location
        if name == "review":
            assert detail["location_source"] is None
        if name == "submitted":
            assert detail["location_source"] == "https://example.test/remote-cities"
        place = "Remote · Rio de Janeiro" if name == "submitted" else location
        browse = api_client.get("/api/jobs/browse", params={"place": place}).json()
        assert {job["id"]: job["location"] for job in browse["jobs"]} == {job_id: location}


def test_published_cities_preserve_the_saved_workplace_mode_and_filter_individually(api_client, conn, preset_jobs):
    from psycopg.types.json import Jsonb

    cities = ["San Francisco, United States", "New York, United States"]
    job_id = digest("fixture:preset:review")[:24]
    posting = conn.execute("""UPDATE jobs SET posting=posting || %s WHERE id=%s RETURNING url""",
                           (Jsonb({"location": "; ".join(cities)}), job_id)).fetchone()
    conn.execute("UPDATE assessments SET result=result || %s WHERE job_id=%s",
                 (Jsonb({"work_location": {"arrangement": "remote", "places": []}}), job_id))
    location = "Remote · Posted in " + " / ".join(cities)

    detail = api_client.get(f"/api/jobs/{job_id}").json()
    assert (detail["location"], detail["location_source"]) == (location, posting["url"])
    for city in cities:
        jobs = api_client.get("/api/jobs/browse", params={"queue": "review", "place": city}).json()["jobs"]
        assert [(job["id"], job["location"]) for job in jobs] == [(job_id, location)]


def test_remove_watched_board_clears_only_its_presence_and_allows_manual_rewatch(api_client, conn, profile, monkeypatch):
    board_url = "https://api.lever.co/v0/postings/fixture"
    job_url = "https://jobs.lever.co/fixture/first"
    board = add_source(conn, "Fixture", "lever", board_url)
    other = add_source(conn, "Other", "lever", "https://api.lever.co/v0/postings/other")
    run_id = enqueue_run(conn, "live")
    first = {**POSTING, "key": "fixture:removed", "url": job_url}
    second = {**POSTING, "key": "fixture:both", "url": "https://jobs.lever.co/fixture/second"}
    for posting in (first, second):
        assert version_posting(conn, posting, profile, run_id)
    first_id, second_id = (digest(posting["key"])[:24] for posting in (first, second))
    record_presence(conn, board["id"], [first_id, second_id])
    record_presence(conn, other["id"], [second_id])
    record_status(conn, first_id, "Submitted")

    assert api_client.delete(f"/api/sources/{board['id']}").json() == {"removed": True}
    screening_runs.recover_work(conn)
    assert api_client.get("/api/companies").json()["watched"] == [other]
    first_detail = api_client.get(f"/api/jobs/{first_id}").json()
    assert first_detail["status"] == "Submitted" and not first_detail["has_live_source"]
    assert first_detail["posting_status"] is None
    assert api_client.get(f"/api/jobs/{second_id}").json()["has_live_source"]

    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    checks = []

    def collect(source):
        checks.append(source["id"])
        return [first, second] if source["id"] == board["id"] else [second]

    monkeypatch.setattr(worker, "collect", collect)
    worker.source_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
    assert checks == [other["id"]]

    assert api_client.post("/api/companies/watch", json={"name": "Fixture", "url": job_url}).json() == board
    first_detail = api_client.get(f"/api/jobs/{first_id}").json()
    assert not first_detail["has_live_source"]
    worker.source_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
    assert checks == [other["id"], board["id"]]
    assert api_client.get(f"/api/jobs/{first_id}").json()["has_live_source"]


@pytest.mark.parametrize("url", ["https://jobs.lever.co/jobgether", "https://jobs.lever.co/jobgether/repost"])
def test_watch_company_rejects_jobgether_reposts(api_client, url):
    result = api_client.post("/api/companies/watch", json={"name": "Reposts", "url": url})
    assert result.status_code == 422
    assert "original employer" in result.json()["detail"]


def test_watch_company_reuses_the_keyrus_board_for_official_links(api_client):
    name = "Keyrus Brazil"
    legacy = api_client.post("/api/companies/watch", json={
        "name": name, "url": "https://keyrusbrazil.teamtailor.com/jobs",
    })
    assert legacy.status_code == 201
    for path in ("/jobs", "/jobs/123-engineer"):
        official = api_client.post("/api/companies/watch", json={"name": name, "url": f"https://jobs.keyrus.com.br{path}"})
        assert official.status_code == 201
        assert official.json() == legacy.json()


@pytest.mark.parametrize("discovered", [False, True])
def test_board_fetch_cannot_publish_after_removal(api_client, search_connections, conn, monkeypatch, discovered):
    url = "https://jobs.lever.co/fixture/first"
    board = add_source(conn, "Fixture", "lever", "https://api.lever.co/v0/postings/fixture")
    reads = []

    def collect(source):
        reads.append(source["id"])
        assert api_client.delete(f"/api/sources/{board['id']}").status_code == 200
        return [collector._normalize(source, {"id": "first", "text": "Data Engineer", "hostedUrl": url})]

    monkeypatch.setattr(discovery_leads if discovered else worker, "collect", collect)
    for _ in range(2):
        if discovered:
            run_id = verify_discovery_leads(conn, url)
            lead = conn.execute("SELECT state,job_id FROM discovery_leads WHERE run_id=%s", (run_id,)).fetchone()
            assert lead == {"state": "unverified", "job_id": None}
        else:
            run_id = enqueue_run(conn, "live")
            worker.process_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
            assert conn.execute("SELECT seen FROM runs WHERE id=%s", (run_id,)).fetchone()["seen"] == 0
    assert reads == [board["id"]]
    assert api_client.get("/api/companies").json()["watched"] == []
    assert not conn.execute("SELECT 1 FROM jobs WHERE url=%s", (url,)).fetchone()


@pytest.mark.parametrize(("application_url", "expected"), [
    ("https://example.test/posting/apply", "https://example.test/posting/apply"),
    (None, "https://example.test/posting/apply"),
    ("https://example.test/forms/saved", None),
])
def test_job_detail_returns_an_explicit_posting_url(api_client, conn, profile, application_url, expected):
    url = "https://example.test/posting/apply" if expected else application_url
    posting = {**POSTING, "url": url, "application_url": application_url, "tracker_import": expected is None}
    run_id = enqueue_run(conn, "live")
    assert version_posting(conn, posting, profile, run_id)
    row = api_client.get(f"/api/jobs/{digest(posting['key'])[:24]}").json()
    assert row["posting_url"] == expected


def test_a_board_read_failure_only_marks_the_requested_leads(search_stack, monkeypatch, conn):
    first, second = (f"https://jobs.lever.co/partial-verification/job-{index}" for index in (1, 2))
    run_id = queue_discovery_leads(conn, first, second)

    def unavailable(_):
        raise TimeoutError("Temporary connection failure")

    monkeypatch.setattr(discovery_leads, "collect", unavailable)
    discovery_leads.verify_board_leads(run_id, urls=[first])
    rows = conn.execute("SELECT url,state,failure_category FROM discovery_leads WHERE run_id=%s", (run_id,)).fetchall()
    assert {row["url"]: (row["state"], row["failure_category"]) for row in rows} == {
        first: ("board_unavailable", "temporarily_unavailable"), second: ("pending", None),
    }


@pytest.mark.parametrize("matching_copy", [False, True])
def test_a_timed_out_requisition_keeps_other_results_and_existing_presence(
        search_connections, monkeypatch, conn, matching_copy):
    first = "https://test.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1"
    second = first.replace("JR1", "JR2")
    timeout = False
    description = " ".join(f"responsibility-{index}" for index in range(30))

    def fetch(url):
        requisition = url.rsplit("_", 1)[-1]
        if timeout and requisition == "JR2":
            raise TimeoutError("posting timed out")
        title = "Engineer" if matching_copy else f"Engineer {requisition}"
        return {"jobPostingInfo": {"jobReqId": requisition, "title": title, "canApply": True,
                                   "jobDescription": description}}

    monkeypatch.setattr(workday, "fetch_json", fetch)
    initial = verify_discovery_leads(conn, second)
    job_id = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s", (initial,)).fetchone()["job_id"]
    exact = verify_discovery_leads(conn, first)
    other_id = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s", (exact,)).fetchone()["job_id"]
    assert other_id != job_id
    timeout = True
    run_id = verify_discovery_leads(conn, first, second)
    rows = conn.execute("SELECT url,state,failure_category FROM discovery_leads WHERE run_id=%s", (run_id,)).fetchall()
    assert {row["url"]: (row["state"], row["failure_category"]) for row in rows} == {
        first: ("verified", None), second: ("board_unavailable", "temporarily_unavailable"),
    }
    assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job_id,)).fetchone()["on_board"]
    assert conn.execute("SELECT url FROM jobs WHERE id=%s", (job_id,)).fetchone()["url"] == second


def test_exact_ats_absence_clears_only_the_confirmed_source(search_stack, monkeypatch, conn):
    from rolewatch.collector import _normalize

    first = "https://jobs.lever.co/presencefixture/first"
    sibling = "https://jobs.lever.co/presencefixture/sibling"
    monkeypatch.setattr(discovery_leads, "collect", lambda source: [
        _normalize(source, {"id": req, "text": title, "hostedUrl": url})
        for req, title, url in [("first", "Data Engineer", first), ("sibling", "Support Engineer", sibling)]
    ])
    initial = verify_discovery_leads(conn, first, sibling)
    job = conn.execute("SELECT job_id FROM discovery_leads WHERE run_id=%s AND url=%s", (initial, first)).fetchone()["job_id"]

    verified = verify_discovery_leads(conn, first)
    assert conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s", (verified,)).fetchone()["state"] == "verified"
    live = conn.execute("""SELECT j.url FROM job_sources s JOIN jobs j ON j.id=s.job_id
                           WHERE s.on_board""").fetchall()
    assert {row["url"] for row in live} == {first, sibling}

    record_presence(conn, "other-source", [job])

    def unavailable(_):
        raise OSError("Temporary board outage")

    monkeypatch.setattr(discovery_leads, "collect", unavailable)
    verify_discovery_leads(conn, first)
    assert all(r["on_board"] for r in conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (job,)))

    monkeypatch.setattr(discovery_leads, "collect", lambda _: [])
    removed = verify_discovery_leads(conn, first)
    assert conn.execute("SELECT state FROM discovery_leads WHERE run_id=%s", (removed,)).fetchone()["state"] == "not_listed"
    presences = conn.execute("""SELECT j.url,s.source_id,s.on_board FROM job_sources s JOIN jobs j ON j.id=s.job_id
        WHERE j.url IN (%s,%s)""", (first, sibling)).fetchall()
    assert len(presences) == 3
    assert [r["url"] for r in presences if not r["on_board"]] == [first]
    assert next(r["on_board"] for r in presences if r["source_id"] == "other-source")


def test_discovery_exposes_rate_limits_without_showing_raw_errors(search_stack, monkeypatch, conn):
    client, _ = search_stack
    web = "https://resultfixture.com/jobs/engineer"
    ats = "https://jobs.lever.co/resultfixture/removed"
    workday_url = "https://abb.wd3.myworkdayjobs.com/Careers/job/Engineer_JR1"

    def collect(source, **_):
        if source["kind"] == "workday":
            raise workday.WorkdayRateLimited(source["url"], 60, attempted=True)
        return []

    monkeypatch.setattr(discovery_leads, "get_live_pages", lambda _: {})
    monkeypatch.setattr(discovery_leads, "collect", collect)
    run_id = verify_discovery_leads(conn, web, ats, workday_url)
    result = next(row for row in client.get("/api/runs").json() if row["id"] == str(run_id))
    assert result["phase"] == "partial"
    assert result["source_failures"] == [{"name": "abb", "category": "rate_limited", "error": None}]
    assert "link_results" not in result
    rows = conn.execute("SELECT url,state FROM discovery_leads WHERE run_id=%s", (run_id,)).fetchall()
    assert {row["url"]: row["state"] for row in rows} == {
        web: "unverified", ats: "not_listed", workday_url: "board_unavailable",
    }


def test_discovery_exposes_exa_billing_without_raw_provider_errors(search_stack, monkeypatch, conn, exa_transport):
    client, _ = search_stack
    monkeypatch.setenv("EXA_API_KEY", "fixture")
    exa_transport.error = HTTPError("https://api.exa.ai/contents", 402, "Provider billing details", {}, None)
    run_id = verify_discovery_leads(conn, "https://resultfixture.com/jobs/engineer")

    run = next(row for row in client.get("/api/runs").json() if row["id"] == str(run_id))
    assert run["phase"] == "partial"
    assert run["source_failures"] == [{"name": "Exa page verification", "category": "exa_billing", "error": None}]
