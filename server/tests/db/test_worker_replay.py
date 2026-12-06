import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient
from psycopg import OperationalError
from psycopg.types.json import Jsonb

from rolewatch import screening_runs
from rolewatch import api, discovery, discovery_leads, exa_client, graph, jev, store, worker
from rolewatch.paid_usage import PaidUsageLimit
from tests.screening_cases import DEMO_PROFILE, screening_postings


def disconnect_worker_ownership():
    with store.db() as observer:
        stopped, = observer.execute("""SELECT pg_terminate_backend(pid, 5000) AS terminated FROM pg_locks
            WHERE locktype='advisory' AND granted AND classid=0 AND objid=%s
            AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
            """, (store.WORKER_OWNERSHIP_LOCK,)).fetchall()
        assert stopped["terminated"]


def test_local_worker_rejects_stale_claim_and_reacquires_ownership(disposable_database, monkeypatch, capsys):
    def check_queued(_delay):
        run, = client.get("/api/runs").json()
        assert (run["id"], run["phase"]) == (run_id, "queued")

    backoff = Mock(side_effect=check_queued)
    work_once = worker.work_once

    def disconnect_before_claim(pool):
        with store.db() as observer:
            assert not observer.execute("SELECT pg_try_advisory_lock(%s) AS acquired",
                                        (store.WORKER_OWNERSHIP_LOCK,)).fetchone()["acquired"]
        if not backoff.called:
            disconnect_worker_ownership()
        assert work_once(pool)
        raise KeyboardInterrupt

    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.setattr(discovery, "hacker_news", lambda _: ([], 0, []))
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=monotonic, sleep=backoff))
    monkeypatch.setattr(worker, "work_once", disconnect_before_claim)
    with TestClient(api.app) as client:
        with store.db() as conn:
            store.save_profile(conn, DEMO_PROFILE)
        response = client.post("/api/runs", json={"kind": "search"})
        assert response.status_code == 202
        run_id = response.json()["id"]

        with pytest.raises(KeyboardInterrupt):
            worker.main()

        backoff.assert_called_once_with(5)
        failure, = [entry for entry in map(json.loads, capsys.readouterr().out.splitlines())
                    if entry["message"] == "worker_pass_failed"]
        assert (failure["level"], failure["reason"]) == ("error", "worker_ownership_lost")
        run, = client.get("/api/runs").json()
        assert (run["id"], run["phase"]) == (run_id, "ready")


def test_hosted_worker_handoff_preserves_completed_run(disposable_database, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    monkeypatch.setenv("ROLEWATCH_INVITE_ONLY", "true")
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.setattr(worker, "discovery_run", lambda _: None)
    collect = Mock(side_effect=AssertionError("A completed board should not be fetched again"))
    turns = Mock(wraps=worker.workspace_turn)
    monkeypatch.setattr(worker, "collect", collect)
    monkeypatch.setattr(worker, "workspace_turn", turns)
    old_lock = -43
    monkeypatch.setattr(store, "randbits", Mock(side_effect=[-1 - old_lock, 43]))
    store.allow_workspace_email("worker-replay@example.test")
    workspace, _ = store.provision_workspace("user_worker_replay", "worker-replay@example.test")
    with store.bind_workspace(workspace), store.db() as conn:
        source = store.add_source(conn, "Example", "lever", "https://api.lever.co/v0/postings/example")
        receipts = [{"id": source["id"], "state": "ok", "seen": 0, "error": None}]
        run_id = store.enqueue_run(conn, "search")
        conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb(receipts), run_id))
    collecting, finish_collection = Event(), Event()
    process_run = worker.process_run
    reads = []

    def interrupt_first_collection(run):
        assert run["id"] == run_id
        if collecting.is_set():
            return process_run(run)
        for _ in range(10):
            with store.db() as conn:
                reads.append(conn.execute("SELECT current_schema() AS schema, pg_backend_pid() AS pid").fetchone())
        collecting.set()
        assert finish_collection.wait(10)
        raise RuntimeError("Synthetic provider failure")

    monkeypatch.setattr(worker, "process_run", interrupt_first_collection)
    with ThreadPoolExecutor(max_workers=2) as launcher:
        original = launcher.submit(worker.main)
        try:
            assert collecting.wait(10)
            disconnect_worker_ownership()
            with store.worker_ownership():
                replacement = worker.PilotDispatcher(launcher, launcher)
                turn, = replacement.dispatch(monotonic())
                assert turn.result(timeout=10)
                with store.db() as probe:
                    # Another probe of the old key is still open when the stale turn tries to write.
                    probe.execute("SELECT pg_advisory_xact_lock_shared(%s)", (old_lock,))
                    finish_collection.set()
                    with pytest.raises(OperationalError):
                        original.result(timeout=10)
        finally:
            finish_collection.set()
    with store.bind_workspace(workspace), store.db() as conn:
        run = conn.execute("SELECT state,sources FROM runs WHERE id=%s", (run_id,)).fetchone()
        assert run == {"state": "complete", "sources": receipts}
    assert turns.call_count == 2
    collect.assert_not_called()
    assert {row["schema"] for row in reads} == {f"rw_{workspace.hex}"}
    assert len({row["pid"] for row in reads}) < len(reads)


