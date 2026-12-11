from contextlib import nullcontext
from concurrent.futures import CancelledError
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import RateLimitError
from psycopg.types.json import Jsonb

from tests.search_fixtures import claim_test_assessments, expire_claims, process_next

from rolewatch import api, collector, screening_runs, store, worker
from rolewatch.store import add_source, digest, enqueue_run, profile_data, record_presence, record_status, version_posting

from tests.search_fixtures import POSTING


def test_matching_is_not_queued_without_model_credentials(api_client, conn, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert api_client.put("/api/criteria", json={
        "residence": "BR", "salary_minimum": 90000, "skills": ["Build production AI systems"],
    }).status_code == 200
    assert screening_runs.queue_match(conn) is None
    assert conn.execute("SELECT count(*) AS total FROM runs").fetchone()["total"] == 0


def test_matching_status_shows_screening_left_and_jobs_new_since_the_previous_visit(api_client, conn, profile):
    assert api_client.post("/api/matching/visit").status_code == 200
    run_id = enqueue_run(conn, "search")
    assert version_posting(conn, POSTING, profile, run_id)
    record_presence(conn, "status-fixture", [store.posting_id(POSTING)])
    screening_runs.save_run_step(conn, run_id, "index_match", "Index matching")
    screening_runs.settle_run(conn, run_id, collected=True)
    conn.execute("UPDATE assessments SET retry_at=now()+interval '1 hour',budget_deferred=true")

    waiting = api_client.get("/api/matching").json()
    assert waiting["checking"]["count"] == 1 and waiting["checking"]["delay"] == "limit"
    # The monthly allowance names its own reset, not an earlier wait of another kind.
    assert version_posting(conn, {**POSTING, "key": "fixture:recheck"}, profile, run_id)
    conn.execute("""UPDATE assessments SET budget_deferred=true, error=CASE WHEN job_id=%s THEN 'run_rechecks'
                    ELSE 'account_monthly' END, retry_at=now()+CASE WHEN job_id=%s THEN interval '1 hour'
                    ELSE interval '20 days' END""", (store.posting_id({**POSTING, "key": "fixture:recheck"}),) * 2)
    monthly = api_client.get("/api/matching").json()["checking"]
    assert monthly["delay"] == "monthly" and monthly["resumes_at"] > waiting["checking"]["resumes_at"]
    conn.execute("DELETE FROM assessments WHERE job_id=%s", (store.posting_id({**POSTING, "key": "fixture:recheck"}),))
    # A cancelled pass checked nothing, so the status keeps the pass before it.
    cancelled = enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET created_at=now()+interval '1 second' WHERE id=%s", (cancelled,))
    screening_runs.cancel_run(conn, cancelled)
    assert api_client.get("/api/matching").json()["latest_pass"]["total"] == 1
    assert (waiting["latest_pass"]["total"], waiting["latest_pass"]["checked"]) == (1, 0)
    screening_runs.record_run_progress(conn, run_id)
    assert api_client.get("/api/matching").json()["inbox_revision"] == waiting["inbox_revision"]

    conn.execute("UPDATE assessments SET retry_at=now()")
    assert api_client.get("/api/matching").json()["checking"]["delay"] is None
    task, = claim_test_assessments(conn)
    screening_runs.record_assessment_result(conn, task, {"outcome": "strong"})
    assert api_client.get("/api/matching").json()["inbox_revision"] != waiting["inbox_revision"]
    # The first visit has nothing to compare with. A visit after half an hour away counts what reached the inbox since.
    assert api_client.get("/api/matching").json()["new_since_visit"] == 0
    conn.execute("UPDATE rolewatch_control.workspaces SET inbox_visited_at=now()-interval '1 hour'")
    for _ in range(2):
        assert api_client.post("/api/matching/visit").status_code == 200
    status = api_client.get("/api/matching").json()
    assert (status["new_since_visit"], status["checking"]["count"]) == (1, 0)
    assert (status["latest_pass"]["checked"], status["latest_pass"]["matches"]) == (1, 1)
    # A newer pass still checking keeps the time of the last one that finished.
    newer = enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET created_at=now()+interval '2 seconds' WHERE id=%s", (newer,))
    later = api_client.get("/api/matching").json()
    assert later["latest_pass"]["finished_at"] is None and later["updated_at"] == status["updated_at"] is not None


def test_screen_outs_name_the_setting_behind_most_of_the_checked_jobs(api_client, conn, profile):
    nothing = {"ever_matched": False, "checked": 0, "criterion": None, "screened_out": 0}
    assert api_client.get("/api/matching/screen-outs").json() == nothing
    run_id = enqueue_run(conn, "search")
    outcomes = {"a": "authorized", "b": "authorized", "c": "salary_minimum", "d": None}
    postings = {name: {**POSTING, "key": f"fixture:{name}"} for name in outcomes}
    for posting in postings.values():
        assert version_posting(conn, posting, profile, run_id)
    record_presence(conn, "screen-outs", [store.posting_id(posting) for posting in postings.values()])
    screening_runs.settle_run(conn, run_id, collected=True)
    for task in claim_test_assessments(conn):
        criterion = outcomes[next(name for name, posting in postings.items() if store.posting_id(posting) == task["job_id"])]
        screening_runs.record_assessment_result(conn, task, {"outcome": "excluded", "screening_criterion": criterion}
                                                if criterion else {"outcome": "strong"})
    assert api_client.get("/api/matching/screen-outs").json() == {
        "ever_matched": True, "checked": 4, "criterion": "authorized", "screened_out": 2}


def test_cancelling_an_empty_queued_run_is_repeatable_and_prevents_claims(conn):
    run_id = enqueue_run(conn, "search")
    for _ in range(2):
        screening_runs.cancel_run(conn, run_id)
    expire_claims(conn)
    assert screening_runs.claim_run(conn, uuid4()) is None
    assert conn.execute("SELECT state,finished_at IS NOT NULL AS finished FROM runs").fetchone() == {
        "state": "cancelled", "finished": True,
    }


def test_a_refresh_closes_a_paused_run_with_no_remaining_assessments(conn):
    run_id = enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET state='paused' WHERE id=%s", (run_id,))
    screening_runs.save_run_step(conn, run_id, "board", "Board")

    screening_runs.resume_waiting_screening(conn)

    assert conn.execute("SELECT state,finished_at IS NOT NULL AS finished FROM runs").fetchone() == {
        "state": "complete", "finished": True,
    }
    with pytest.raises(screening_runs.RunControlError):
        screening_runs.cancel_run(conn, run_id)


def test_screening_preserves_pending_work_through_openai_billing_and_resumes_at_a_refresh(api_client, conn, profile):
    run_id = enqueue_run(conn, "live")
    assert version_posting(conn, POSTING, profile, run_id)
    screening_runs.settle_run(conn, run_id, collected=True)
    task, = claim_test_assessments(conn)
    response = httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    message = "You have no credits remaining. Add credits to continue using the API."
    error = RateLimitError(f"Error code: 429 - {message}", response=response, body={"message": message})
    screening_runs.record_assessment_failure(conn, task, error)

    assert conn.execute("SELECT state FROM runs").fetchone()["state"] == "paused"
    assert api_client.get("/api/matching").json()["checking"] == {"count": 1, "delay": "billing", "resumes_at": None}
    expire_claims(conn)
    assert claim_test_assessments(conn) == []
    screening_runs.resume_waiting_screening(conn)
    resumed, = claim_test_assessments(conn)
    assert resumed["version"] == task["version"] and resumed["attempt"] == task["attempt"]
    assert api_client.get("/api/matching").json()["checking"]["delay"] is None


def test_billing_status_stays_in_its_workspace(pilot_client, token):
    store.allow_workspace_email("alice@example.test")
    workspace, _ = store.provision_workspace("user_alice", "alice@example.test")
    with store.bind_workspace(workspace), store.db() as conn:
        run_id = enqueue_run(conn, "search")
        conn.execute("UPDATE runs SET state='paused',error='openai_billing' WHERE id=%s", (run_id,))

    store.allow_workspace_email("bob@example.test")
    store.provision_workspace("user_bob", "bob@example.test")
    alice, bob = token(), token("user_bob", "bob@example.test")
    assert pilot_client.get("/api/matching", headers=alice).json()["checking"]["delay"] == "billing"
    assert pilot_client.get("/api/matching", headers=bob).json()["checking"]["delay"] is None


@pytest.mark.parametrize("used_today", [2500, 2000, 0], ids=["current-cap", "old-cap", "past-day"])
def test_worker_recovery_preserves_applicable_budget_waits(workspace_database, profile, used_today):
    with store.db() as conn:
        run_id = enqueue_run(conn, "live")
        conn.execute("UPDATE runs SET state='screening' WHERE id=%s", (run_id,))
        for kind, error, deferred in (
            ("workspace", "account_screening", bool(used_today)),
            ("provider", "shared_openai", True),
            ("timeout", "TimeoutError: Request timed out", False),
        ):
            posting = {**POSTING, "key": f"fixture:{kind}"}
            assert store.version_posting(conn, posting, profile, run_id)
            retry = kind != "workspace" or used_today
            conn.execute("""UPDATE assessments SET error=%s,budget_deferred=%s,
                retry_at=CASE WHEN %s THEN now()+interval '1 hour' END WHERE job_id=%s""",
                (error, deferred, bool(retry), store.posting_id(posting)))
        conn.execute("""
            INSERT INTO screening_usage(day,used) VALUES ((now() AT TIME ZONE 'UTC')::date-%s,%s)
        """, (0 if used_today else 1, used_today or 2000))
        existing_retries = conn.execute(
            "SELECT job_id,retry_at FROM assessments WHERE error IN ('shared_openai','TimeoutError: Request timed out')"
            " ORDER BY job_id"
        ).fetchall()

    checking = TestClient(api.app).get("/api/matching").json()["checking"]
    # A check from a past day can run again at once, so it does not wait on a limit.
    assert checking["delay"] == ("limit" if used_today else None) and checking["count"] == 3
    worker.maintenance_tick()
    with store.db() as conn:
        assert conn.execute(
            "SELECT job_id,retry_at FROM assessments WHERE error IN ('shared_openai','TimeoutError: Request timed out')"
            " ORDER BY job_id"
        ).fetchall() == existing_retries
        job_id = store.posting_id({**POSTING, "key": "fixture:workspace"})
        if used_today == screening_runs.DAILY_SCREENING_CALLS:
            assert not claim_test_assessments(conn)
            conn.execute("UPDATE assessments SET retry_at=now() WHERE job_id=%s", (job_id,))
        resumed, = claim_test_assessments(conn)
        assert resumed["job_id"] == job_id


def test_a_refresh_retries_a_failed_preferences_update(api_client, conn, monkeypatch):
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
        assert process_next(None)
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (run_id,)).fetchone()["state"] == "error"
    # A narrower rescreen that finished later, as for an answered question, does not stand in for the failed update.
    answered = enqueue_run(conn, "rescreen")
    conn.execute("UPDATE runs SET state='complete',created_at=now()+interval '1 second' WHERE id=%s", (answered,))

    screening_runs.resume_waiting_screening(conn)
    assert process_next(None)
    assert conn.execute("SELECT state,error FROM runs WHERE id=%s", (run_id,)).fetchone() == {
        "state": "screening", "error": None,
    }
    assert conn.execute("SELECT count(*) AS total FROM assessments WHERE run_id=%s AND state='queued'",
                        (run_id,)).fetchone()["total"] == 1


