import json
from concurrent.futures import CancelledError
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from rolewatch import (api, description_facts, index_crawl, index_facts, index_match, index_store, index_text, index_version,
                       screening_runs, store, workday_feed, worker)
from rolewatch.boards import workday
from rolewatch.eligibility import Settings
from rolewatch.config import LOCAL_WORKSPACE_ID
from rolewatch.posting_facts import PostingFacts
from tests.index_fixtures import BOARD, SLOT, WVU_SITES, claim, crawl, index_rows, list_posting, openings, workday_posting


def feed_row(requisition, title, seen, *, url_requisition=None, site="WVUH", listed=True):
    row = {"url": workday_posting(requisition, title, url_requisition=url_requisition, site=site)["url"],
           "title": title, "company": f"Wvu ({site})", "description": "Care for patients.",
           "requisition_id": requisition if listed else None, "fetched_at": seen.isoformat(),
           "locations": json.dumps([{"label": "Morgantown", "country_iso": "US", "is_primary": True}]),
           "raw": json.dumps({"remoteType": "On-site", "startDate": "2026-12-01"})}
    return row


def write_feed(path, rows):
    import pyarrow as pa
    import pyarrow.parquet as pq

    pq.write_table(pa.Table.from_pylist(rows), path, row_group_size=2)
    return path


@pytest.mark.parametrize("recovers", [True, False])
def test_search_uses_verified_evidence_only_after_the_crawl_succeeds(disposable_database, monkeypatch, recovers):
    row = feed_row("JR1", "Engineer", SLOT)
    row["raw"] = "{}"
    row["locations"] = json.dumps([{"label": "Remote Nationwide", "country_iso": "CA"}])
    site = {"kind": "workday", "url": WVU_SITES[0], "name": "WVU Medicine"}
    listed = workday_feed.posting(site, row, "JR1")
    with store.db(control=True) as conn:
        index_store.register_source(conn, "workday", site["url"], site["name"], "workday_feed")
        list_posting(conn, site["url"], listed, seen_at=SLOT)
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    settings = Settings(residence="BR", work_arrangements=["remote"])
    match, = index_match.match(None, {}, settings)
    posting = store.screening_posting(match["posting"])
    assert index_store.collected_posting(posting) is None
    assert index_store.collected_posting(posting) is None
    assert not index_rows("SELECT 1 FROM rolewatch_index.read_demand")
    assert description_facts.labels(posting) == ["Remote Nationwide"]

    description = "Remote workers must live in the United States."
    info = {"jobReqId": "JR1", "location": "Remote Nationwide", "title": "Engineer",
            "jobDescription": description, "jobRequisitionLocation": {"country": {"alpha2Code": "US"}}}
    mismatch = {"jobPostingInfo": {**info, "jobReqId": "JR2"}}
    last = {"jobPostingInfo": info} if recovers else workday.WorkdayRateLimited(listed["url"], 60, attempted=True)
    monkeypatch.setattr(workday, "fetch_json", Mock(side_effect=[mismatch, mismatch, last]))
    request = index_store.claim_workday_detail()
    assert index_store.claim_workday_detail() is None
    index_store.finish_workday_detail(request, throttled=0)
    for failures in (1, 2):
        index_crawl.collect_workday_details(lambda: None, lambda: False)
        assert index_store.collected_posting(posting) is None
        with store.db(control=True) as conn:
            assert conn.execute("UPDATE rolewatch_index.workday_details SET due_at=now() WHERE failures=%s",
                                (failures,)).rowcount == 1
    index_crawl.collect_workday_details(lambda: None, lambda: False)
    verified = index_store.collected_posting(posting)
    # The assessment identity changes only when verified evidence arrives.
    with store.db(control=True) as conn:
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'rolewatch:local')",
                     (LOCAL_WORKSPACE_ID,))
        store._initialize_workspace(conn, LOCAL_WORKSPACE_ID)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        page = store.screening_posting(match["posting"], conn=conn)[store.WORKDAY_PAGE]
    if not recovers:
        assert verified is None and page == "pending"
        return
    assert page == description_facts.read_key(verified)
    assert description_facts.labels(verified) == ["Remote Nationwide\nUS"]
    assert verified["description"] == description

    # A later search can apply the worker's answer only for the lifetime of the verified page.
    location, _ = index_match.fact_steps()
    key = description_facts.read_key(verified, description_facts.LOCATION_STEP)
    reading = description_facts.LocationReading(work_options=[dict(
        quote=description, mode="remote", countries=["US"], hiring_area=["US"], area_basis="hiring",
        area_quote=None, zone_quote=None, worksites=[], attendance=None, zone_words=None)])
    facts, _ = description_facts.facts_to_save(verified, reading, description_facts.LOCATION_STEP)
    store.save_posting_facts(location, key, facts)
    with store.db(control=True) as conn:
        assert not list(index_store.unread_versions(conn, location, 10))
        assert index_facts.coverage_counts(conn, location)["workday"]["on_demand"] == 1
    assert not index_match.match(None, {}, settings)
    assert index_match.match(None, {}, settings.model_copy(update={"residence": "US"}))
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.workday_details SET expires_at='epoch'")
    # Even an existing answer for the incomplete feed cannot stand in for the expired page.
    store.save_posting_facts(location, description_facts.read_key(posting, description_facts.LOCATION_STEP), facts)
    assert index_match.match(None, {}, settings)


