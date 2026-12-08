import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg.errors import InsufficientPrivilege
from psycopg.types.json import Jsonb

from rolewatch import index_crawl, index_store, screening_runs, source_http, store
from rolewatch.collector import collect
from rolewatch.config import INDEX_SUBJECT, INDEX_WORKSPACE_ID, LOCAL_WORKSPACE_ID

BOARD = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
OTHER_BOARD = "https://boards-api.greenhouse.io/v1/boards/globex/jobs"
SLOT = datetime(2026, 12, 7, 5, tzinfo=UTC)
ACME_JOB = "https://job-boards.greenhouse.io/acme/jobs/"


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
    # Two new openings in the same read must not dilute the guard.
    boards.rows[BOARD] = [listing(1), listing(4), listing(5)]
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
            conn.execute("SELECT source_id FROM rolewatch_index.posting_presence")
        with pytest.raises(InsufficientPrivilege), conn.transaction():
            conn.execute("UPDATE rolewatch_index.sources SET state='retired'")
        with pytest.raises(InsufficientPrivilege), conn.transaction():
            conn.execute("""INSERT INTO rolewatch_index.openings (identity_keys,title,employer,current_version)
                            VALUES ('{}','Engineer','Acme','v1')""")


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


def test_index_migration_registers_each_workspace_board_once(unmigrated_database, monkeypatch):
    with monkeypatch.context() as before_index:
        before_index.setattr(store, "MIGRATIONS", [step for step in store.MIGRATIONS if step[0] < 13])
        store.migrate()
    workspace = uuid4()
    with store.db(control=True) as conn:
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'user_alice')",
                     (workspace,))
    with store.bind_workspace(workspace), store.db() as conn:
        store.add_source(conn, "Acme", "greenhouse", BOARD)
        run_id = store.enqueue_run(conn, "search")
        for url, board in (("https://job-boards.greenhouse.io/acme/jobs/1", BOARD),
                           ("https://job-boards.greenhouse.io/globex/jobs/2", OTHER_BOARD)):
            conn.execute("""INSERT INTO discovery_leads (run_id,url,title,highlight,query,board,state)
                            VALUES (%s,%s,'Engineer','','query',%s,'verified')""",
                         (run_id, url, Jsonb({"kind": "greenhouse", "name": "Board", "url": board})))
    assert store.migrate() == len([step for step in store.MIGRATIONS if step[0] >= 13])
    rows = index_rows("SELECT url,origin FROM rolewatch_index.sources ORDER BY url")
    assert rows == [{"url": BOARD, "origin": "workspace"}, {"url": OTHER_BOARD, "origin": "workspace"}]


def test_enterprise_migration_resumes_only_the_workday_sources_idx1_registered_paused(unmigrated_database, monkeypatch):
    with monkeypatch.context() as before:
        before.setattr(store, "MIGRATIONS", [item for item in store.MIGRATIONS if item[0] < 16])
        store.migrate()
    boards = {name: f"https://{name}.wd1.myworkdayjobs.com/wday/cxs/{name}/Careers/jobs"
              for name in ("registered", "failing")}
    with store.db(control=True) as conn:
        for name, url in boards.items():
            conn.execute("""INSERT INTO rolewatch_index.sources (kind,url,employer,origin,state,consecutive_failures)
                            VALUES ('workday',%s,%s,'workspace','paused',%s)""",
                         (url, name, index_store.SOURCE_FAILURE_LIMIT if name == "failing" else 0))
    store.migrate()
    rows = index_rows("SELECT employer,state FROM rolewatch_index.sources ORDER BY employer")
    assert rows == [{"employer": "failing", "state": "paused"}, {"employer": "registered", "state": "active"}]


