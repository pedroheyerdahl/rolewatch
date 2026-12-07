import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.error import HTTPError
from uuid import uuid4

import pytest
from psycopg.errors import InsufficientPrivilege
from psycopg.types.json import Jsonb

from rolewatch import index_crawl, index_store, screening_runs, source_http, store
from rolewatch.boards import workday
from rolewatch.collector import collect
from rolewatch.config import INDEX_SUBJECT, INDEX_WORKSPACE_ID, LOCAL_WORKSPACE_ID

BOARD = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
OTHER_BOARD = "https://boards-api.greenhouse.io/v1/boards/globex/jobs"
SLOT = datetime(2026, 12, 7, 5, tzinfo=UTC)


def listing(number, **changes):
    return {"id": number, "title": f"Engineer {number}", "updated_at": "2026-12-01T00:00:00Z",
            "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{number}",
            "content": "Build data pipelines.", "location": {"name": "Remote"}, **changes}


@pytest.fixture
def boards(disposable_database, monkeypatch):
    """Serve each board's stubbed listing. A value that is an exception fails the read."""
    state = SimpleNamespace(rows={}, reads=[])

    def fetch(url, **_):
        board = url.split("?")[0]
        state.reads.append(board)
        rows = state.rows[board]
        if isinstance(rows, Exception):
            raise rows
        return {"jobs": rows}

    monkeypatch.setattr(source_http, "fetch_json", fetch)
    with store.db(control=True) as conn:
        for name, url in (("Acme", BOARD), ("Globex", OTHER_BOARD)):
            index_store.register_source(conn, "greenhouse", url, name, "workspace")
            state.rows[url] = []
    return state


def crawl(hours=0):
    index_crawl.crawl_tick(uuid4(), now=SLOT + timedelta(hours=hours))


def index_rows(sql, *args):
    with store.db(control=True) as conn:
        return conn.execute(sql, args).fetchall()


def openings():
    return {row["title"]: row["state"] for row in index_rows("SELECT title,state FROM rolewatch_index.openings")}


def test_crawl_opens_versions_and_closes_only_after_a_complete_read(boards):
    boards.rows[BOARD] = [listing(1), listing(2)]
    crawl()
    assert openings() == {"Engineer 1": "open", "Engineer 2": "open"}

    boards.rows[BOARD] = [listing(1, content="Build streaming pipelines."), listing(2)]
    crawl(12)
    versions = index_rows("""SELECT o.title,count(*) AS n FROM rolewatch_index.posting_versions v
                             JOIN rolewatch_index.openings o ON o.id=v.opening_id GROUP BY o.title""")
    assert {row["title"]: row["n"] for row in versions} == {"Engineer 1": 2, "Engineer 2": 1}

    boards.rows[BOARD] = OSError("Board unavailable")
    crawl(24)
    assert openings() == {"Engineer 1": "open", "Engineer 2": "open"}
    source, = index_rows("SELECT consecutive_failures,state FROM rolewatch_index.sources WHERE url=%s", BOARD)
    assert source == {"consecutive_failures": 1, "state": "active"}

    boards.rows[BOARD] = [listing(1, content="Build streaming pipelines.")]
    crawl(36)
    assert openings() == {"Engineer 1": "open", "Engineer 2": "closed"}
    source, = index_rows("SELECT consecutive_failures,last_yield FROM rolewatch_index.sources WHERE url=%s", BOARD)
    assert source == {"consecutive_failures": 0, "last_yield": 1}


def test_a_read_that_would_close_most_openings_closes_none_and_pauses_the_source(boards):
    boards.rows[BOARD] = [listing(1), listing(2), listing(3)]
    crawl()
    boards.rows[BOARD] = [listing(1)]
    crawl(12)
    assert set(openings().values()) == {"open"}
    paused, = index_rows("SELECT state FROM rolewatch_index.sources WHERE url=%s", BOARD)
    assert paused["state"] == "paused"
    crawl(24)
    assert boards.reads.count(BOARD) == 2