def test_a_workday_file_saves_sightings_and_closes_what_three_files_in_a_row_leave_out(disposable_database, tmp_path):
    snapshot = datetime(2026, 12, 9, 1, tzinfo=UTC)
    site = {"kind": "workday", "url": WVU_SITES[0], "name": "WVU Medicine"}
    with store.db(control=True) as conn:
        index_store.register_source(conn, "workday", WVU_SITES[0], "WVU Medicine", "harvest")
        site["id"] = conn.execute("SELECT id FROM rolewatch_index.sources WHERE url=%s", (WVU_SITES[0],)).fetchone()["id"]
        crawled = {"nurse": workday_feed.posting(site, feed_row("JR26-51933", "Nurse", snapshot), "JR26-51933"),
                   "therapist": workday_feed.posting(site, feed_row("JR26-33311", "Therapist", snapshot), "JR26-33311"),
                   "engineer": workday_feed.posting(site, feed_row("R-2729682", "Engineer", snapshot), "R-2729682"),
                   "porter": workday_feed.posting(site, feed_row("JR26-1", "Porter", snapshot), "JR26-1"),
                   "cook": workday_feed.posting(site, feed_row("JR26-2", "Cook", snapshot), "JR26-2")}
        # Our reads saved these a day before the file, with text the file writes differently.
        for posting in crawled.values():
            list_posting(conn, WVU_SITES[0], {**posting, "description": "Care for patients in our words."})
        conn.execute("UPDATE rolewatch_index.posting_presence SET last_seen=%s", (snapshot - timedelta(days=1),))
        # Our own read found the porter gone after the snapshot, and saw the cook after it.
        conn.execute("UPDATE rolewatch_index.posting_presence SET present=false WHERE posting_key=%s",
                     (crawled["porter"]["key"],))
        conn.execute("UPDATE rolewatch_index.posting_presence SET last_seen=%s WHERE posting_key=%s",
                     (snapshot + timedelta(hours=1), crawled["cook"]["key"]))
        index_store._refresh_openings(conn, [row["id"] for row in conn.execute("SELECT id FROM rolewatch_index.openings")])
        versions = conn.execute("SELECT count(*) AS n FROM rolewatch_index.posting_versions").fetchone()["n"]

    # The file spells the registered site in lower case, which Workday ignores, so its rows save under that site.
    rows = [feed_row("JR26-51933", "Nurse", snapshot, site="wvuh"),
            # The engineer's URL adds a revision its requisition lacks. The therapist moved to the tenant's other site.
            feed_row("R-2729682", "Engineer", snapshot, url_requisition="R-2729682-1"),
            feed_row("JR26-33311", "Therapist", snapshot, site="Careers"),
            feed_row("JR26-1", "Porter", snapshot),
            # A row without a requisition is keyed by its URL ID.
            feed_row("JR26-77", "Pharmacist", snapshot, listed=False)]
    summary = workday_feed.import_file(write_feed(tmp_path / "workday.parquet", rows))
    assert summary | {"snapshot_at": None} == {
        "sites": 2, "new_sites": 1, "rows": 5, "seen": 4, "skipped": 1, "new_openings": 1, "new_versions": 3,
        "new_sources": 0, "new_candidates": 1, "feed_closed": 0, "feed_reopened": 0, "sites_below_drop_guard": 0,
        "snapshot_at": None}
    presence = {row["posting_key"].rsplit(":", 1)[1]: row for row in index_rows("""
        SELECT p.posting_key,p.present,p.feed_missing_since,s.url FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.sources s ON s.id=p.source_id WHERE s.url=%s""", WVU_SITES[0])}
    # The therapist is a candidate on its old site, and its opening stays open through the other site.
    assert {key: (row["present"], row["feed_missing_since"]) for key, row in presence.items()} == {
        "jr26-51933": (True, None), "jr26-33311": (True, snapshot), "r-2729682": (True, None),
        "jr26-1": (False, None), "jr26-2": (True, None), "jr26-77": (True, None)}
    assert openings() == {"Nurse": "open", "Therapist": "open", "Engineer": "open", "Porter": "closed",
                          "Cook": "open", "Pharmacist": "open"}
    # Newer rows replace the text our reads saved (nurse, engineer), and the moved therapist gets a version on its new
    # site.
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.posting_versions")[0]["n"] == versions + 4
    assert index_rows("SELECT url,feed_read_at FROM rolewatch_index.sources WHERE kind=%s ORDER BY url", "workday") == [
        {"url": WVU_SITES[1], "feed_read_at": snapshot}, {"url": WVU_SITES[0], "feed_read_at": snapshot}]

    # Our crawl lists the pharmacist and reuses the file's posting without reading its details again.
    (pharmacist,) = index_rows("""SELECT v.posting FROM rolewatch_index.posting_versions v
                                  JOIN rolewatch_index.openings o ON o.id=v.opening_id WHERE o.title='Pharmacist'""")
    pharmacist = pharmacist["posting"]
    assert pharmacist["raw"].keys().isdisjoint(("title", "url", "applyUrl"))
    assert pharmacist["raw"]["first_published"] == "2026-12-01"
    assert pharmacist["application_url"] == pharmacist["url"] + "/apply"
    index_store.record_source_read(claim(SLOT), site, [pharmacist], complete=False, fetched=set())

    # The next day's file, with the same text, only sights the postings again, and updates the pharmacist.
    later = snapshot + timedelta(days=1)
    day2 = [{**row, "fetched_at": later.isoformat()} for row in rows]
    day2[-1] |= {"description": "Care for patients. Remote from Brazil.",
                 "fetched_at": (datetime.now(UTC) + timedelta(minutes=1)).isoformat()}
    workday_feed.import_file(write_feed(tmp_path / "day2.parquet", day2))
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.posting_versions")[0]["n"] == versions + 5
    # The porter stays closed though the file still lists it: only our reads reopen a posting.
    assert openings()["Porter"] == "closed"

    # A file leaving out most of a site's postings reads nothing there: no candidates, and the site stays unread.
    summary = workday_feed.import_file(write_feed(tmp_path / "next.parquet", [feed_row(
        "JR26-77", "Pharmacist", later + timedelta(days=1), listed=False)]))
    assert (summary["new_candidates"], summary["sites_below_drop_guard"]) == (0, 1)
    # The newest row of the last file that read the site, the pharmacist's, marks that file.
    assert index_rows("SELECT feed_read_at FROM rolewatch_index.sources WHERE url=%s", WVU_SITES[0]) == [
        {"feed_read_at": datetime.fromisoformat(day2[-1]["fetched_at"])}]

    # The third file in a row to leave the therapist out of its old site closes that sighting; the other site keeps
    # its opening open. The cook, left out since the second file, closes with the fourth, and only once although the
    # fourth file is imported again. The fourth carries the nurse's row over from the third, so its oldest row is no
    # newer than the third file's.
    def misses():
        return {row["posting_key"].rsplit(":", 1)[1]: (row["present"], row["feed_misses"]) for row in index_rows("""
            SELECT p.posting_key,p.present,p.feed_misses FROM rolewatch_index.posting_presence p
            JOIN rolewatch_index.sources s ON s.id=p.source_id
            WHERE s.url=%s AND p.posting_key ~ '(33311|jr26-2)$'""", WVU_SITES[0])}

    def day(days, extra=(), carried=None):
        # The files follow the pharmacist's row, which is newer than our own crawl.
        at = datetime.fromisoformat(day2[-1]["fetched_at"]) + timedelta(days=days - 2)
        dated = [{**row, "fetched_at": at.isoformat()} for row in [*rows, *extra]]
        if carried is not None:
            dated[0]["fetched_at"] = (at - timedelta(days=days - carried)).isoformat()
        return write_feed(tmp_path / f"day{days}.parquet", dated)

    workday_feed.import_file(day(3))
    # An older file imported later lists the cook, which keeps the misses the newer files counted.
    workday_feed.import_file(day(2.5, [feed_row("JR26-2", "Cook", snapshot)]))
    assert misses() == {"jr26-33311": (False, 3), "jr26-2": (True, 2)}
    assert openings()["Therapist"] == "open"
    assert workday_feed.import_file(day(4, carried=3))["feed_closed"] == 1
    assert workday_feed.import_file(day(4, carried=3))["feed_closed"] == 0
    assert misses() == {"jr26-33311": (False, 3), "jr26-2": (False, 3)}
    assert openings()["Cook"] == "closed"
    # An older file imported later lists the cook without reopening it. A newer one reopens it, with its saved text
    # when the row has none, and the therapist on its old site with the row's text, while the porter our own read
    # closed stays closed.
    cook = feed_row("JR26-2", "Cook", snapshot) | {"description": None}
    therapist = feed_row("JR26-33311", "Therapist", snapshot) | {"description": "Treat patients at home."}
    assert workday_feed.import_file(day(3.5, [cook]))["feed_reopened"] == 0
    # Nor does a row without text reopen it while retention has trimmed its saved text.
    trim = """UPDATE rolewatch_index.posting_versions v SET posting=CASE WHEN %s THEN posting||'{"trimmed":"excerpt"}'
              ELSE posting-'trimmed' END FROM rolewatch_index.openings o WHERE o.title='Cook'
              AND (v.opening_id,v.version)=(o.id,o.current_version)"""
    with store.db(control=True) as conn:
        conn.execute(trim, (True,))
    assert workday_feed.import_file(day(4.5, [cook]))["feed_reopened"] == 0
    with store.db(control=True) as conn:
        conn.execute(trim, (False,))
    assert workday_feed.import_file(day(5, [cook, therapist]))["feed_reopened"] == 1
    assert misses() == {"jr26-33311": (True, 0), "jr26-2": (True, 0)}
    assert index_rows("""SELECT v.description_digest FROM rolewatch_index.posting_presence p
                         JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
                         JOIN rolewatch_index.sources s ON s.id=p.source_id
                         WHERE s.url=%s AND p.posting_key ~ '33311$'""", WVU_SITES[0]) == [
        {"description_digest": index_text.digest("Treat patients at home.")}]
    assert (openings()["Cook"], openings()["Porter"]) == ("open", "closed")