def test_cancelling_an_older_rescreen_keeps_the_previous_result(saves_queue_no_search, api_client, conn, monkeypatch):
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    criteria = {"residence": "BR", "salary_minimum": 90000, "skills": ["Build data platforms"]}
    assert api_client.put("/api/criteria", json=criteria).status_code == 200
    initial_run = enqueue_run(conn, "search")
    assert version_posting(conn, POSTING, profile_data(conn), initial_run)
    job_id = digest(POSTING["key"])[:24]
    record_presence(conn, "cancel-fixture", [job_id])
    outcome = "strong"
    conn.execute("UPDATE assessments SET state='complete',result=%s WHERE run_id=%s",
                 (Jsonb({"outcome": outcome}), initial_run))
    conn.execute("UPDATE runs SET state='complete',created_at=now()-interval '1 day' WHERE id=%s", (initial_run,))

    # A search with the restored preferences reuses the older match.
    assert api_client.put("/api/criteria", json={**criteria, "salary_minimum": 150000}).status_code == 200
    assert process_next(None)
    exclusion_run = conn.execute("SELECT id FROM runs WHERE kind='rescreen'").fetchone()["id"]
    conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"excluded"}' WHERE run_id=%s""", (exclusion_run,))
    screening_runs.settle_run(conn, exclusion_run)
    assert api_client.put("/api/criteria", json=criteria).status_code == 200
    assert process_next(None)
    assert api_client.get(f"/api/jobs/{job_id}").json()["outcome"] == outcome
    assert api_client.put("/api/criteria", json={**criteria, "skills": ["Design data platforms"]}).status_code == 200
    assert process_next(None)
    rescreen_id = conn.execute("SELECT id FROM runs WHERE kind='rescreen' AND state='screening'").fetchone()["id"]
    newer_search = enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET state='complete', created_at=now()+interval '1 second' WHERE id=%s", (newer_search,))

    screening_runs.cancel_run(conn, rescreen_id)
    screening_runs.settle_run(conn, rescreen_id, collected=True)
    assert not claim_test_assessments(conn)
    jobs = api_client.get("/api/jobs/browse?queue=review").json()["jobs"]
    assert [(job["id"], job["outcome"], job["previous_assessment"]) for job in jobs] == [(job_id, outcome, True)]
    assert api_client.get("/api/matching").json()["checking"]["count"] == 0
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
    before = api_client.get("/api/matching").json()["inbox_revision"]
    answer = {"decision": "accept", "version": version, "note": note}

    assert api_client.post(f"{path}/review", json=answer).json() == {"accepted": True}
    expected = {"outcome": "plausible", "reason": note or "User chose to accept this assessment.",
                "evidence": prior["evidence"], "reviewed_by_user": True}
    assert conn.execute("SELECT state,review,result FROM assessments").fetchone() == {
        "state": "complete", "review": {"decision": "accept", "note": note}, "result": expected,
    }
    accepted = api_client.get(path).json()
    assert not accepted["review_pending"] and accepted["review_question"] is None
    assert api_client.get("/api/matching").json()["inbox_revision"] != before
    assert conn.execute("SELECT state FROM runs").fetchone()["state"] == "complete"
    assert api_client.post(f"{path}/review", json=answer).status_code == 409


