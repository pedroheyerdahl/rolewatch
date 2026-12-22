from contextvars import copy_context
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from rolewatch import (api, description_facts, graph, index_cascade, index_store, index_text, index_version, screening_runs, source_http,
                       store, title_triage, worker)
from rolewatch.config import INDEX_WORKSPACE_ID
from rolewatch.posting_facts import PostingFacts
from rolewatch.queues import SCREENING_INPUT, SCREENING_TEXT


@pytest.fixture
def search_connections(monkeypatch, conn):
    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    # Index matching commits in its own transactions, which cannot see the rollback connection's rows.
    # tests/db/test_index_matching.py covers it on a disposable database.
    monkeypatch.setattr(index_cascade, "live_run", lambda *_args, **_kwargs: None)


def new_workspace(subject):
    email = f"{subject.removeprefix('user_')}@example.test"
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
    return Jsonb({key: value for key, value in posting.items() if key != "description"}), description


def stored_input(conn, envelope):
    """A screening input as an assessment row keeps it: the values of its `input` and `description_digest` columns."""
    description, = index_text.save(conn, [envelope["posting"]["description"]])
    posting = {key: value for key, value in envelope["posting"].items() if key != "description"}
    return Jsonb({**envelope, "posting": posting}), description


def job_posting(conn, job_id):
    """What a job keeps of its posting."""
    row, = index_text.describe(conn, conn.execute(
        f"""SELECT j.posting || jsonb_build_object('title',j.title,'company',j.company,'url',j.url) AS posting,
                   {store.JOB_TEXT} AS description_body FROM jobs j WHERE j.id=%s""", (job_id,)))
    return row["posting"]


def indexed_posting(conn, job_id):
    """The posting the index holds for a job, as matching reads it."""
    opening = conn.execute("""SELECT o.id,o.current_version FROM jobs j JOIN rolewatch_index.openings o ON o.id=j.opening_id
                              WHERE j.id=%s""", (job_id,)).fetchone()
    return index_store.match_postings(conn, [tuple(opening.values())])[0]["posting"]


def screening_inputs(conn, where, *values):
    """The saved inputs of the assessments `a` that `where` selects, whole and with their board facts, as the worker
    gives them to screening."""
    return [{**row["input"], "posting": store.with_board_facts(row["input"]["posting"], conn=conn)} for row in store.screening_inputs(conn, conn.execute(
        f"SELECT {SCREENING_INPUT} AS input,{SCREENING_TEXT} AS description_body FROM assessments a WHERE {where}",
        values).fetchall())]


def expire_claims(conn):
    """Recover the claims of owners no session holds, as the worker does for one that died."""
    screening_runs.requeue_abandoned_runs(conn)
    screening_runs.requeue_abandoned_assessments(conn)


@contextmanager
def _as_control(conn):
    """Borrow the control role on the rollback connection, so claims see test rows and the index takes new ones."""
    with conn.transaction():
        role = conn.execute("SHOW role").fetchone()["role"]
        if role == "rolewatch_workspace":
            conn.execute("RESET ROLE")
        yield
        if role == "rolewatch_workspace":
            conn.execute("SET LOCAL ROLE rolewatch_workspace")


def _claim_as_control(conn, claim):
    with _as_control(conn):
        return claim(conn, uuid4())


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


def ingest_fixture(conn, posting, profile, run_id):
    """List a posting in the index and save it as a workspace job, as matching does."""
    listed, opening_id = list_in_index(conn, posting)
    return store.ingest_posting(conn, {"id": opening_id, "posting": listed}, profile, run_id, ranked=True)


def list_in_index(conn, posting):
    """List a posting in the shared index, as a crawl does, and return it as matching reads it, with its opening."""
    kind = posting["key"].split(":", 1)[0]
    posting = {"title": "", "company": "", "url": "", "description": "", **posting}
    with _as_control(conn):
        source = conn.execute("""INSERT INTO rolewatch_index.sources(kind,url,employer,origin) VALUES (%s,%s,'Fixture','workspace')
                                 ON CONFLICT (url) DO UPDATE SET state='active' RETURNING id""",
                              (kind, f"https://fixture.example/{kind}")).fetchone()["id"]
        version, facts = index_version.posting_version(kind, posting), index_version.read_board_facts(kind, posting)
        opening_id, _, _ = index_store.upsert_posting(conn, source, posting, version=version, facts=facts)
        index_store._refresh_openings(conn, [opening_id])
    return {**posting, index_version.INDEX_BOARD_VERSION: version, "board_facts": facts}, opening_id


def version_posting(conn, posting, profile, run_id):
    """Save an index posting as matching does, before it links the job (record_presence)."""
    return store.version_posting(conn, list_in_index(conn, posting)[0], profile, run_id)


def record_presence(conn, job_ids):
    """Link each job to an open opening of the index, listing the postings of the jobs a test inserted itself."""
    for job_id in job_ids:
        posting = job_posting(conn, job_id)
        listed = conn.execute("SELECT opening_id FROM rolewatch_index.posting_presence WHERE posting_key=%s",
                              (posting.get("key"),)).fetchone()
        if listed:
            opening_id = listed["opening_id"]
        elif posting.get("key"):
            listed, opening_id = list_in_index(conn, posting)
            conn.execute("UPDATE jobs SET posting=posting || %s WHERE id=%s", (
                Jsonb({index_version.INDEX_BOARD_VERSION: listed[index_version.INDEX_BOARD_VERSION]}), job_id))
        else:
            with _as_control(conn):
                opening_id = conn.execute("""INSERT INTO rolewatch_index.openings(identity_keys,title,current_version)
                                             VALUES ('{}','Fixture','fixture') RETURNING id""").fetchone()["id"]
        conn.execute("UPDATE jobs SET opening_id=%s,ranked=true WHERE id=%s", (opening_id, job_id))


def record_absences(conn, job_ids):
    """Close the openings of these jobs, as a crawl that no longer lists them does."""
    with _as_control(conn):
        conn.execute("""UPDATE rolewatch_index.openings SET state='closed',closed_at=now() WHERE id IN (
                            SELECT opening_id FROM jobs WHERE id=ANY(%s))""", (list(job_ids),))