def test_worker_handoff_waits_for_open_database_work(disposable_database):
    connected, finish_operation = Event(), Event()

    def run_original():
        with store.worker_ownership(), store.db():
            connected.set()
            assert finish_operation.wait(10)

    def acquire_replacement():
        with store.worker_ownership():
            pass

    with ThreadPoolExecutor(max_workers=2) as pool:
        original = pool.submit(run_original)
        try:
            assert connected.wait(10)
            disconnect_worker_ownership()
            replacement = pool.submit(acquire_replacement)
            with store.db() as observer:
                deadline = monotonic() + 5
                while not observer.execute("""SELECT 1 FROM pg_locks
                    WHERE locktype='advisory' AND NOT granted AND classid=0 AND objid=%s
                    AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
                    """, (store.WORKER_HANDOFF_LOCK,)).fetchone():
                    assert not replacement.done(), "Replacement started while the previous operation was open"
                    assert monotonic() < deadline, "Replacement did not reach the handoff lock"
                    sleep(0.01)
        finally:
            finish_operation.set()
        original.result(timeout=10)
        replacement.result(timeout=10)


@contextmanager
def screening_replay(monkeypatch, postings, *, headers=None, engine="openai"):
    def evaluate(state):
        card = graph.result("strong", "The role matches the search brief.")
        return {"assessment": card, "eligibility": {
            "work_options": [],
            "employer": {"country": None, "quote": None, "source": None},
        }}

    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.setenv("ROLEWATCH_AI_ENGINE", engine)
    if engine == "jev":
        monkeypatch.setattr(jev, "title_choices", lambda *_: {})
        monkeypatch.setattr(jev, "assess_posting", lambda *_: {"result": graph.result("needs_review", "Fixture")})
    monkeypatch.setattr(graph, "evaluate", evaluate)
    monkeypatch.setattr(worker, "collect", lambda _: postings)
    monkeypatch.setattr(worker, "discovery_run", lambda _: None)
    monkeypatch.setattr(worker, "triage_titles", lambda *_: set())
    with TestClient(api.app, headers=headers) as client, ThreadPoolExecutor(max_workers=1) as pool:
        with store.db() as conn:
            store.save_profile(conn, DEMO_PROFILE)
            store.add_source(conn, "Example", "lever", "https://api.lever.co/v0/postings/example")
        worker.prepare_workspace(hosted=headers is not None)
        yield client, pool