@pytest.mark.parametrize("answered", [False, True])
def test_rescreen_keeps_a_previous_review_visible_without_accepting_its_answer(saves_queue_no_search, api_client, conn, profile, answered, monkeypatch):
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
    assert process_next(None)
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


def test_cancelling_during_a_board_read_discards_the_late_postings(conn, monkeypatch, search_connections):
    run_id = enqueue_run(conn, "search")
    add_source(conn, "Fixture", "ashby", "https://api.ashbyhq.com/posting-api/job-board/fixture")
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    monkeypatch.setattr(worker.index_cascade, "live_run", lambda *_: pytest.fail("Matching started after cancellation"))

    def collect_results(checks, collect, *, check_cancelled):
        check_cancelled()
        screening_runs.cancel_run(conn, run_id)
        yield checks[0][0], 0, [POSTING], None

    monkeypatch.setattr(worker, "collect_boards", collect_results)
    assert process_next(None)
    assert conn.execute("SELECT state FROM runs WHERE id=%s", (run_id,)).fetchone()["state"] == "cancelled"
    assert conn.execute("SELECT count(*) AS total FROM jobs").fetchone()["total"] == 0


@pytest.mark.parametrize("provider_error", [False, True], ids=["result", "retry"])
def test_cancelling_during_screening_discards_the_late_result_or_retry(conn, profile, monkeypatch, provider_error):
    run_id = enqueue_run(conn, "search")
    conn.execute("UPDATE runs SET state='screening' WHERE id=%s", (run_id,))
    assert version_posting(conn, POSTING, profile, run_id)
    record_presence(conn, "cancel-fixture", [digest(POSTING["key"])[:24]])
    task, = claim_test_assessments(conn)
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))

    def invoke(*_args, **_kwargs):
        screening_runs.cancel_run(conn, run_id)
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