def test_posting_presence_migration_tracks_each_source_and_keeps_the_current_version(unmigrated_database, monkeypatch):
    with monkeypatch.context() as before:
        before.setattr(store, "MIGRATIONS", [step for step in store.MIGRATIONS if step[0] < 20])
        store.migrate()
    with store.db(control=True) as conn:
        for url in (BOARD, OTHER_BOARD):
            index_store.register_source(conn, "greenhouse", url, "Acme", "workspace")
        source_ids = {row["url"]: row["id"] for row in conn.execute("SELECT id,url FROM rolewatch_index.sources")}
        opening = conn.execute("""INSERT INTO rolewatch_index.openings (identity_keys,title,employer,current_version)
                                  VALUES ('{}','Engineer','Acme','current') RETURNING id""").fetchone()["id"]
        with conn.cursor() as rows:
            rows.executemany("""INSERT INTO rolewatch_index.posting_versions (opening_id,version,posting,source_id,seen_at)
                                VALUES (%s,%s,%s,%s,%s)""",
                             [(opening, "current", Jsonb({"key": "board:1"}), source_ids[BOARD], SLOT),
                              (opening, "interim", Jsonb({"key": "board:1"}), source_ids[BOARD], SLOT + timedelta(hours=1)),
                              (opening, "other", Jsonb({"key": "other:1"}), source_ids[OTHER_BOARD], SLOT)])
            rows.executemany("""INSERT INTO rolewatch_index.opening_sources (opening_id,source_id,present)
                                VALUES (%s,%s,%s)""", [(opening, source_ids[BOARD], True),
                                                      (opening, source_ids[OTHER_BOARD], False)])
    store.migrate()
    assert index_rows("""SELECT source_id,posting_key,opening_id,version,present FROM rolewatch_index.posting_presence
                         ORDER BY posting_key""") == [
        {"source_id": source_ids[BOARD], "posting_key": "board:1", "opening_id": opening,
         "version": "current", "present": True},
        {"source_id": source_ids[OTHER_BOARD], "posting_key": "other:1", "opening_id": opening,
         "version": "other", "present": False},
    ]


ORACLE_BOARD = "https://acme.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1"


def test_crawl_reads_details_only_for_requisitions_the_index_lacks(disposable_database, monkeypatch):
    listed, detail_reads = ["1", "2"], []

    def fetch(url, **_):
        if "recruitingCEJobRequisitions?" in url:
            return {"items": [{"TotalJobsCount": len(listed), "requisitionList": [{"Id": req} for req in listed]}]}
        req = url.split('Id="')[1].split('"')[0]
        detail_reads.append(req)
        return {"items": [{"Id": req, "Title": f"Analyst {req}", "ExternalDescriptionStr": "Model risk.",
                           "PrimaryLocation": "Austin, TX, United States", "PrimaryLocationCountry": "US"}]}

    monkeypatch.setattr(source_http, "fetch_json", fetch)
    monkeypatch.setattr(index_crawl, "refresh_due", lambda key, slot: False)
    with store.db(control=True) as conn:
        index_store.register_source(conn, "oracle", ORACLE_BOARD, "Acme", "workspace")
    crawl()
    assert sorted(detail_reads) == ["1", "2"]

    listed.append("3")
    detail_reads.clear()
    crawl(hours=12)
    assert detail_reads == ["3"]
    assert openings() == {"Analyst 1": "open", "Analyst 2": "open", "Analyst 3": "open"}


def test_crawl_lease_renews_while_a_source_write_runs(boards, monkeypatch):
    boards.rows[BOARD] = [listing(1)]
    upsert, locked = index_store.upsert_posting, []

    def upsert_while_renewing(conn, source_id, posting):
        with store.db(control=True) as other:
            other.execute("SET LOCAL lock_timeout = '1s'")
            locked.append(other.execute("""SELECT count(*) AS n FROM rolewatch_index.crawl_runs
                                           WHERE id NOT IN (SELECT id FROM rolewatch_index.crawl_runs
                                                            FOR UPDATE SKIP LOCKED)""").fetchone()["n"])
        return upsert(conn, source_id, posting)

    monkeypatch.setattr(index_store, "upsert_posting", upsert_while_renewing)
    crawl()
    assert locked == [0]
    assert openings() == {"Engineer 1": "open"}