def test_admin_allowance_releases_saved_screening_without_releasing_provider_hold(disposable_database, monkeypatch, token):
    monkeypatch.setenv("ROLEWATCH_ADMIN_SUBJECT", "user_alice")
    monkeypatch.delenv("ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT", raising=False)
    store.allow_workspace_email("alice@example.test")
    workspace, _ = store.provision_workspace("user_alice", "alice@example.test")
    postings = [job for job in screening_postings() if job["key"] in ("agent", "data")]
    with (store.bind_workspace(workspace),
          screening_replay(monkeypatch, postings, headers=token()) as (client, pool)):
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        assert worker.work_once(pool)
        with store.db() as conn:
            day = conn.execute(f"SELECT {store.SCREENING_DAY} AS day").fetchone()["day"]
            conn.execute("INSERT INTO screening_usage(day,used) VALUES (%s,2499)", (day,))
        provider_limit = PaidUsageLimit("Shared OpenAI allowance used", day, reason="shared_openai")
        reset_at = provider_limit.retry_at
        provider_limit.retry_at += timedelta(minutes=5)
        invoke = Mock(side_effect=[provider_limit, {"raw": None}, {"raw": None}])
        evaluate = graph.evaluate

        def screen(state):
            graph.invoke_screening(graph.ModelAssessment, "", {})
            return evaluate(state)

        monkeypatch.setattr(graph, "structured_model", lambda *_, **__: None)
        monkeypatch.setattr(graph, "invoke_openai", invoke)
        monkeypatch.setattr(graph, "evaluate", screen)

        assert worker.work_once(pool)
        assert not worker.work_once(pool)
        run, = client.get("/api/runs").json()
        assert (run["phase"], run["screening_budget_deferred"]) == ("screening", 2)
        assert run["screening_daily_call_limit"] == 2500
        assert set(run["screening_budget_reasons"]) == {"account_screening", "shared_openai"}
        assert datetime.fromisoformat(run["screening_resumes_at"]) == reset_at
        with store.db() as conn:
            assert conn.execute("SELECT retry_at,attempts FROM assessments ORDER BY retry_at").fetchall() == [
                {"retry_at": reset_at, "attempts": 0},
                {"retry_at": provider_limit.retry_at, "attempts": 0},
            ]

        monkeypatch.setenv("ROLEWATCH_ADMIN_SCREENING_DAILY_CALL_LIMIT", "10000")
        worker.prepare_workspace(hosted=True)
        assert worker.work_once(pool)
        run, = client.get("/api/runs").json()
        assert run["screening_daily_call_limit"] == 10_000
        assert run["screening_budget_deferred"] == 1
        assert run["screening_budget_reasons"] == ["shared_openai"]
        assert run["screening_resumes_at"] == provider_limit.retry_at.isoformat()

        with store.db() as conn:
            assert conn.execute("SELECT used FROM screening_usage WHERE day=%s", (day,)).fetchone()["used"] == 2501
            conn.execute("UPDATE screening_usage SET day=day-1")
            conn.execute("UPDATE assessments SET retry_at=now() WHERE retry_at=%s", (provider_limit.retry_at,))
        assert worker.work_once(pool)
        run, = client.get("/api/runs").json()
        assert (run["screening_budget_deferred"], run["screening_budget_reasons"], run["screening_resumes_at"]) == (0, [], None)
        assert run["phase"] == "ready"
        with store.db() as conn:
            assert not conn.execute("SELECT 1 FROM assessments WHERE budget_deferred OR retry_at IS NOT NULL").fetchone()
        assert invoke.call_count == 3


def test_search_limits_rechecks_without_delaying_new_postings(disposable_database, monkeypatch):
    sample = next(job for job in screening_postings() if job["key"] == "agent")
    postings = [{**sample, "key": str(i), "url": f"{sample['url']}/{i}"} for i in range(6)]
    with screening_replay(monkeypatch, postings) as (client, pool):
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        while worker.work_once(pool):
            pass
        postings[:] = [{**job, "description": job["description"] + " Duties have changed."} for job in postings]
        postings.append(sample)
        evaluate = graph.evaluate
        screened = []

        def screen(state):
            graph.screening_call_guard.get()()
            screened.append(state["input"]["posting"]["key"])
            return evaluate(state)

        monkeypatch.setattr(graph, "evaluate", screen)
        monkeypatch.setattr(screening_runs, "DAILY_RUN_RECHECK_CALLS", 1)
        run_id = client.post("/api/runs", json={"kind": "search"}).json()["id"]
        assert worker.work_once(pool)
        assert worker.work_once(pool)
        assert screened == [sample["key"]]

        with store.db() as conn:
            last = conn.execute("""SELECT job_id FROM assessments WHERE run_id=%s AND state='queued'
                                   ORDER BY version DESC LIMIT 1""", (run_id,)).fetchone()["job_id"]
        assert client.patch(f"/api/jobs/{last}/application", json={"status": "Submitted"}).status_code == 200

        assert worker.work_once(pool)
        assert worker.work_once(pool)  # Discard the now-submitted job's obsolete recheck.
        assert not worker.work_once(pool)  # Even the rechecks outside the claimed batch were deferred.
        assert len(screened) == 2
        run = next(row for row in client.get("/api/runs").json() if row["id"] == run_id)
        assert run["screening_budget_deferred"] == 4 and run["screening_budget_reasons"] == ["run_rechecks"]
        assert not client.get("/api/runs/latest?include_onboarding=true").json()["search_running"]

        next_run = client.post("/api/runs", json={"kind": "search"}).json()
        assert next_run["id"] != run_id
        assert worker.work_once(pool)
        with store.db() as conn:
            conn.execute("UPDATE runs SET recheck_usage_day=recheck_usage_day-1 WHERE id=%s", (run_id,))
            conn.execute("UPDATE assessments SET retry_at=now() WHERE run_id=%s AND state='queued'", (run_id,))
        assert client.post("/api/runs", json={"kind": "search"}).json()["id"] == run_id
        assert worker.work_once(pool)
        assert len(screened) == 3