def test_the_workday_file_imports_apart_and_resumes_where_a_stopped_worker_left_it(disposable_database, monkeypatch, tmp_path):
    from threading import Event

    seen = datetime(2026, 12, 9, tzinfo=UTC)
    # Two row groups: the nurse and the porter, then the cook.
    path = write_feed(tmp_path / "workday.parquet", [feed_row("JR26-51933", "Nurse", seen),
                                                     feed_row("JR26-1", "Porter", seen), feed_row("JR26-2", "Cook", seen)])
    file = {"published": "2026-12-09T00:00:00Z", "url": "https://example.test/jobs.parquet", "sha256": "abc"}
    checks = []
    monkeypatch.setenv("ROLEWATCH_WORKDAY_FEED", "on")
    monkeypatch.setattr(workday_feed, "latest_file", lambda: checks.append(1) or file)
    monkeypatch.setattr(workday_feed, "download", lambda *_: path)
    monkeypatch.setattr(workday_feed, "_checked_at", None)
    # A worker a deploy is stopping still holds the file, which saved its first row group: the next worker checks
    # again a minute later, not an hour.
    with store.db(control=True) as conn:
        conn.execute("""INSERT INTO rolewatch_index.feed_files (dataset,published,url,sha256,saved_groups)
                        VALUES ('stapply_workday','2026-12-09','x','abc',1)""")
    now = datetime.now(UTC)
    for minutes in (0, 0.5, 1):
        assert workday_feed.feed_tick(now=now + timedelta(minutes=minutes)) is None
    assert len(checks) == 2
    # It releases the file within its drain. The next worker that stops while its import's process still downloads
    # releases it too, and that process stops with it.
    index_rows("UPDATE rolewatch_index.feed_files SET started_at='epoch' RETURNING id")
    stopping = Event()
    stopping.set()
    token = store._worker_stopping.set(stopping)
    with pytest.raises(CancelledError):
        workday_feed.feed_tick(now=now + timedelta(minutes=2))
    store._worker_stopping.reset(token)
    assert index_rows("SELECT started_at='epoch' AS released FROM rolewatch_index.feed_files") == [{"released": True}]
    # A download that fails as the worker stops is a stop too, so the file is released rather than held for hours.
    stopping = Event()

    class FailsAsWorkerStops:
        returncode = None

        def __init__(self, *_args, **_kwargs):
            pass

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            stopping.set()
            self.returncode = 1

    monkeypatch.setattr(workday_feed.subprocess, "Popen", FailsAsWorkerStops)
    token = store._worker_stopping.set(stopping)
    with pytest.raises(CancelledError):
        workday_feed.feed_tick(now=now + timedelta(hours=1, minutes=3))
    store._worker_stopping.reset(token)
    assert index_rows("SELECT started_at='epoch' AS released FROM rolewatch_index.feed_files") == [{"released": True}]
    # A child that fails as the database refuses connections, so the release is refused too, still alerts, and its
    # lease lapses for a later check instead of holding the file for hours.
    events, opened, refused = [], workday_feed.db, Event()

    def fails_as_connections_run_out(child, timeout=None):
        refused.set()
        child.returncode = 1

    def refusing(**kwargs):
        if refused.is_set():
            raise psycopg.OperationalError("too many clients")
        return opened(**kwargs)

    monkeypatch.setattr(FailsAsWorkerStops, "wait", fails_as_connections_run_out)
    monkeypatch.setattr(workday_feed, "db", refusing)
    monkeypatch.setattr(workday_feed, "event", lambda name, **_: events.append(name))
    assert workday_feed.feed_tick(now=now + timedelta(hours=2, minutes=3)) is None
    assert events == ["workday_feed_failed"]
    assert index_rows("SELECT started_at>'epoch' AS leased FROM rolewatch_index.feed_files") == [{"leased": True}]
    monkeypatch.setattr(workday_feed, "db", opened)
    index_rows("UPDATE rolewatch_index.feed_files SET started_at=now()-%s RETURNING id", workday_feed.LEASE)
    # A worker whose lapsed lease another worker takes over stops its import and leaves the new holder's claim alone.
    def taken_over(child, timeout=None):
        index_rows("UPDATE rolewatch_index.feed_files SET started_at=clock_timestamp() RETURNING id")

    monkeypatch.setattr(FailsAsWorkerStops, "wait", taken_over)
    monkeypatch.setattr(FailsAsWorkerStops, "terminate", lambda child: setattr(child, "returncode", -15), raising=False)
    monkeypatch.setattr(workday_feed, "RENEW_SECONDS", 0)
    events.clear()
    assert workday_feed.feed_tick(now=now + timedelta(hours=3, minutes=3)) is None
    assert events == ["workday_feed_lost"]
    assert index_rows("SELECT started_at>'epoch' AS held FROM rolewatch_index.feed_files") == [{"held": True}]
    index_rows("UPDATE rolewatch_index.feed_files SET started_at=now()-%s RETURNING id", workday_feed.LEASE)
    # A local file can't move a dataset file's checkpoint: a file ID imports only the file it names.
    with pytest.raises(SystemExit):
        workday_feed.main([str(path), "--file-id", "1"])
    # The next worker resumes after the saved row group: only the cook is new. Its import runs here in the test's own
    # process, where the download can be faked.
    def import_here(claim, summary_path):
        workday_feed.main(["--file-id", str(claim["id"]), "--summary", str(summary_path)])
        return json.loads(summary_path.read_text())

    monkeypatch.setattr(workday_feed, "_import_apart", import_here)
    assert workday_feed.feed_tick(now=now + timedelta(hours=4, minutes=3))["new_openings"] == 1
    # A reclaim takes the manifest's current link for the file, so a moved file still downloads.
    assert index_rows("SELECT finished_at IS NOT NULL AS done,saved_groups,url FROM rolewatch_index.feed_files") == [
        {"done": True, "saved_groups": 2, "url": file["url"]}]


