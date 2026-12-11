from contextvars import copy_context
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest

from rolewatch import description_facts, graph, index_cascade, screening_runs, source_http, worker
from rolewatch.posting_facts import PostingFacts


@pytest.fixture
def search_connections(monkeypatch, conn):
    for module in (screening_runs, worker):
        monkeypatch.setattr(module, "db", lambda: nullcontext(conn))
    # Index matching commits in its own transactions, which cannot see the rollback connection's rows.
    # tests/db/test_job_index.py covers it on a disposable database.
    monkeypatch.setattr(index_cascade, "live_run", lambda *_: None)


POSTING = {
    "key": "ashby:api.ashbyhq.com:fixture:exact", "title": "AI Engineer", "company": "Fixture",
    "url": "https://jobs.ashbyhq.com/fixture/exact", "location": "Brazil remote",
    "description": "Own production agent workflows.", "salary": "Not disclosed", "countries": ["BR"],
    "location_scope": "eligible", "salary_cap": None, "raw": {"id": "exact"},
}


@pytest.fixture
def search_stack(api_client, monkeypatch, search_connections):
    """A real database and API with the network replaced by fixed board results."""

    assert api_client.put("/api/criteria", json={
        "residence": "BR", "pay_currency": "USD", "salary_minimum": 90000, "skills": ["Build production AI systems"],
    }).status_code == 200
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    monkeypatch.setattr(source_http, "fetch_json", lambda *_args, **_kwargs: {"jobs": []})

    def review(_model, schema, _prompt, **_options):
        reply = lambda parsed: {"raw": SimpleNamespace(usage_metadata={}), "parsed": parsed}
        if schema is graph.TitleTriage:
            return SimpleNamespace(invoke=lambda _, **_config: reply({"excluded": []}))
        assert schema is graph.FitAssessment
        return SimpleNamespace(invoke=lambda _, **_config: reply({
            "outcome": "plausible", "reason": "Check the work against your experience.",
            "evidence": [], "uncertainties": [], "primary_work": "unclear", "requirements_fit": "unknown",
            "central_duty": None,
        }))

    monkeypatch.setattr(graph, "structured_model", review)
    monkeypatch.setattr(description_facts, "extract", lambda _posting, _step: (PostingFacts(), {}))
    monkeypatch.setattr(worker, "collect", lambda _source: [])
    return api_client, None


def expire_claims(conn):
    for table in ("runs", "assessments"):
        conn.execute(f"UPDATE {table} SET lease_expires_at=clock_timestamp() WHERE state='running'")
    screening_runs.requeue_expired_runs(conn)
    screening_runs.requeue_expired_assessments(conn)


def claim_test_assessments(conn):
    # Borrow the control role on the rollback connection so claims can see test rows before commit.
    with conn.transaction():
        role = conn.execute("SHOW role").fetchone()["role"]
        if role == "rolewatch_workspace":
            conn.execute("RESET ROLE")
        tasks = screening_runs.claim_assessments(conn, uuid4())
        if role == "rolewatch_workspace":
            conn.execute("SET LOCAL ROLE rolewatch_workspace")
    return tasks


def process_next(pool):
    with worker.db() as conn:
        run = screening_runs.claim_run(conn, uuid4())
        tasks = [] if run else claim_test_assessments(conn)
    if run:
        worker.run_claimed(run)
    elif tasks:
        pending = [pool.submit(copy_context().run, worker.assess, task, worker.SCREENING_GRAPH) for task in tasks]
        for future in pending:
            future.result()
    return bool(run or tasks)