def test_interrupted_followup_restarts_the_assessment(disposable_database, monkeypatch):
    posting = next(job for job in screening_postings() if job["key"] == "agent")
    with screening_replay(monkeypatch, [posting]) as (client, pool):
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        assert worker.work_once(pool)
        monkeypatch.setenv("EXA_API_KEY", "fixture")
        evaluate = graph.evaluate
        primary = Mock(side_effect=lambda state: evaluate(state) | {
            "model_calls": 1, "input_tokens": 1200, "output_tokens": 80,
        })
        monkeypatch.setattr(graph, "evaluate", primary)
        quote = "We hire remotely within Brazil."
        source = {"url": "https://example.test/careers", "text": quote}
        research = Mock(side_effect=[KeyboardInterrupt(), ((source,), None)])
        monkeypatch.setattr(graph, "research", research)
        monkeypatch.setattr(graph, "invoke_screening", lambda *_: ({"parsed": {
            "work_options": [{"arrangement": "remote", "status": "eligible", "quote": quote, "source": 1}],
            "employer": {"country": None, "quote": None, "source": None},
        }}, {"model_calls": 1, "input_tokens": 400, "output_tokens": 20}))

        with pytest.raises(KeyboardInterrupt):
            worker.work_once(pool)
        primary.assert_called_once()
        with store.db() as conn:
            assert conn.execute("SELECT state,attempts,result FROM assessments").fetchone() == {
                "state": "running", "attempts": 1, "result": None,
            }
        worker.prepare_workspace()
        assert worker.work_once(pool)
        assert primary.call_count == research.call_count == 2
        totals = {"model_calls": 2, "input_tokens": 1600, "output_tokens": 100}
        with store.db() as conn:
            saved = conn.execute("SELECT state,attempts,result FROM assessments").fetchone()
        assert (saved["state"], saved["attempts"]) == ("complete", 2)
        assert saved["result"]["remote_evidence"]["quote"] == quote
        assert {key: saved["result"][key] for key in totals} == totals


@pytest.mark.parametrize(("engine", "proof"), [("openai", "label"), ("jev", "label"),
                                              ("openai", "restriction"), ("jev", "budget")])
def test_research_needs_confirmed_hiring_terms_to_screen_out(disposable_database, monkeypatch, engine, proof):
    posting = {**screening_postings()[0], "location": "United States",
               "description": "Build production agent systems. U.S. citizenship is required for this role."}
    quote = ("Applicants for this opening must reside in the United States." if proof == "restriction" else
             f"{posting['title']}Data EngineeringUnited StatesFull timeRemoteApply")
    source = {"url": "https://example.test/careers", "text": quote}
    monkeypatch.setattr(graph, "research", lambda *_a, **_kw: ((source,), None))

    def screen(schema, _prompt, payload):
        if schema is graph.Eligibility:
            parsed = {"work_options": [{"arrangement": "remote", "status": "excluded", "quote": quote, "source": 1}],
                      "employer": {"country": None, "quote": None, "source": None}}
        else:
            assert schema is graph.LocationConfirmation
            assert payload["restrictions"] == [{"arrangement": "remote", "quote": quote}]
            if proof == "budget":
                raise PaidUsageLimit("Lifetime budget reached", None, reason="account_lifetime")
            parsed = {"confirmed": [0] if proof == "restriction" else []}
        return {"parsed": parsed}, {"model_calls": 1}

    monkeypatch.setattr(graph, "invoke_screening", screen)
    with screening_replay(monkeypatch, [posting], engine=engine) as (client, pool):
        criteria = {**DEMO_PROFILE["criteria"], "work_arrangements": ["remote"]}
        assert client.put("/api/criteria", json=criteria).status_code == 200
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        assert worker.work_once(pool)
        monkeypatch.setenv("EXA_API_KEY", "fixture")
        assert worker.work_once(pool)

        excluded = proof == "restriction"
        queue = "screened_out" if excluded else "review"
        opening, = client.get("/api/jobs/browse", params={"queue": queue}).json()["jobs"]
        assert opening["id"] == store.posting_id(posting)
        with store.db() as conn:
            saved = conn.execute("SELECT state,result FROM assessments").fetchone()
        assert saved["state"] == "complete"
        assert saved["result"]["location_scope"] == ("excluded" if excluded else "unknown")
        assert saved["result"]["model_calls"] == (1 if proof == "budget" else 2)


@pytest.mark.parametrize(("engine", "category"), [("openai", "exa_billing"), ("openai", "account_lifetime"),
                                                  ("jev", "exa_billing")])