def test_workday_crawl_reconciles_feed_candidates_with_one_board_read(disposable_database, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_WORKDAY_FEED", "on")
    reading_board = Event()
    exact = Mock(side_effect=lambda *_: None if reading_board.wait(5) else pytest.fail("Exact check blocked board reads"))
    monkeypatch.setattr(index_crawl, "ADAPTERS", {"workday": SimpleNamespace(read_changes=None, fetch_detail=exact)})
    live = [workday_posting("JR1", "Nurse"), workday_posting("JR2", "Therapist")]
    with store.db(control=True) as conn:
        index_store.register_source(conn, "workday", WVU_SITES[0], "WVU Medicine", "harvest")
        for posting in [*live, workday_posting("JR3", "Porter")]:
            list_posting(conn, WVU_SITES[0], posting)
        index_store.register_source(conn, "workday", WVU_SITES[1], "WVU Medicine", "harvest")
        doctor = list_posting(conn, WVU_SITES[1], workday_posting("JR4", "Doctor", site="Careers"))
        conn.execute("UPDATE rolewatch_index.sources SET feed_read_at=now() WHERE url=%s", (WVU_SITES[1],))
        conn.execute("UPDATE rolewatch_index.posting_presence SET feed_missing_since=now()")
        conn.execute("UPDATE rolewatch_index.posting_presence SET check_due_at=now() WHERE opening_id=%s", (doctor,))

    def read_board(_, *, outcomes):
        outcomes["started"] = datetime.now(UTC)
        reading_board.set()
        return live

    board = Mock(side_effect=read_board)
    monkeypatch.setattr(index_crawl, "read_source", board)
    crawl(scope="workday")
    assert [call.args[0]["url"] for call in board.call_args_list] == [WVU_SITES[0]]
    assert [call.args[0]["url"] for call in exact.call_args_list] == [WVU_SITES[1]]
    assert openings() == {"Nurse": "open", "Therapist": "open", "Porter": "closed", "Doctor": "closed"}
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.posting_presence WHERE feed_missing_since IS NOT NULL"
                      ) == [{"n": 0}]


