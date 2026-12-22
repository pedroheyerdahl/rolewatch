from contextvars import copy_context
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from rolewatch import (api, description_facts, graph, index_cascade, index_crawl, index_text, screening_runs, source_http, store,
                       title_triage, worker)
from rolewatch.config import INDEX_WORKSPACE_ID
from rolewatch.posting_facts import PostingFacts
from rolewatch.queues import SCREENING_INPUT, SCREENING_TEXT


@pytest.fixture
def search_connections(monkeypatch, conn):
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    # Index matching commits in its own transactions, which cannot see the rollback connection's rows.
    # tests/db/test_index_matching.py covers it on a disposable database.
    monkeypatch.setattr(index_cascade, "live_run", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(index_crawl, "refresh_watched", lambda *_: None)


def new_workspace(subject):
    email = f"{subject.removeprefix('user_')}@example.test"
    store.allow_workspace_email(email)
    workspace, _ = store.provision_workspace(subject, email)
    return workspace


def start_search():
    """Queue a search the way an index refresh does, and return its id."""
    with store.db() as conn:
        return screening_runs.queue_match(conn)


def cancel_search(run_id):
    with store.db() as conn:
        screening_runs.cancel_run(conn, run_id)


def match_runs():
    """Every account's matching passes as the admin Matching passes tab lists them, newest first."""
    with store.db(control=True) as conn:
        return conn.execute(api.ADMIN_MATCH_RUNS, (api.ADMIN_ROWS, INDEX_WORKSPACE_ID)).fetchall()


def run_issues(conn, run_id):
    """The failed checks the admin Matching passes tab shows for a matching pass."""
    return conn.execute(f"SELECT {api.RUN_SOURCE_FAILURES} AS issues FROM runs r WHERE r.id=%s",
                        (run_id,)).fetchone()["issues"]


POSTING = {
    "key": "ashby:api.ashbyhq.com:fixture:exact", "title": "AI Engineer", "company": "Fixture",
    "url": "https://jobs.ashbyhq.com/fixture/exact", "location": "Brazil remote",
    "description": "Own production agent workflows.", "salary": "Not disclosed", "countries": ["BR"],
    "location_scope": "eligible", "salary_cap": None, "raw": {"id": "exact"},
}


@pytest.fixture
def search_stack(api_client, conn, monkeypatch, search_connections):
    """A real database and API with the network replaced by fixed board results."""

    # Saved directly: a save through the API would queue a search of its own.
    conn.execute("UPDATE profile SET data=jsonb_set(data,'{criteria}',%s)", (Jsonb({
        "residence": "BR", "pay_currency": "USD", "salary_minimum": 90000, "skills": ["Build production AI systems"],
    }),))
    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    monkeypatch.setattr(source_http, "fetch_json", lambda *_args, **_kwargs: {"jobs": []})

    def review(_model, schema, _prompt, **_options):
        reply = lambda parsed: {"raw": SimpleNamespace(usage_metadata={}), "parsed": parsed}
        if schema is title_triage.TitleTriage:
            return SimpleNamespace(invoke=lambda _, **_config: reply({"excluded": []}))
        if schema is graph.PreferenceRank:
            return SimpleNamespace(invoke=lambda _, **_config: reply({"score": 50}))
        assert schema is graph.FitAssessment
        return SimpleNamespace(invoke=lambda _, **_config: reply({
            "outcome": "plausible", "reason": "Check the work against your experience.",
            "evidence": [], "uncertainties": [], "primary_work": "unclear", "requirements_fit": "unknown",
            "central_duty": None,
        }))

    monkeypatch.setattr(graph, "structured_model", review)
    monkeypatch.setattr(description_facts, "extract", lambda _posting, _step: (PostingFacts(), {}))
    return api_client, None


def stored_job(conn, posting):
    """A posting as a job row keeps it: the values of its `posting` and `description_digest` columns."""
    description, = index_text.save(conn, [posting["description"]])
    return Jsonb(store.stored_posting(posting)), description


def stored_input(conn, envelope):
    """A screening input as an assessment row keeps it: the values of its `input` and `description_digest` columns."""
    description, = index_text.save(conn, [envelope["posting"]["description"]])
    posting = {key: value for key, value in envelope["posting"].items() if key != "description"}
    return Jsonb({**envelope, "posting": posting}), description


def job_posting(conn, job_id):
    """A job's whole posting, as screening reads it."""
    row, = store.job_postings(conn, conn.execute(
        f"SELECT j.posting,{store.JOB_CONTENT} FROM jobs j WHERE j.id=%s", (job_id,)).fetchall())
    return row["posting"]


def screening_inputs(conn, where, *values):
    """The whole saved inputs of the assessments `a` that `where` selects."""
    return [row["input"] for row in store.screening_inputs(conn, conn.execute(
        f"SELECT {SCREENING_INPUT} AS input,{SCREENING_TEXT} AS description_body FROM assessments a WHERE {where}",
        values).fetchall())]


def expire_claims(conn):
    """Recover the claims of owners no session holds, as the worker does for one that died."""
    screening_runs.requeue_abandoned_runs(conn)
    screening_runs.requeue_abandoned_assessments(conn)


def _claim_as_control(conn, claim):
    # Borrow the control role on the rollback connection so claims can see test rows before commit.
    with conn.transaction():
        role = conn.execute("SHOW role").fetchone()["role"]
        if role == "rolewatch_workspace":
            conn.execute("RESET ROLE")
        claimed = claim(conn, uuid4())
        if role == "rolewatch_workspace":
            conn.execute("SET LOCAL ROLE rolewatch_workspace")
    return claimed


def claim_test_run(conn):
    return _claim_as_control(conn, screening_runs.claim_run)


def claim_test_assessments(conn):
    return _claim_as_control(conn, screening_runs.claim_assessments)


def process_next(pool):
    with worker.db() as conn:
        run = claim_test_run(conn)
        tasks = [] if run else claim_test_assessments(conn)
    if run:
        worker.run_claimed(run)
    elif tasks:
        pending = [pool.submit(copy_context().run, worker.assess, task, worker.SCREENING_GRAPH) for task in tasks]
        for future in pending:
            future.result()
    return bool(run or tasks)


def refresh_index(finished_at=None):
    """Record a full boards crawl, the index refresh every active account is matched after."""
    with store.db(control=True) as conn:
        return conn.execute("""INSERT INTO rolewatch_index.crawl_runs (slot,scope,state,started_at,finished_at,summary)
            SELECT at,'boards','complete',at,at,'{"sources":38,"description_facts":{"open":700}}'
            FROM (SELECT COALESCE(%s,now()) AS at) refresh
            RETURNING finished_at""", (finished_at,)).fetchone()["finished_at"]


def ingest_fixture(conn, posting, profile, run_id, *, reposts=()):
    """Exercise workspace ingestion without a crawl. Zero stands for an opening outside the shared index."""
    opening = {"id": 0, "posting": posting, "identity_keys": store.identity_keys(posting)}
    return store.ingest_posting(conn, opening, profile, run_id, reposts=reposts)


def record_presence(conn, source_id: str, job_ids: list[str]):
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO job_sources(job_id,source_id,last_check_present) VALUES (%s,%s,true)
               ON CONFLICT (workspace_id,job_id,source_id) DO UPDATE SET on_board=true,last_seen_at=now(),last_check_present=true""",
            [(job_id, source_id) for job_id in job_ids],
        )


def record_absences(conn, source_id: str, seen_ids: list[str] | None = None) -> int:
    """Close source links absent from a verified listing, without rewriting sightings."""
    return conn.execute(
        """UPDATE job_sources SET on_board=false,last_check_present=false
           WHERE source_id=%s AND (on_board OR last_check_present IS DISTINCT FROM false)
             AND NOT (job_id = ANY(%s))""",
        (source_id, seen_ids or []),
    ).rowcount