def test_exa_billing_limit_in_eligibility_keeps_match_and_marks_run_partial(
    disposable_database, monkeypatch, exa_transport, engine, category,
):
    posting = next(job for job in screening_postings() if job["key"] == "agent")
    posting = {**posting, "url": "https://jobs.ashbyhq.com/northstar/fixture"}
    with screening_replay(monkeypatch, [posting], engine=engine) as (client, pool):
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        assert worker.work_once(pool)
        monkeypatch.setenv("EXA_API_KEY", "fixture")
        if category == "account_lifetime":
            reserve = Mock(side_effect=PaidUsageLimit("Lifetime budget reached", None, reason=category))
            monkeypatch.setattr(exa_client, "reserve_call", reserve)
        else:
            exa_transport.error = HTTPError("https://api.exa.ai/search", 402, "Billing details", {}, None)
        assert worker.work_once(pool)
        if category == "account_lifetime":
            reserve.assert_called_once()
            assert not exa_transport.requests

        run, = client.get("/api/runs").json()
        assert (run["phase"], run["matches"]) == ("partial", 1)
        assert run["source_checks"] == 1
        assert run["source_failures"] == [{"name": "Screening follow-up", "stage": "screening",
                                           "category": category, "error": None}]


def test_cancelled_budget_deferred_screening_can_be_requeued(disposable_database, monkeypatch):
    def defer(_):
        screening_runs.reserve_screening_call()

    posting = next(job for job in screening_postings() if job["key"] == "agent")
    with screening_replay(monkeypatch, [posting]) as (client, pool):
        run = client.post("/api/runs", json={"kind": "search"})
        assert run.status_code == 202
        assert worker.work_once(pool)
        with monkeypatch.context() as limited:
            limited.setattr(store, "DAILY_SCREENING_CALLS", 1)
            screening_runs.reserve_screening_call()
            limited.setattr(graph, "evaluate", defer)
            assert worker.work_once(pool)
        with store.db() as conn:
            saved = conn.execute("SELECT version,state,budget_deferred,retry_at FROM assessments").fetchone()
            assert saved["state"] == "queued" and saved["budget_deferred"]
            assert saved["retry_at"] > datetime.now(timezone.utc)
        assert client.post(f"/api/runs/{run.json()['id']}/cancel").status_code == 200

        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        while worker.work_once(pool):
            pass
        with store.db() as conn:
            assert conn.execute("SELECT version,state FROM assessments").fetchall() == [
                {"version": saved["version"], "state": "complete"}
            ]


@pytest.mark.parametrize("settles", [True, False])
def test_screening_bounds_retries_when_another_paid_call_holds_the_budget(disposable_database, monkeypatch, settles):
    posting = next(job for job in screening_postings() if job["key"] == "agent")
    with screening_replay(monkeypatch, [posting]) as (client, pool):
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        assert worker.work_once(pool)
        temporary_limit = PaidUsageLimit("Budget is reserved", None, reason="account_lifetime_pending")
        with monkeypatch.context() as pending:
            pending.setattr(graph, "evaluate", Mock(side_effect=temporary_limit))
            assert worker.work_once(pool)
            with store.db() as conn:
                assessment = conn.execute("SELECT state,attempts,retry_at,budget_deferred FROM assessments").fetchone()
                assert assessment["state"] == "queued"
                assert assessment["attempts"] == 1 and not assessment["budget_deferred"]
                assert assessment["retry_at"] > datetime.now(timezone.utc)
                conn.execute("UPDATE assessments SET retry_at=now()")
            if not settles:
                for _ in range(1, screening_runs.MAX_ATTEMPTS):
                    assert worker.work_once(pool)
                    with store.db() as conn:
                        conn.execute("UPDATE assessments SET retry_at=now() WHERE state='queued'")
                assert not worker.work_once(pool)

        if settles:
            assert worker.work_once(pool)
        run, = client.get("/api/runs").json()
        assert (run["phase"], run["matches"]) == (("ready", 1) if settles else ("partial", 0))
        with store.db() as conn:
            saved = conn.execute("SELECT state FROM assessments").fetchone()
        assert saved["state"] == ("complete" if settles else "error")