def test_unreached_workday_board_gets_exact_checks_only_for_postings_still_due(disposable_database, monkeypatch):
    checked = Event()
    still_due, seen_again = workday_posting("JR1", "Nurse"), workday_posting("JR2", "Therapist")
    with store.db(control=True) as conn:
        index_store.register_source(conn, "workday", WVU_SITES[0], "WVU Medicine", "harvest")
        for posting in (still_due, seen_again):
            list_posting(conn, WVU_SITES[0], posting)
        conn.execute("UPDATE rolewatch_index.posting_presence SET feed_missing_since=now(),check_due_at=now()")

    select = index_store.due_closure_candidates

    def select_then_see_posting(conn, limit):
        candidates = select(conn, limit)
        assert len(candidates) == 2
        list_posting(conn, WVU_SITES[0], seen_again)
        return candidates

    def exact(source, path):
        assert source["url"] == WVU_SITES[0] and path.endswith("Nurse_JR1")
        checked.set()
        return None

    def unreached(boards, *_args, **_kwargs):
        assert [source["url"] for source in boards] == [WVU_SITES[0]]
        assert checked.wait(5), "The selected board's due check waited for the next slot"
        return iter(())

    monkeypatch.setattr(index_crawl, "ADAPTERS", {"workday": SimpleNamespace(read_changes=None, fetch_detail=exact)})
    monkeypatch.setattr(index_crawl, "read_lanes", unreached)
    monkeypatch.setattr(index_store, "due_closure_candidates", select_then_see_posting)
    crawl(scope="workday")
    assert openings() == {"Nurse": "closed", "Therapist": "open"}
    assert index_rows("SELECT summary FROM rolewatch_index.crawl_runs")[0]["summary"]["left_unread"] == 1