def test_harvest_registers_valid_boards_and_skips_rejected_ones_for_the_same_crawl(boards, monkeypatch):
    from urllib.error import HTTPError

    from rolewatch import index_harvest

    board = "https://boards-api.greenhouse.io/v1/boards/{}/jobs".format
    boards.rows |= {board("newco"): [listing(1)], board("gone"): HTTPError(board("gone"), 404, "Not Found", {}, None),
                    board("broken"): ValueError("Not a board listing"), board("flaky"): TimeoutError()}
    captured = [f"https://job-boards.greenhouse.io/{slug}/jobs/1" for slug in ("acme", "newco", "gone", "broken")]
    captured += ["https://job-boards.greenhouse.io/flaky", "https://job-boards.greenhouse.io/newco/jobs/2"]

    monkeypatch.setattr(index_harvest, "captured_urls", lambda *_: iter(captured))
    assert index_harvest.run_harvest("CC-MAIN-2026-47") == {"greenhouse": {
        "candidates": 5, "known": 1, "validated": 1, "new": 1, "not_found": 1, "invalid": 1, "failed": 1}}
    assert index_rows("SELECT url,origin FROM rolewatch_index.sources WHERE origin='harvest'") == [
        {"url": board("newco"), "origin": "harvest"}]
    assert index_rows("SELECT url,reason FROM rolewatch_index.harvest_rejections ORDER BY url") == [
        {"url": board("broken"), "reason": "invalid"}, {"url": board("gone"), "reason": "not_found"}]
    # The worker never harvests a crawl twice.
    assert index_harvest.run_harvest("CC-MAIN-2026-47") is None

    # A resumed harvest of the same crawl reads only the board that failed transiently.
    boards.reads.clear()
    assert index_harvest.harvest("CC-MAIN-2026-47")["greenhouse"] == {
        "candidates": 5, "known": 2, "rejected_earlier": 2, "failed": 1, "new": 0}
    assert boards.reads == [board("flaky")]
    # A later crawl that sees a rejected board again reads it again.
    boards.reads.clear()
    index_harvest.harvest("CC-MAIN-2027-03")
    assert sorted(boards.reads) == [board("broken"), board("flaky"), board("gone")]


def test_harvest_registers_the_career_sites_a_workday_tenant_lists_without_reading_them(boards, monkeypatch):
    from rolewatch import index_harvest
    from rolewatch.boards import workday

    site = "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/{}/jobs".format
    captured = ["https://nvidia.wd5.myworkdayjobs.com/en-US/External/job/Engineer_JR1",
                "https://nvidia.wd5.myworkdayjobs.com/en-US/External"]
    probed = []

    def tenant_sites(urls):
        probed.extend(urls)
        yield "nvidia.wd5.myworkdayjobs.com", [site("External"), site("University")]

    monkeypatch.setattr(index_harvest, "captured_urls", lambda *_: iter(captured))
    monkeypatch.setattr(workday, "tenant_sites", tenant_sites)
    # A landing page alone names the tenant too.
    assert index_harvest.harvest("CC-MAIN-2026-47") == {"workday": {"candidates": 2, "validated": 2, "new": 2}}
    assert probed == captured[:1] and boards.reads == []  # One URL per host.
    assert index_rows("SELECT url,state FROM rolewatch_index.sources WHERE origin='harvest' ORDER BY url") == [
        {"url": site("External"), "state": "active"}, {"url": site("University"), "state": "active"}]