def test_worker_retires_obsolete_inputs_and_restores_input_when_requeued(disposable_database, monkeypatch):
    posting = next(job for job in screening_postings() if job["key"] == "agent")
    with screening_replay(monkeypatch, [posting]) as (client, pool):
        run = client.post("/api/runs", json={"kind": "search"})
        assert run.status_code == 202
        assert worker.work_once(pool)
        assert client.post(f"/api/runs/{run.json()['id']}/cancel").status_code == 200
        with store.db() as conn:
            old = conn.execute("SELECT version,job_id,run_id,input FROM assessments").fetchone()
            conn.execute("UPDATE jobs SET previous_assessment_version=%s WHERE id=%s",
                         (old["version"], old["job_id"]))
            new_run = store.enqueue_run(conn, "live")
            changed = {**posting, "description": f"{posting['description']} Revised requirements."}
            assert store.version_posting(conn, changed, store.profile_data(conn), new_run)

        worker.maintain_workspace(worker.WorkerState(), 0)
        with store.db() as conn:
            assert conn.execute("SELECT input FROM assessments WHERE version=%s",
                                (old["version"],)).fetchone()["input"] == old["input"]
            conn.execute("UPDATE jobs SET previous_assessment_version=NULL WHERE id=%s", (old["job_id"],))

        worker.maintain_workspace(worker.WorkerState(), 0)
        with store.db() as conn:
            assert conn.execute("SELECT run_id,state,input FROM assessments WHERE version=%s",
                                (old["version"],)).fetchone() == {
                "run_id": old["run_id"], "state": "cancelled", "input": None,
            }
            assert store.version_posting(conn, posting, store.profile_data(conn), new_run)
            assert conn.execute("SELECT state,input FROM assessments WHERE version=%s",
                                (old["version"],)).fetchone() == {"state": "queued", "input": old["input"]}


@pytest.mark.parametrize(("engine", "late"), [("openai", False), ("openai", True), ("jev", True)])
def test_experience_answer_can_move_multiple_openings_into_recommended(disposable_database, monkeypatch, engine, late):
    posting = next(job for job in screening_postings() if job["key"] == "data")
    other = {**posting, "key": "another-data", "company": "Another employer",
             "url": "https://example.test/jobs/another-data"}
    job_id = store.posting_id(posting)
    other_id = store.posting_id(other)
    experience = "maintaining production APIs"
    question = {"experience": experience, "quote": posting["description"].splitlines()[0],
                "fact_id": graph.experience_fact_id(experience)}
    other_experience = "Maintaining  production APIs"
    other_question = {**question, "experience": other_experience, "fact_id": graph.experience_fact_id(other_experience)}

    def evaluate(state):
        confirmed = any(
            fact["text"] == "Experience with maintaining production APIs." for fact in state["profile_facts"]
        )
        if confirmed:
            card = graph.result("strong", "The profile confirms the required experience.")
            return {"assessment": {**card, "primary_work": "target", "requirements_fit": "met"}}
        card = graph.result("needs_review", "The role requires production API maintenance.")
        return {"assessment": {**card, "primary_work": "target", "requirements_fit": "unknown",
                               "profile_question": question if state["input"]["posting"]["key"] == posting["key"]
                               else other_question}}

    with screening_replay(monkeypatch, [posting, other], engine=engine) as (client, pool):
        monkeypatch.setattr(graph, "evaluate", evaluate)
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        assert worker.work_once(pool)
        if late:
            with store.db() as conn:
                conn.execute("UPDATE assessments SET retry_at=now()+interval '1 hour' WHERE job_id=%s", (other_id,))
        while worker.work_once(pool):
            pass

        browse_path = "/api/jobs/browse?queue=review&shortlist=true"
        assert client.get(browse_path).json()["jobs"] == []
        detail = client.get(f"/api/jobs/{job_id}").json()
        assert detail["profile_question"] == question
        assert client.get(f"/api/jobs/{other_id}").json()["profile_question"] == (None if late else other_question)
        answer_url = f"/api/jobs/{job_id}/review"
        answer = {"decision": "yes", "version": detail["version"]}
        assert client.post(answer_url, json=answer).status_code == 200
        assert client.get(f"/api/jobs/{job_id}").json()["previous_assessment"]
        assert client.post(answer_url, json=answer).status_code == 409
        if late:
            with store.db() as conn:
                conn.execute("UPDATE assessments SET retry_at=NULL WHERE job_id=%s", (other_id,))
        while worker.work_once(pool):
            pass

        recommended = client.get(browse_path).json()["jobs"]
        assert {job["id"]: job["outcome"] for job in recommended} == {job_id: "strong", other_id: "strong"}