@pytest.mark.parametrize("exact_live", [False, True])
@pytest.mark.parametrize("order", ["stale_board_last", "fresh_board_last", "stale_exact_last"])
def test_workday_board_read_and_exact_check_keep_the_newer_result(disposable_database, monkeypatch, exact_live, order):
    nurse, porter = workday_posting("JR1", "Nurse"), workday_posting("JR2", "Porter")
    also_close_an_unlisted_job = exact_live and order == "stale_board_last"
    with store.db(control=True) as conn:
        index_store.register_source(conn, "workday", WVU_SITES[0], "WVU Medicine", "harvest")
        list_posting(conn, WVU_SITES[0], nurse)
        conn.execute("UPDATE rolewatch_index.posting_presence SET feed_missing_since=now(),check_due_at=now()")
        if also_close_an_unlisted_job:
            list_posting(conn, WVU_SITES[0], workday_posting("JR3", "Cook"))
        row = conn.execute("SELECT id,kind,url,employer AS name FROM rolewatch_index.sources").fetchone()

    def save_board(started):
        index_crawl.save_read(claim(SLOT), row, 0, [porter] if exact_live else [porter, nurse], None,
                              {"started": started, "gone": [nurse["key"]] if exact_live else []})

    def fetch_detail(*_):
        if order == "stale_exact_last":
            save_board(datetime.now(UTC))
        return {**nurse, "id": "JR1", "jobPostingInfo": {}} if exact_live else None

    monkeypatch.setattr(index_crawl, "ADAPTERS", {"workday": SimpleNamespace(fetch_detail=fetch_detail)})
    started = datetime.now(UTC)
    index_crawl.check_closure_candidates(lambda: None, lambda: False)
    if order != "stale_exact_last":
        assert openings()["Nurse"] == ("open" if exact_live else "closed")
        save_board(started if order == "stale_board_last" else datetime.now(UTC))
    nurse_open = exact_live if order == "stale_board_last" else not exact_live
    expected = {"Nurse": "open" if nurse_open else "closed", "Porter": "open"}
    if also_close_an_unlisted_job:
        expected["Cook"] = "closed"
    assert openings() == expected