@pytest.fixture
def jobstream(boards, monkeypatch):
    """Register Arbetsförmedlingen's feed and serve its saved ads: a snapshot body, then one window per crawl."""
    from contextlib import contextmanager
    from io import BytesIO
    from pathlib import Path

    from rolewatch.boards import jobtech

    linked, other, unlinked = json.loads(
        (Path(__file__).parents[1] / "fixtures" / "employment_services.json").read_text())["jobtech"]["window"][:3]
    # The linked ad applies on Acme's board, which the boards fixture serves.
    linked = {**linked, "application_details": {**linked["application_details"], "url": f"{ACME_JOB}7"}}
    state = SimpleNamespace(linked=linked, other=other, unlinked=unlinked,
                            snapshot=json.dumps([linked, other, unlinked]).encode(), window=[])
    boards_fetch = source_http.fetch_json

    @contextmanager
    def snapshot(request, timeout):
        yield BytesIO(state.snapshot)

    def fetch(url, **options):
        if not url.startswith(jobtech.FEED):
            return boards_fetch(url, **options)
        if isinstance(state.window, Exception):
            raise state.window
        return state.window

    monkeypatch.setattr(source_http, "open_response", snapshot)
    monkeypatch.setattr(source_http, "fetch_json", fetch)
    with store.db(control=True) as conn:
        index_store.register_source(conn, "jobtech", jobtech.FEED, "Arbetsförmedlingen", "feed")
    return state


def feed_source():
    source, = index_rows("""SELECT last_complete_read,last_yield,consecutive_failures,state
                            FROM rolewatch_index.sources WHERE kind='jobtech'""")
    return source


def test_a_change_feed_first_reads_its_snapshot_into_openings_and_registers_the_boards_its_ads_link(jobstream):
    from rolewatch.boards import ats_lead
    from rolewatch.boards.common import plain

    jobstream.linked["application_details"]["url"] = "https://forenadecare.teamtailor.com/jobs/8848190-personlig"
    jobstream.snapshot = json.dumps([jobstream.linked, jobstream.other, jobstream.unlinked]).encode()
    original_slot = source_http.request_slot.get()
    crawl()
    assert source_http.request_slot.get() is original_slot
    assert openings() == {plain(ad["headline"]): "open" for ad in (jobstream.linked, jobstream.other, jobstream.unlinked)}
    board = ats_lead(jobstream.linked["application_details"]["url"])[0]
    assert index_rows("SELECT kind,url,origin FROM rolewatch_index.sources WHERE kind=%s", board["kind"]) == [
        {"kind": board["kind"], "url": board["url"], "origin": "feed"}]
    assert feed_source()["last_complete_read"] is not None and feed_source()["last_yield"] == 3


def test_feed_and_employer_postings_take_over_as_each_source_changes(jobstream, boards):
    from rolewatch.boards.common import plain

    boards.rows[BOARD] = [listing(1), listing(2)]
    crawl()
    assert openings()[plain(jobstream.linked["headline"])] == "open"

    employer = listing(7, absolute_url=f"{ACME_JOB}7")
    boards.rows[BOARD].append(employer)
    jobstream.window = [{**jobstream.linked, "headline": "Updated feed ad"}]
    crawl(12)
    assert openings()["Engineer 7"] == "open"
    assert "Updated feed ad" not in openings()

    boards.rows[BOARD].pop()
    jobstream.window = []
    crawl(24)
    assert openings()["Updated feed ad"] == "open"
    assert "Engineer 7" not in openings()

    boards.rows[BOARD].append(employer)
    jobstream.window = [{"id": jobstream.linked["id"], "removed": True}]
    crawl(36)
    assert openings()["Engineer 7"] == "open"
    boards.rows[BOARD].pop()
    jobstream.window = []
    crawl(48)
    assert openings()["Engineer 7"] == "closed"