def test_search_preserves_review_acceptance_and_application_history(disposable_database, monkeypatch):
    postings = [job for job in screening_postings() if job["key"] in ("agent", "ambiguous")]
    ids = {job["key"]: store.posting_id(job) for job in postings}

    with screening_replay(monkeypatch, postings) as (client, pool):
        def drain():
            while worker.work_once(pool):
                pass

        def detail(key):
            return client.get(f"/api/jobs/{ids[key]}").json()

        with monkeypatch.context() as old:
            old.setattr(store, "POLICY", "previous-policy")
            search = client.post("/api/runs", json={"kind": "search"})
            assert search.status_code == 202
            run_id = search.json()["id"]
            drain()
        # Leave an automatic check in the same run while the user keeps a reviewed job.
        with store.db() as conn:
            conn.execute("UPDATE assessments SET state='queued' WHERE job_id=%s", (ids["agent"],))
            conn.execute("""UPDATE assessments SET state='review',attempts=%s,result=result || %s WHERE job_id=%s""",
                         (screening_runs.MAX_ATTEMPTS, Jsonb({"outcome": "needs_review",
                          "review_question": "Can you meet the location requirement?"}), ids["ambiguous"]))
            conn.execute("UPDATE runs SET state='screening',finished_at=NULL WHERE id=%s", (run_id,))
        waiting = detail("ambiguous")
        assert waiting["review_pending"] and waiting["review_question"]
        assert ids["ambiguous"] in [job["id"] for job in client.get("/api/jobs/browse?queue=review").json()["jobs"]]
        assert client.put(f"/api/runs/{run_id}/screening", json={"paused": True}).status_code == 200
        response = client.post(f"/api/jobs/{ids['ambiguous']}/review", json={
            "decision": "accept", "version": waiting["version"],
        })
        assert response.status_code == 200
        assert not client.get("/api/runs/latest").json()["watching"]
        assert not worker.work_once(pool)
        assert client.post(f"/api/runs/{run_id}/cancel").status_code == 200
        accepted = detail("ambiguous")
        assert accepted["outcome"] == "plausible" and not accepted["review_question"]

        assert client.put(f"/api/jobs/{ids['agent']}/application", json={"status": "Submitted"}).status_code == 200
        submitted_at = detail("agent")["status_changed_at"]
        assert submitted_at
        legacy = {**postings[0], "key": "web:example.test:legacy", "location": "San Francisco, United States"}
        legacy_id = store.posting_id(legacy)
        with store.db() as conn, monkeypatch.context() as old:
            old.setattr(store, "POLICY", "previous-policy")
            assert store.version_posting(conn, legacy, DEMO_PROFILE, run_id)
            store.record_presence(conn, "web:legacy", [legacy_id])
            conn.execute("UPDATE assessments SET state='complete', result=%s WHERE job_id=%s",
                         (Jsonb({"outcome": "strong", "location_scope": "unknown"}), legacy_id))
        old_version = client.get(f"/api/jobs/{legacy_id}").json()["version"]
        assert client.post("/api/runs", json={"kind": "search"}).status_code == 202
        drain()
        assert client.get("/api/runs").json()[0]["new_versions"] == 1
        rechecked = client.get(f"/api/jobs/{legacy_id}").json()
        assert rechecked["version"] != old_version and rechecked["location"] == legacy["location"]
        assert detail("ambiguous")["version"] == accepted["version"]
        tracked = detail("agent")
        assert (tracked["status"], tracked["status_changed_at"]) == ("Submitted", submitted_at)