def test_job_presets_keep_status_filters_combinable_and_skip_history_out_of_applications(api_client, preset_jobs):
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
    applications = api_client.get("/api/jobs/metadata", params={"queue": "applications", "scope": "filtered"}).json()
    assert applications["facets"]["status"] == [{"value": "Submitted", "count": 1}]
    filters = {"queue": "review", "status": "Needs review"}
    filtered = api_client.get("/api/jobs/metadata", params={**filters, "scope": "filtered"}).json()
    assert filtered.keys() == {"total", "facets"}
    assert filtered["total"] == 1
    totals = {"review": 2, "applications": 1, "screened_out": 0, "skipped": 1}
    assert api_client.get("/api/jobs/metadata", params={**filters, "scope": "queues"}).json() == {
        "totals": totals, "inbox_revision": "0",
    }
    assert filtered["facets"]["status"] == [
        {"value": "Needs review", "count": 1}, {"value": "Ready to review", "count": 1},
    ]
    assert filtered["facets"]["place"] == [
        {"value": "Remote · Location unclear", "count": 1}, {"value": "Remote anywhere", "count": 0},
    ]
    submitted = digest("fixture:preset:submitted")[:24]
    path = f"/api/jobs/{submitted}/application"
    stale = api_client.patch(path, json={"status": "Decided not to apply", "expected_status": "Not applied yet"})
    assert stale.status_code == 409
    assert total("applications") == 1
    retry = api_client.patch(path, json={"status": "Submitted", "expected_status": "Not applied yet"})
    assert retry.status_code == 200