def test_a_candidate_a_workspace_needs_is_checked_first_and_shows_may_be_closed_until_then(disposable_database, monkeypatch):
    snapshot = datetime(2026, 12, 9, 1, tzinfo=UTC)
    with store.db(control=True) as conn:
        index_store.register_source(conn, "workday", WVU_SITES[0], "WVU Medicine", "harvest")
        nurse = list_posting(conn, WVU_SITES[0], workday_posting("JR26-51933", "Nurse"))
        therapist = list_posting(conn, WVU_SITES[0], workday_posting("JR26-33311", "Therapist"))
        conn.execute("UPDATE rolewatch_index.posting_presence SET feed_missing_since=%s", (snapshot,))
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'rolewatch:local')",
                     (LOCAL_WORKSPACE_ID,))
        store._initialize_workspace(conn, LOCAL_WORKSPACE_ID)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                        VALUES ('nurse','Nurse','WVU Medicine','https://example.test/job','v1','{"raw":{}}')""")
        conn.execute("INSERT INTO index_job_openings(job_id,opening_id) VALUES ('nurse',%s)", (nurse,))
        assert api.job_detail(conn, "nurse")["may_be_closed"]
    with store.db(control=True) as conn:
        index_store.request_closure_checks(conn)
    pages = {"Nurse": None, "Therapist": {"id": "JR26-33311", "title": "Therapist", "url": workday_posting(
        "JR26-33311", "Therapist")["url"], "description": "Care for patients.", "jobPostingInfo": {}}}
    checked = []

    def read_page(_source, path):
        checked.append(title := path.rsplit("/", 1)[1].split("_")[0])
        if title == "Nurse" and restore_on_read:
            with store.db(control=True) as conn:
                conn.execute("UPDATE rolewatch_index.posting_presence SET feed_missing_since=%s WHERE opening_id=%s",
                             (snapshot + timedelta(hours=1), nurse))
        return pages[title]

    restore_on_read = True
    monkeypatch.setattr(index_crawl, "ADAPTERS", {"workday": SimpleNamespace(fetch_detail=read_page)})
    monkeypatch.setattr(index_crawl, "CLOSURE_CHECKS_PER_RUN", 1)
    # The inbox job's candidate is due a check. The other is next when that one is settled.
    assert index_crawl.check_closure_candidates(lambda: None, lambda: False) == {
        "checked_live": 0, "checked_closed": 0}
    assert checked == ["Nurse"] and openings()["Nurse"] == "open"
    assert index_rows("""SELECT feed_missing_since,check_due_at IS NOT NULL AS due
                         FROM rolewatch_index.posting_presence WHERE opening_id=%s""", nurse) == [
        {"feed_missing_since": snapshot + timedelta(hours=1), "due": True},
    ]
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.posting_presence SET feed_missing_since=%s WHERE opening_id=%s",
                     (snapshot + timedelta(days=1), nurse))
        index_store.request_closure_checks(conn, [therapist])
    checked.clear()
    restore_on_read = False
    assert index_crawl.check_closure_candidates(lambda: None, lambda: False) == {
        "checked_live": 0, "checked_closed": 1}
    assert checked == ["Nurse"]
    assert index_crawl.check_closure_candidates(lambda: None, lambda: False) == {
        "checked_live": 1, "checked_closed": 0}
    assert openings() == {"Nurse": "closed", "Therapist": "open"}
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.posting_presence WHERE feed_missing_since IS NOT NULL"
                      ) == [{"n": 0}]
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        assert not api.job_detail(conn, "nurse")["may_be_closed"]
        # An application shows when its posting closed.
        conn.execute("UPDATE jobs SET status='Submitted' WHERE id='nurse'")
        assert api.job_detail(conn, "nurse")["posting_closed_at"] is not None
    # Merged while open into an opening that later closed: the date follows the merge.
    with store.db(control=True) as conn:
        closed = conn.execute("""UPDATE rolewatch_index.openings SET state='merged',closed_at=NULL,
                                 merged_into=(SELECT id FROM rolewatch_index.openings WHERE title='Therapist')
                                 WHERE id=%s RETURNING merged_into""", (nurse,)).fetchone()["merged_into"]
        conn.execute("""UPDATE rolewatch_index.openings SET state='closed',closed_at='2026-12-01' WHERE id=%s""",
                     (closed,))
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        assert api.job_detail(conn, "nurse")["posting_closed_at"].date().isoformat() == "2026-12-01"


def test_workday_hold_recovers_a_trimmed_listing_and_never_surfaces_unverified_results(workspace_database, monkeypatch):
    listing = {**workday_posting("JR1", "Engineer"), "location": "Virtual, Georgia, United States of America"}
    old = index_version.posting_version("workday", listing)
    current = {**listing, "description": "Build production systems."}
    version = index_version.posting_version("workday", current)
    alias = "greenhouse:acme:42"
    workspace_posting = store.stored_posting({**listing, "key": alias, index_version.INDEX_BOARD_VERSION: old})
    job_id = store.posting_id(workspace_posting)
    with store.db(control=True) as conn:
        index_store.register_source(conn, "workday", WVU_SITES[0], "WVU Medicine", "harvest")
        index_store.register_source(conn, "greenhouse", BOARD, "Acme", "harvest")
        list_posting(conn, BOARD, {**listing, "key": alias, "url": "https://job-boards.greenhouse.io/acme/jobs/42"})
        opening = list_posting(conn, WVU_SITES[0], current)
        conn.execute("INSERT INTO rolewatch_index.workday_details(version) VALUES (%s)", (old,))

    with store.db() as conn:
        store.save_profile(conn, {"facts": [], "languages": [],
                                  "criteria": {"residence": "BR", "work_arrangements": ["remote"]}})
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,status)
                        SELECT id,%(title)s,%(company)s,%(url)s,id,%(posting)s,status
                        FROM (VALUES (%(id)s,'Not applied yet'),('saved','Submitted')) AS j(id,status)""",
                     listing | {"id": job_id, "posting": Jsonb(workspace_posting)})
        conn.execute("INSERT INTO index_job_openings(job_id,opening_id,ranked) VALUES (%s,%s,true),('saved',%s,true)",
                     (job_id, opening, opening))
        legacy = {"outcome": "needs_review", "location_scope": "unknown", "uncertainties": [
            "We couldn’t verify the employer’s posting. Confirm the job is still open and accepts your location.",
        ]}
        conn.execute("""INSERT INTO assessments(version,job_id,state,input,result)
                        SELECT id,id,'complete',%s,%s FROM jobs""",
                     (Jsonb({"posting": {index_version.INDEX_BOARD_VERSION: old}}), Jsonb(legacy)))
        # A legacy workspace can keep a different, still-live ATS key for the same job.
        for source_version in (None, old, version):
            material = store.screening_posting(
                {**workspace_posting, index_version.INDEX_BOARD_VERSION: source_version}, conn=conn)
            assert (material["key"], workday.native_key(material)) == (alias, listing["key"])
            assert material[store.WORKDAY_PAGE] == "pending"
            if source_version is None:
                assert index_store.collected_posting(material) is None

    client = TestClient(api.app)

    def jobs_in(queue):
        response = client.get("/api/jobs/browse", params={"queue": queue})
        assert response.status_code == 200, response.text
        return [job["id"] for job in response.json()["jobs"]]

    def screen(graph, expected):
        with store.db(control=True) as conn:
            task, = screening_runs.claim_assessments(conn, uuid4())
        assert task["job_id"] == job_id
        assert task["input"]["posting"]["description"] == expected["description"]
        worker.assess(task, graph)

    assert jobs_in("review") == []
    worker.maintain_workspace()
    with store.db() as conn:
        conn.execute("""INSERT INTO assessments(version,job_id,state,input,result) VALUES
                        ('previous',%s,'complete','{}','{"outcome":"strong","location_scope":"eligible"}')""", (job_id,))
        conn.execute("UPDATE jobs SET previous_assessment_version='previous' WHERE id=%s", (job_id,))
    assert jobs_in("review") == []  # An earlier eligible result cannot stand in for the new listing.

    graph = Mock()
    screen(graph, current)
    graph.invoke.assert_not_called()
    with store.db(control=True) as conn:
        conn.execute("""UPDATE rolewatch_index.workday_details SET due_at=NULL,failures=3,expires_at='epoch'
                        WHERE version=%s""", (version,))
    worker.maintain_workspace()

    info = {"jobReqId": "JR1", "title": listing["title"], "location": listing["location"],
            "remoteType": "Flexible", "jobDescription": current["description"],
            "jobRequisitionLocation": {"descriptor": "USA-GA", "country": {"alpha2Code": "US"}}}
    fetch = Mock(return_value={"jobPostingInfo": info})
    monkeypatch.setattr(workday, "fetch_json", fetch)
    monkeypatch.setattr(description_facts, "extract", lambda *_: (PostingFacts(), {}))

    def fetch_and_resume():
        index_crawl.collect_workday_details(lambda: None, lambda: False)
        worker.maintain_workspace()
        assert jobs_in("review") == []

    fetch_and_resume()
    assert fetch.call_count == 1
    assert index_rows("SELECT version,failures FROM rolewatch_index.workday_details") == [{"version": version, "failures": 0}]
    # Reopening the same assessment must work if the page expires before it runs and then reloads unchanged.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.workday_details SET expires_at='epoch'")
    screen(graph, current)
    graph.invoke.assert_not_called()
    fetch_and_resume()

    latest = {**current, "description": "Maintain production systems."}

    def replace_during_screening(*args, **kwargs):
        with store.db(control=True) as conn:
            list_posting(conn, WVU_SITES[0], latest)
        return {"result": {"outcome": "strong", "location_scope": "eligible"}}

    screen(SimpleNamespace(invoke=replace_during_screening), current)
    assert jobs_in("review") == []
    worker.maintain_workspace()
    screen(graph, latest)
    graph.invoke.assert_not_called()
    fetch.return_value = {"jobPostingInfo": {**info, "jobDescription": latest["description"]}}
    fetch_and_resume()
    screen(worker.SCREENING_GRAPH, latest)
    assert jobs_in("review") == []
    assert jobs_in("screened_out") == [job_id]
    assert jobs_in("applications") == ["saved"]