@pytest.mark.parametrize("verify_leads", [False, True], ids=["watched-board", "verified-leads"])
def test_preferences_save_between_board_batches_queues_earlier_jobs(disposable_database, monkeypatch, verify_leads):
    from rolewatch.criteria import SearchCriteria
    from tests.search_fixtures import POSTING

    store.initialize()
    criteria = SearchCriteria(residence="BR", skills=["Build systems"]).model_dump()
    postings = [
        {**POSTING, "key": f"fixture:batch-{index}", "url": f"https://jobs.lever.co/batch-fixture/{index}",
         "raw": {"id": str(index)}}
        for index in range(2)
    ]
    with store.db() as conn:
        store.save_profile(conn, {"facts": [], "languages": [], "criteria": criteria})
        board = store.add_source(conn, "Batch board", "lever", "https://api.lever.co/v0/postings/batch-fixture")
        run_id = store.enqueue_run(conn, "live")
        conn.execute("UPDATE runs SET state='running' WHERE id=%s", (run_id,))
        run = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()
        leads = []
        if verify_leads:
            for index, posting in enumerate(postings):
                conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state)
                                VALUES (%s,%s,%s,'','test',%s,%s,'pending')""",
                             (run_id, posting["url"], posting["title"], Jsonb(board), str(index)))
                leads.append({"url": posting["url"], "requisition": str(index)})

    if verify_leads:
        module = discovery_leads
        monkeypatch.setattr(module, "BOARD_LEAD_BATCH_SIZE", 1)
        process = lambda: module._record_board_results(run_id, board, leads, postings, failure=None, ats_redirects={})
    else:
        module = worker
        monkeypatch.setattr(module, "BOARD_WRITE_BATCH_SIZE", 1)
        monkeypatch.setattr(module, "board_title_filter", lambda *_: lambda *_args, **_kwargs: set())
        monkeypatch.setattr(module, "collect_boards", lambda checks, *_args, **_kwargs: [
            (checks[0][0], 1, postings, None),
        ])
        process = lambda: module.source_run(run)

    first_batch, resume = Event(), Event()
    worker_db = module.db
    record_progress = screening_runs.record_run_progress
    committed_batch = False

    def note_progress(conn, current_run, **kwargs):
        nonlocal committed_batch
        record_progress(conn, current_run, **kwargs)
        if kwargs.get("new_versions") and not first_batch.is_set():
            committed_batch = True

    @contextmanager
    def pause_after_commit(*args, **kwargs):
        nonlocal committed_batch
        with worker_db(*args, **kwargs) as conn:
            yield conn
        if committed_batch:
            committed_batch = False
            first_batch.set()
            assert resume.wait(10)

    monkeypatch.setattr(screening_runs, "record_run_progress", note_progress)
    monkeypatch.setattr(module, "db", pause_after_commit)
    with TestClient(api.app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        processing = pool.submit(process)
        try:
            assert first_batch.wait(3), "The first batch did not commit independently"
            assert client.put("/api/criteria", json={**criteria, "salary_minimum": 90000}).status_code == 200
            with store.db() as conn:
                assert conn.execute("SELECT 1 FROM runs WHERE kind='rescreen' AND state='queued'").fetchone()
                jobs = conn.execute("SELECT id FROM jobs").fetchall()
                assert jobs == [{"id": store.posting_id(postings[0])}]
        finally:
            resume.set()
        processing.result(timeout=10)

    with store.db() as conn:
        second = conn.execute("""SELECT a.input FROM jobs j JOIN assessments a ON a.version=j.current_version
                                 WHERE j.id=%s""", (store.posting_id(postings[1]),)).fetchone()
        assert second["input"]["profile"]["criteria"]["salary_minimum"] == 90000
        assert conn.execute("SELECT new_versions FROM runs WHERE id=%s", (run_id,)).fetchone() == {"new_versions": 2}
        assert conn.execute("SELECT count(*) AS count FROM job_sources WHERE on_board").fetchone()["count"] == 2


def test_board_batch_replay_keeps_committed_progress_and_closes_only_after_full_read(disposable_database, monkeypatch):
    from rolewatch.criteria import SearchCriteria
    from tests.search_fixtures import POSTING

    store.initialize()
    criteria = SearchCriteria(residence="BR", skills=["Build systems"]).model_dump()
    postings = [
        {**POSTING, "key": f"fixture:replay-{index}", "url": f"https://example.test/replay/{index}"}
        for index in range(2)
    ]
    old = {**POSTING, "key": "fixture:old", "url": "https://example.test/old"}
    with store.db() as conn:
        profile = {"facts": [], "languages": [], "criteria": criteria}
        store.save_profile(conn, profile)
        board = store.add_source(conn, "Batch board", "lever", "https://api.lever.co/v0/postings/batch-fixture")
        previous_run = store.enqueue_run(conn, "live")
        store.version_posting(conn, old, profile, previous_run)
        store.record_presence(conn, board["id"], [store.posting_id(old)])
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (previous_run,))
        run_id = store.enqueue_run(conn, "live")
        conn.execute("UPDATE runs SET state='running' WHERE id=%s", (run_id,))
        run = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()

    monkeypatch.setattr(worker, "BOARD_WRITE_BATCH_SIZE", 1)
    monkeypatch.setattr(worker, "board_title_filter", lambda *_: lambda *_args, **_kwargs: set())
    monkeypatch.setattr(worker, "collect_boards", lambda checks, *_args, **_kwargs: [
        (checks[0][0], 1, postings, None),
    ])
    ingest_posting = worker.ingest_posting
    calls = 0

    def interrupt_second_posting(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        return ingest_posting(*args, **kwargs)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(worker, "ingest_posting", interrupt_second_posting)
        with pytest.raises(KeyboardInterrupt):
            worker.source_run(run)

    with store.db() as conn:
        assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (store.posting_id(old),)).fetchone() == {
            "on_board": True,
        }
        assert conn.execute("SELECT sources,seen,new_versions FROM runs WHERE id=%s", (run_id,)).fetchone() == {
            "sources": [], "seen": 0, "new_versions": 1,
        }
        screening_runs.recover_work(conn)
        run = screening_runs.claim_run(conn)
    worker.source_run(run)
    with store.db() as conn:
        assert conn.execute("SELECT on_board FROM job_sources WHERE job_id=%s", (store.posting_id(old),)).fetchone() == {
            "on_board": False,
        }
        progress = conn.execute("SELECT sources,seen,new_versions FROM runs WHERE id=%s", (run_id,)).fetchone()
        assert (progress["seen"], progress["new_versions"]) == (2, 2)
        assert progress["sources"][0]["state"] == "ok"