def test_five_failed_reads_pause_a_source(boards):
    boards.rows[BOARD] = OSError("Board unavailable")
    for crawl_number in range(index_store.SOURCE_FAILURE_LIMIT):
        crawl(12 * crawl_number)
    source, = index_rows("SELECT consecutive_failures,state FROM rolewatch_index.sources WHERE url=%s", BOARD)
    assert source == {"consecutive_failures": index_store.SOURCE_FAILURE_LIMIT, "state": "paused"}


def test_an_interrupted_crawl_resumes_without_reading_finished_sources(boards, monkeypatch):
    boards.rows[BOARD] = [listing(1)]
    boards.rows[OTHER_BOARD] = [listing(2, absolute_url="https://job-boards.greenhouse.io/globex/jobs/2")]
    saved = index_store.record_source_read

    def stop_after_first(*args, **kwargs):
        saved(*args, **kwargs)
        raise SystemExit("worker stopped")

    monkeypatch.setattr(index_store, "record_source_read", stop_after_first)
    with pytest.raises(SystemExit):
        crawl()
    monkeypatch.setattr(index_store, "record_source_read", saved)
    finished, = index_rows("""SELECT s.url FROM rolewatch_index.crawl_steps c
                              JOIN rolewatch_index.sources s ON s.id=c.source_id""")
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.crawl_runs SET lease_expires_at=clock_timestamp()")
    boards.reads.clear()
    crawl()
    assert boards.reads == [url for url in (BOARD, OTHER_BOARD) if url != finished["url"]]
    run, = index_rows("SELECT state FROM rolewatch_index.crawl_runs")
    assert run["state"] == "complete"
    assert len(index_rows("SELECT * FROM rolewatch_index.crawl_steps")) == 2


def test_workday_crawl_reads_details_only_for_new_requisitions(disposable_database, monkeypatch):
    board = "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/Careers/jobs"
    listed = ["/job/Remote/Engineer_JR1", "/job/Remote/Engineer_JR2"]
    details = []

    def fetch(url, payload=None, **_):
        if payload is not None:
            return {"total": len(listed), "jobPostings": [{"externalPath": path, "title": "Engineer"}
                                                          for path in listed][payload["offset"]:]}
        details.append(url.rsplit("_", 1)[1])
        return {"jobPostingInfo": {"jobReqId": url.rsplit("_", 1)[1], "title": "Engineer",
                                   "jobDescription": "Build data pipelines.", "location": "Remote"}}

    monkeypatch.setattr(workday, "fetch_json", fetch)
    with store.db(control=True) as conn:
        index_store.register_source(conn, "workday", board, "Acme", "workspace")
    crawl()
    assert sorted(details) == ["JR1", "JR2"]
    listed = listed[:1] + ["/job/Remote/Engineer_JR3"]
    crawl(12)
    assert sorted(details) == ["JR1", "JR2", "JR3"]
    states = index_rows("SELECT identity_keys,state FROM rolewatch_index.openings ORDER BY id")
    assert [row["state"] for row in states] == ["open", "closed", "open"]


def test_index_posting_matches_a_watched_board_read_for_workspace_ingestion(boards, profile):
    boards.rows[BOARD] = [listing(1)]
    crawl()
    indexed, = index_rows("SELECT posting FROM rolewatch_index.posting_versions")
    watched = collect({"kind": "greenhouse", "url": BOARD, "name": "Acme"})[0]
    assert indexed["posting"] == json.loads(json.dumps(watched))

    def ingest(posting):
        with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
            with conn.transaction(force_rollback=True):
                run_id = store.enqueue_run(conn, "live")
                job_id, _, _ = store.ingest_posting(conn, posting, profile, run_id)
                return conn.execute("SELECT id,current_version,posting FROM jobs WHERE id=%s", (job_id,)).fetchone()

    with store.db(control=True) as conn:
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'rolewatch:local')",
                     (LOCAL_WORKSPACE_ID,))
        store._initialize_workspace(conn, LOCAL_WORKSPACE_ID)
    assert ingest(indexed["posting"]) == ingest(watched)