def test_application_undo_requires_the_latest_submission_event(api_client, preset_jobs):
    job_id = digest("fixture:preset:open")[:24]
    path = f"/api/jobs/{job_id}/application"
    click = f"/api/jobs/{job_id}/posting-click"
    submit = {"status": "Submitted", "expected_status": "Not applied yet"}
    first = api_client.patch(path, json=submit).json()["event_id"]
    repeated = api_client.patch(path, json=submit)
    assert repeated.status_code == 200 and repeated.json()["event_id"] is None
    assert api_client.patch(path, json={"status": "Not applied yet"}).status_code == 200
    assert api_client.patch(click, json={"action": "open"}).status_code == 200
    latest = api_client.patch(path, json=submit).json()["event_id"]
    assert latest > first
    assert api_client.patch(click, json={"action": "open"}).status_code == 404

    undo = {"status": "Not applied yet", "expected_status": "Submitted"}
    assert api_client.patch(path, json={**undo, "expected_event_id": first}).status_code == 409
    assert api_client.patch(path, json={**undo, "expected_event_id": latest}).status_code == 200
    detail = api_client.get(f"/api/jobs/{job_id}").json()
    assert detail["status"] == "Not applied yet"
    assert detail["posting_clicked_at"] is None


@pytest.mark.parametrize("stage,outcome", [
    ("Recruiter screen", "Declined"),
    ("Technical interview", "Rejected"),
    ("Final interview", "Rejected"),
])
def test_closed_application_retains_its_stage_in_applications(api_client, preset_jobs, stage, outcome):
    job_id = digest("fixture:preset:submitted")[:24]
    detail_path = f"/api/jobs/{job_id}"
    path = f"{detail_path}/application"
    advance = api_client.patch(path, json={"status": stage, "expected_status": "Submitted"})
    assert advance.status_code == 200
    assert api_client.get(detail_path).json()["status"] == stage

    close = api_client.patch(path, json={"status": outcome, "expected_status": stage})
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
    initial = api_client.patch(path, json={"status": "Rejected", "closed_at_stage": None})
    assert initial.status_code == 200
    assert api_client.get(detail_path).json()["closed_at_stage"] is None

    correction = {"status": "Rejected", "closed_at_stage": "Technical interview"}
    first_event = initial.json()["event_id"]
    corrected = api_client.patch(path, json={**correction, "expected_event_id": first_event})
    assert corrected.status_code == 200 and corrected.json()["event_id"] > first_event
    assert api_client.get(detail_path).json()["closed_at_stage"] == "Technical interview"
    assert api_client.patch(path, json={**correction, "expected_event_id": first_event}).status_code == 409
    assert api_client.patch(path, json=correction).json()["event_id"] is None
    assert api_client.patch(path, json={**correction, "status": "Submitted"}).status_code == 422