@pytest.mark.parametrize("late", [None, "employer", "feed"])
def test_a_verified_direct_link_resolves_to_one_opening(jobstream, boards, late):
    from rolewatch.boards.common import plain

    title = plain(jobstream.other["headline"])
    url = jobstream.other["application_details"]["url"]
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.sources SET employer=%s WHERE url=%s",
                     (jobstream.other["employer"]["name"], BOARD))
    board_posting = listing(8, title=title, absolute_url=url)
    if late != "employer":
        boards.rows[BOARD] = [board_posting]
    if late == "feed":
        without_link = {**jobstream.other, "application_details": {}}
        jobstream.snapshot = json.dumps([jobstream.linked, without_link, jobstream.unlinked]).encode()
    crawl()
    if late:
        boards.rows[BOARD] = [board_posting]
        jobstream.window = [jobstream.other]
        crawl(12)

    assert index_rows("""SELECT v.posting->>'url' AS url, EXISTS (
                             SELECT FROM rolewatch_index.posting_presence p
                             JOIN rolewatch_index.sources s ON s.id=p.source_id
                             WHERE p.opening_id=o.id AND p.present AND s.kind='jobtech'
                         ) AS has_feed_copy FROM rolewatch_index.openings o
                         JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
                         WHERE o.title=%s AND o.state='open'""", title) == [{"url": url, "has_feed_copy": True}]


def test_a_feed_removal_keeps_other_live_ads_for_the_opening(jobstream):
    from rolewatch.boards.common import plain

    sibling = {**jobstream.linked, "id": str(int(jobstream.linked["id"]) + 1_000_000), "headline": "New feed copy"}
    jobstream.snapshot = json.dumps([jobstream.linked, sibling, jobstream.other, jobstream.unlinked]).encode()
    crawl()
    jobstream.window = [{"id": sibling["id"], "removed": True}]
    crawl(12)

    assert openings()[plain(jobstream.linked["headline"])] == "open"
    assert "New feed copy" not in openings()
    jobstream.window = [{"id": jobstream.linked["id"], "removed": True}]
    crawl(24)
    assert openings()[plain(jobstream.linked["headline"])] == "closed"


def test_a_change_feed_window_applies_changes_and_closes_the_ads_it_removes(jobstream):
    from rolewatch.boards.common import plain

    crawl()
    snapshot_read = feed_source()["last_complete_read"]
    jobstream.window = [{**jobstream.unlinked, "headline": "Renamed"}, {"id": jobstream.other["id"], "removed": True}]
    crawl(12)
    assert openings() == {plain(jobstream.linked["headline"]): "open", plain(jobstream.other["headline"]): "closed",
                          "Renamed": "open"}
    assert feed_source()["last_complete_read"] > snapshot_read and feed_source()["last_yield"] == 2


def test_a_failed_change_window_keeps_the_feeds_place_and_its_openings(jobstream):
    crawl()
    jobstream.window = []
    crawl(12)
    before, listed = feed_source(), openings()
    jobstream.window = OSError("Stream unavailable")
    crawl(24)
    assert openings() == listed
    assert feed_source() == {**before, "consecutive_failures": 1}
    step, = index_rows("""SELECT c.state FROM rolewatch_index.crawl_steps c JOIN rolewatch_index.crawl_runs r
                          ON r.id=c.run_id JOIN rolewatch_index.sources s ON s.id=c.source_id
                          WHERE s.kind='jobtech' AND r.slot=%s""", SLOT + timedelta(hours=24))
    assert step["state"] == "error"


def test_a_whole_snapshot_closes_the_ads_an_earlier_snapshot_cut_short_had_saved(jobstream, monkeypatch):
    from rolewatch.boards import jobtech
    from rolewatch.boards.common import plain

    monkeypatch.setattr(jobtech, "SNAPSHOT_BATCH", 1)
    whole = jobstream.snapshot
    jobstream.snapshot = whole[:-1]  # The download stops before the listing closes.
    crawl()
    assert set(openings().values()) == {"open"} and feed_source()["last_complete_read"] is None
    jobstream.snapshot = json.dumps([jobstream.linked, jobstream.unlinked]).encode()
    crawl(12)
    assert openings() == {plain(jobstream.linked["headline"]): "open", plain(jobstream.other["headline"]): "closed",
                          plain(jobstream.unlinked["headline"]): "open"}
    assert feed_source()["last_complete_read"] is not None