def test_workspaces_read_the_index_but_cannot_write_it(disposable_database):
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", BOARD, "Acme", "workspace")
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'user_alice')",
                     (LOCAL_WORKSPACE_ID,))
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        assert conn.execute("SELECT url FROM rolewatch_index.sources").fetchone()["url"] == BOARD
        with pytest.raises(InsufficientPrivilege), conn.transaction():
            conn.execute("UPDATE rolewatch_index.sources SET state='retired'")
        with pytest.raises(InsufficientPrivilege), conn.transaction():
            conn.execute("""INSERT INTO rolewatch_index.openings (identity_keys,title,employer,current_version)
                            VALUES ('{}','Engineer','Acme','v1')""")
        # A board the user watches is registered in their own transaction.
        store.add_source(conn, "Globex", "greenhouse", OTHER_BOARD)
        index_store.register_workspace_board(conn, "greenhouse", OTHER_BOARD, "Globex")
        assert conn.execute("SELECT current_user AS role").fetchone()["role"] == "rolewatch_workspace"
    assert {row["url"] for row in index_rows("SELECT url FROM rolewatch_index.sources")} == {BOARD, OTHER_BOARD}


def test_index_workspace_is_never_claimed_or_counted_as_a_user(disposable_database):
    workspace, = index_rows("SELECT id FROM rolewatch_control.workspaces WHERE auth_subject=%s", INDEX_SUBJECT)
    assert workspace["id"] == INDEX_WORKSPACE_ID
    with store.db(control=True) as conn:
        assert screening_runs.claim_run(conn, uuid4()) is None
        assert screening_runs.claim_assessments(conn, uuid4()) == []
        assert not store._pilot_at_capacity(conn, 1)
    # Replay and local mode see a database with only the index workspace as empty.
    with pytest.raises(ValueError, match="No workspace exists"):
        store.replay_workspace_id(None)


def test_seed_registers_each_workspace_board_once(disposable_database):
    with store.db(control=True) as conn:
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'user_alice')",
                     (LOCAL_WORKSPACE_ID,))
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        store.add_source(conn, "Acme", "greenhouse", BOARD)
        run_id = store.enqueue_run(conn, "search")
        for url, board in (("https://job-boards.greenhouse.io/acme/jobs/1", BOARD),
                           ("https://job-boards.greenhouse.io/globex/jobs/2", OTHER_BOARD)):
            conn.execute("""INSERT INTO discovery_leads (run_id,url,title,highlight,query,board,state)
                            VALUES (%s,%s,'Engineer','','query',%s,'verified')""",
                         (run_id, url, Jsonb({"kind": "greenhouse", "name": "Board", "url": board})))
    assert index_store.seed_from_workspaces()["registered"] == 2
    assert index_store.seed_from_workspaces()["registered"] == 0
    rows = index_rows("SELECT url,origin FROM rolewatch_index.sources ORDER BY url")
    assert rows == [{"url": BOARD, "origin": "workspace"}, {"url": OTHER_BOARD, "origin": "workspace"}]


def test_a_rate_limited_host_backs_off_before_the_next_read(boards, monkeypatch):
    waits = []
    monkeypatch.setattr(index_crawl, "sleep", waits.append)
    monkeypatch.setattr(index_crawl, "_host_ready_at", index_crawl.defaultdict(float))
    boards.rows[BOARD] = HTTPError(BOARD, 429, "Too many requests", {"Retry-After": "90"}, None)
    with pytest.raises(HTTPError):
        index_crawl.read_source({"kind": "greenhouse", "url": BOARD, "name": "Acme"}, listed=set())
    index_crawl.read_source({"kind": "greenhouse", "url": OTHER_BOARD, "name": "Globex"}, listed=set())
    assert len(waits) == 1 and 85 < waits[0] <= 90