def test_stale_stage_edit_cannot_overwrite_an_import_without_events(api_client, conn, preset_jobs):
    job_id = digest("fixture:preset:open")[:24]
    detail_path = f"/api/jobs/{job_id}"
    path = f"{detail_path}/application"
    conn.execute("UPDATE jobs SET status='Rejected' WHERE id=%s", (job_id,))
    assert api_client.get(detail_path).json()["application_event_id"] is None

    edit = {"status": "Rejected", "expected_status": "Rejected", "expected_event_id": None}
    assert api_client.patch(path, json={**edit, "closed_at_stage": "Technical interview"}).status_code == 200
    assert api_client.patch(path, json={**edit, "closed_at_stage": "Final interview"}).status_code == 409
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


def test_browse_and_detail_do_not_restore_a_discarded_board_location(api_client, conn, preset_jobs):
    job_id = digest("fixture:preset:review")[:24]
    conn.execute("UPDATE jobs SET posting=posting || %s WHERE id=%s",
                 (Jsonb({"location": "Remote, Brazil"}), job_id))
    conn.execute("UPDATE assessments SET result=result || %s WHERE job_id=%s",
                 (Jsonb({"location_scope": "unknown", "work_location": None}), job_id))

    detail = api_client.get(f"/api/jobs/{job_id}").json()
    assert (detail["location"], detail["location_source"], detail["location_evidence"]) == (
        "Location unclear", None, None)
    browse = api_client.get("/api/jobs/browse", params={"place": "Location unclear"}).json()
    assert {job["id"]: job["location"] for job in browse["jobs"]} == {job_id: "Location unclear"}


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

    uncover = {"name": "Fixture", "covered": False}
    assert api_client.put("/api/companies/cover", json=uncover).json() == uncover
    expire_claims(conn)
    assert [company["name"] for company in api_client.get("/api/companies").json()["cover"]] == [other["name"]]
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

    assert api_client.put("/api/companies/cover", json={"name": "Fixture", "url": job_url, "covered": True}).status_code == 200
    assert conn.execute("SELECT id FROM sources WHERE watched AND name='Fixture'").fetchone() == {"id": board["id"]}
    first_detail = api_client.get(f"/api/jobs/{first_id}").json()
    assert not first_detail["has_live_source"]
    worker.source_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
    assert checks == [other["id"], board["id"]]
    assert api_client.get(f"/api/jobs/{first_id}").json()["has_live_source"]


@pytest.mark.parametrize("url", ["https://jobs.lever.co/jobgether", "https://jobs.lever.co/jobgether/repost"])
def test_cover_company_rejects_jobgether_reposts(api_client, url):
    result = api_client.put("/api/companies/cover", json={"name": "Reposts", "url": url, "covered": True})
    assert result.status_code == 422
    assert "original employer" in result.json()["detail"]


def test_cover_company_reuses_the_keyrus_board_for_official_links(api_client, conn):
    name = "Keyrus Brazil"
    watched = "SELECT id,kind,url FROM sources WHERE watched"
    legacy = api_client.put("/api/companies/cover", json={
        "name": name, "url": "https://keyrusbrazil.teamtailor.com/jobs", "covered": True,
    })
    assert legacy.status_code == 200
    board = conn.execute(watched).fetchall()
    for path in ("/jobs", "/jobs/123-engineer"):
        official = api_client.put("/api/companies/cover",
                                  json={"name": name, "url": f"https://jobs.keyrus.com.br{path}", "covered": True})
        assert official.status_code == 200
        assert conn.execute(watched).fetchall() == board


def test_board_fetch_cannot_publish_after_removal(api_client, search_connections, conn, monkeypatch):
    url = "https://jobs.lever.co/fixture/first"
    board = add_source(conn, "Fixture", "lever", "https://api.lever.co/v0/postings/fixture")
    reads = []

    def collect(source):
        reads.append(source["id"])
        assert api_client.put("/api/companies/cover", json={"name": "Fixture", "covered": False}).status_code == 200
        return [collector._normalize(source, {"id": "first", "text": "Data Engineer", "hostedUrl": url})]

    monkeypatch.setattr(worker, "collect", collect)
    for _ in range(2):
        run_id = enqueue_run(conn, "live")
        worker.source_run(conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone())
        assert conn.execute("SELECT seen FROM runs WHERE id=%s", (run_id,)).fetchone()["seen"] == 0
    assert reads == [board["id"]]
    assert api_client.get("/api/companies").json()["cover"] == []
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
