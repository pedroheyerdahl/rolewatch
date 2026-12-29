import json
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager, nullcontext, suppress
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier, BoundedSemaphore, BrokenBarrierError, Event
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError
from uuid import UUID, uuid4

import pytest
import zstandard
from fastapi.testclient import TestClient
from psycopg.errors import InsufficientPrivilege, QueryCanceled
from psycopg.types.json import Jsonb

from rolewatch import (ai_steps, api, api_jobs, api_profile, closure_audit, description_facts, employer, employer_names, graph,
                       guest_preview, index_crawl, index_dedup, index_match, index_openings, index_retention,
                       index_sources, index_store, index_text, index_version, index_work, job_store, paid_usage,
                       read_reuse, screening_runs, source_http, stops, store, workspace_store)
from rolewatch.ai_steps import digests
from rolewatch.boards import ats_lead
from rolewatch.collector import BoardRead, PartialBoardRead, collect
from rolewatch.config import INDEX_SUBJECT, INDEX_WORKSPACE_ID, LOCAL_WORKSPACE_ID
from rolewatch.evals.targets import screening
from rolewatch.index_match import ensure_search_indexes
from rolewatch.posting_facts import Claim, Fact, PostingFacts, WorkOption
from tests.index_fixtures import (ACME_JOB, BOARD, OTHER_BOARD, SLOT, WVU_SITES, claim, crawl, index_posting,
                                  index_postings, index_rows, list_posting, listing, openings, workday_posting)
from tests.saved_feeds import ATS_FEEDS, saved_feed
from tests.search_fixtures import ingest_fixture


def sightings():
    """When each opening's posting was last seen, and the transaction that last wrote its row."""
    return {row.pop("title"): row for row in index_rows(f"""
        SELECT o.title,{index_openings.LAST_SEEN} AS last_seen,p.xmin::text AS written
        FROM rolewatch_index.posting_presence p JOIN rolewatch_index.sources s ON s.id=p.source_id
        JOIN rolewatch_index.openings o ON o.id=p.opening_id""")}


def test_crawl_opens_versions_and_closes_only_after_a_complete_read(boards):
    listed = listing(2, first_published="2026-11-01", data_compliance=[{"type": "gdpr"}])
    boards.rows[BOARD] = [listing(1), listed]
    crawl()
    assert openings() == {"Engineer 1": "open", "Engineer 2": "open"}

    boards.rows[BOARD] = [listing(1, content="Build streaming pipelines."),
                         {**listed, "metadata": [{"name": "Workplace Type", "value": "Remote"}]}]
    crawl(12)
    versions = index_rows("""SELECT o.title,v.posting,v.facts AS board_facts,v.embedding_key,v.read_digest,o.published_at
                             FROM rolewatch_index.posting_versions v
                             JOIN rolewatch_index.openings o ON o.id=v.opening_id""")
    assert Counter(row["title"] for row in versions) == {"Engineer 1": 2, "Engineer 2": 2}
    before, after = [row for row in versions if row["title"] == "Engineer 2"]
    assert before["board_facts"] != after["board_facts"]
    assert before["embedding_key"] == after["embedding_key"] and before["read_digest"] == after["read_digest"]
    assert all("data_compliance" not in row["posting"]["raw"] and row["published_at"] == datetime(2026, 11, 1, tzinfo=UTC)
               for row in (before, after))

    reads = boards.reads.count(BOARD)
    before = sightings()["Engineer 2"]
    crawl(24)
    assert boards.reads.count(BOARD) == reads + 1
    seen = sightings()["Engineer 2"]
    # One date on the source says the board still lists them all, so an unchanged posting is not written again.
    assert seen["last_seen"] > before["last_seen"] and seen["written"] == before["written"]

    boards.rows[BOARD] = OSError("Board unavailable")
    crawl(36)
    assert openings() == {"Engineer 1": "open", "Engineer 2": "open"}
    source, = index_rows("SELECT consecutive_failures,state FROM rolewatch_index.sources WHERE url=%s", BOARD)
    assert source == {"consecutive_failures": 1, "state": "active"}

    boards.rows[BOARD] = [listing(1, content="Build streaming pipelines.")]
    crawl(48)
    assert openings() == {"Engineer 1": "open", "Engineer 2": "closed"}
    assert sightings()["Engineer 2"]["last_seen"] == seen["last_seen"]
    source, = index_rows("SELECT consecutive_failures,last_yield FROM rolewatch_index.sources WHERE url=%s", BOARD)
    assert source == {"consecutive_failures": 0, "last_yield": 1}


def test_concurrent_boards_advance_the_revision_only_when_the_last_posting_closes(boards):
    workspace, _ = workspace_store.provision_workspace("user_reader", "reader@example.test")
    with store.db(control=True) as conn:
        opening = list_posting(conn, BOARD, index_posting(1))
        alternate = list_posting(conn, OTHER_BOARD, index_posting(2))
        assert index_openings.merge_openings(conn, alternate, opening, "model", {})
        conn.execute("""INSERT INTO jobs(workspace_id,id,title,company,url,current_version,posting,opening_id)
                        VALUES (%s,'job','Engineer','Acme','https://example.test','v1','{}',%s)""", (workspace, opening))

    ready = Barrier(2, timeout=10)

    def close(key):
        with store.db(control=True) as conn:
            conn.execute("UPDATE rolewatch_index.posting_presence SET present=false WHERE posting_key=%s", (key,))
            ready.wait()
            return index_openings.refresh_openings(conn, [opening])

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(close, ("custom:1", "custom:2"))) == [0, 1]
    with store.bind_workspace(workspace), store.db() as conn:
        assert conn.execute("SELECT revision FROM inbox_revision").fetchone() == {"revision": 1}


def test_closure_audit_reads_boards_again_and_saves_a_weekly_scorecard_of_wrong_opens_and_closes(boards):
    boards.rows[BOARD] = [listing(1), listing(2), listing(3)]
    crawl()
    boards.rows[BOARD] = [listing(1), listing(2)]
    crawl(12)
    with store.db(control=True) as conn:
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'rolewatch:local')",
                     (LOCAL_WORKSPACE_ID,))
        workspace_store.initialize_workspace(conn, LOCAL_WORKSPACE_ID)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,restore_override,opening_id)
                        SELECT 'two','Engineer 2','Acme',%s,'v1','{"raw":{}}','{"restored_from":"skipped"}',id
                        FROM rolewatch_index.openings WHERE title='Engineer 2'""", (f"{ACME_JOB}2",))
    # Engineer 2 left the board after the last crawl, and the board lists the closed Engineer 3 again.
    boards.rows[BOARD] = [listing(1), listing(3)]

    closure_audit.audit_tick()
    closure_audit.audit_tick()  # A week has not passed, so this audits nothing.

    card, = index_rows("SELECT scorecard FROM rolewatch_index.coverage_scorecards WHERE sample='closures'")
    cells = card["scorecard"]["cells"]
    assert cells["inbox/greenhouse/fresh"] == {"checked": 1, "live": 0, "moved": 0, "gone": 1, "unknown": 0, "wrong_share": 1.0}
    assert cells["open/greenhouse/fresh"] == {"checked": 2, "live": 1, "moved": 0, "gone": 1, "unknown": 0,
                                              "wrong_share": 0.5}
    assert cells["closed/greenhouse/closed"] == {"checked": 1, "live": 1, "moved": 0, "gone": 0, "unknown": 0,
                                                 "wrong_share": 1.0}
    assert sorted((miss["sample"], miss["posting_key"][-1]) for miss in card["scorecard"]["misses"]) == [
        ("closed", "3"), ("inbox", "2"), ("open", "2")]
    assert card["scorecard"]["present_by_read"] == {"greenhouse": {"fresh": 2}}
    assert card["scorecard"]["closure_lag"]["greenhouse"]["closed"] == 1


ENGINEERS = {f"Engineer {n}" for n in range(1, 6)}


def test_retention_trims_closed_openings_by_age_and_keeps_what_a_workspace_or_open_posting_needs(boards, monkeypatch):
    long_text = "Build data pipelines. " * 200
    # Ten more listings stay open, so closing four isn't held as a mass closure.
    stay = [listing(n) for n in range(6, 16)]
    boards.rows[BOARD] = [listing(n, content=long_text) for n in range(1, 6)] + stay
    crawl()
    boards.rows[BOARD] = [listing(1, content=long_text), listing(2, content=long_text + " Now hiring.")] + stay
    crawl(12)
    boards.rows[BOARD] = [listing(1, content=long_text)] + stay
    crawl(24)
    ensure_search_indexes()
    ids = {row["title"]: row["id"] for row in index_rows("SELECT id,title FROM rolewatch_index.openings")}
    with store.db(control=True) as conn:
        for title, days in (("Engineer 2", 15), ("Engineer 3", 15), ("Engineer 4", 31), ("Engineer 5", 91)):
            conn.execute("UPDATE rolewatch_index.openings SET closed_at=now()-make_interval(days=>%s) WHERE id=%s",
                         (days, ids[title]))
        # Every posting is embedded and read. Engineer 1, still open, shares Engineer 2's first text.
        conn.execute("""INSERT INTO rolewatch_index.embeddings (text_digest,model,embedding)
                        SELECT DISTINCT embedding_key,'test','[1,0]'::halfvec FROM rolewatch_index.posting_versions""")
        conn.execute("""INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts)
                        SELECT DISTINCT '\x01'::bytea,read_digest,'{}'::jsonb FROM rolewatch_index.posting_versions""")
        conn.execute("""INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts)
                        SELECT DISTINCT '\x02'::bytea,location_digest,'{}'::jsonb FROM rolewatch_index.posting_versions
                        WHERE opening_id=%s""", (ids["Engineer 5"],))
        # Dedup compared Engineer 5, which retention deletes, with the open Engineer 1, on both sides.
        conn.cursor().executemany("""INSERT INTO rolewatch_index.dedup_decisions (opening_id,other_id,verdict,method,evidence)
                                     VALUES (%s,%s,'different','similarity','{}')""",
                                  [(ids["Engineer 5"], ids["Engineer 1"]), (ids["Engineer 1"], ids["Engineer 5"])])
        shared = conn.execute("""UPDATE rolewatch_index.posting_versions v SET read_digest=(
                                     SELECT read_digest FROM rolewatch_index.posting_versions
                                     WHERE opening_id=%s AND description_digest=%s)
                                 WHERE opening_id=%s RETURNING read_digest""",
                              (ids["Engineer 2"], index_text.digest(long_text.strip()), ids["Engineer 1"])).fetchone()["read_digest"]
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'rolewatch:local')",
                     (LOCAL_WORKSPACE_ID,))
        workspace_store.initialize_workspace(conn, LOCAL_WORKSPACE_ID)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        # An application pins Engineer 3. Its job and a saved screening each name a text no version names.
        own = index_text.save(conn, ["A text the job saved.", "A text its screening read."])
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,description_digest,status,opening_id)
                        VALUES ('three','Engineer 3','Acme',%s,'v1','{"raw":{}}',%s,'Submitted',%s)""",
                     (f"{ACME_JOB}3", own[0], ids["Engineer 3"]))
        conn.execute("""INSERT INTO assessments(version,job_id,state,input,description_digest)
                        VALUES ('v0','three','superseded','{}',%s)""", (own[1],))

    def versions():
        return {(row["title"], row["trimmed"]): row["n"] for row in index_rows("""
            SELECT o.title,v.trimmed,count(*) AS n FROM rolewatch_index.posting_versions v
            JOIN rolewatch_index.openings o ON o.id=v.opening_id GROUP BY 1,2""")}

    before = versions()
    assert before[("Engineer 2", None)] == 2
    dry = index_retention.trim(lambda: None, apply=False)
    assert versions() == before
    assert {step: total["rows"] for step, total in dry["steps"].items()} == {
        "embeddings": 4, "versions": 1, "saved_facts": 4, "excerpts": 1, "records": 1, "openings": 1, "texts": 0}

    monkeypatch.setenv("ROLEWATCH_INDEX_RETENTION", "off")
    with monkeypatch.context() as cache:
        def unavailable(**_):
            raise QueryCanceled("employer pages checkout failed")

        cache.setattr(employer, "store", SimpleNamespace(db=unavailable))
        index_retention.retention_tick()
    assert versions() == before
    card, = index_rows("SELECT scorecard FROM rolewatch_index.coverage_scorecards WHERE sample='retention'")
    assert card["scorecard"]["applied"] is False
    storage = card["scorecard"]["saved_facts_storage"]
    assert 0 < storage["estimated_live_tuple_bytes"] < storage["table_bytes"] < storage["total_bytes"]
    # The sweeps through whole tables wait for a week after the last ones, however often the daily steps run.
    for days, swept in ((6, False), (8, True)):
        with store.db(control=True) as conn:
            conn.execute("UPDATE rolewatch_index.coverage_scorecards SET created_at=created_at-make_interval(days=>%s)", (days,))
        index_retention.retention_tick()
        card = index_rows("SELECT scorecard FROM rolewatch_index.coverage_scorecards ORDER BY created_at DESC LIMIT 1")[0]
        assert ({"embeddings", "texts"} <= card["scorecard"]["steps"].keys()) is swept
        assert "versions" in card["scorecard"]["steps"]

    # A crawl or a merge that holds an opening may be pointing it at an old version, so retention leaves it for later.
    with store.db(control=True) as conn:
        conn.execute("SELECT FROM rolewatch_index.openings WHERE id=%s FOR UPDATE", (ids["Engineer 2"],))
        assert index_retention.trim(lambda: None, apply=False)["steps"]["versions"]["rows"] == 0
    applied = index_retention.trim(lambda: None, apply=True)
    assert applied["steps"]["openings"]["rows"] == 1
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.dedup_decisions") == [{"n": 0}]
    # Engineer 2's last text gave way to its excerpt; the first text stays with the postings that share it.
    assert applied["steps"]["texts"]["rows"] == 1
    assert len(index_rows("SELECT FROM rolewatch_index.texts WHERE digest=ANY(%s)", own)) == 2
    assert {key: n for key, n in versions().items() if key[0] in ENGINEERS} == {
        ("Engineer 1", None): 1, ("Engineer 2", "excerpt"): 1, ("Engineer 3", None): 1, ("Engineer 4", "record"): 1}
    # Only open postings keep their embeddings, and its text keeps the saved read it shares.
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.embeddings") == [{"n": 11}]
    assert {row["read_digest"] for row in index_rows("SELECT read_digest FROM rolewatch_index.saved_facts")} >= {shared}
    excerpt, = index_postings("""SELECT v.posting,v.description_digest,v.location_digest
                             FROM rolewatch_index.posting_versions v
                             JOIN rolewatch_index.openings o ON o.id=v.opening_id WHERE o.title='Engineer 2'""")
    assert len(excerpt["posting"]["description"]) == index_dedup.DEDUP_DESCRIPTION_CHARS
    assert excerpt["posting"]["title"] == "Engineer 2" and excerpt["location_digest"] is None

    # Past dedup's window only a record stays.
    record, = index_rows("""SELECT v.description_digest FROM rolewatch_index.posting_versions v
                            JOIN rolewatch_index.openings o ON o.id=v.opening_id WHERE o.title='Engineer 4'""")
    assert record["description_digest"] is None

    # Listed again with the same text, the posting gets its full text back.
    boards.rows[BOARD] = [listing(1, content=long_text),
                         listing(2, content=long_text + " Now hiring.", data_compliance=[])] + stay
    crawl(36)
    reopened, = index_postings("""SELECT o.state,v.trimmed,v.posting,v.description_digest FROM rolewatch_index.openings o
                              JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
                              WHERE o.title='Engineer 2'""")
    assert reopened["state"] == "open" and reopened["trimmed"] is None
    assert reopened["posting"]["description"].endswith("Now hiring.")
    assert "data_compliance" not in reopened["posting"]["raw"]


def test_retention_sizing_counts_pins_and_shared_descriptions(boards):
    ages = {1: 13, 2: 15, 3: 29, 4: 31, 5: 89, 6: 91, 7: 95, 8: 99,
            9: 100, 10: 100, 11: 100, 12: 100, 13: 100, 14: 100, 15: 100, 16: 100}
    posts = {n: listing(n, content=f"Own data pipelines for project {n}. " * 30) for n in range(1, 18)}
    # Two candidate roots share one body. Another candidate shares a body with an open root.
    for target, src in ((7, 6), (8, 17)):
        posts[target]["content"] = posts[src]["content"]
    boards.rows[BOARD] = list(posts.values())
    crawl()
    second = UUID("fe34b688-7db6-4701-8a3f-a07daa080848")
    with store.db(control=True) as conn:
        ids = {int(o["title"].split()[-1]): o["id"] for o in
               conn.execute("SELECT id,title FROM rolewatch_index.openings")}
        for n, days in ages.items():
            conn.execute("""UPDATE rolewatch_index.openings SET state='closed',
                closed_at=now()-make_interval(days=>%s) WHERE id=%s""", (days, ids[n]))
        conn.execute("UPDATE rolewatch_index.posting_presence SET present=false WHERE opening_id=ANY(%s)",
                     ([ids[n] for n in ages],))
        conn.execute("""UPDATE rolewatch_index.openings SET state='merged',merged_into=%s
                     WHERE id=%s""", (ids[6], ids[16]))
        for ws in (LOCAL_WORKSPACE_ID, second):
            conn.execute("""INSERT INTO rolewatch_control.workspaces (id,auth_subject)
                           VALUES (%s,%s) ON CONFLICT DO NOTHING""", (ws, str(ws)))
        conn.execute("UPDATE rolewatch_index.posting_versions SET read_digest=%s WHERE opening_id=%s",
                     (index_retention.bench_digests()[0], ids[9]))
        conn.execute("""
            INSERT INTO rolewatch_index.openings(identity_keys,title,current_version_id,state,closed_at)
            SELECT ARRAY['retention-fixture-' || n], 'Fixture', 0, 'closed', now() - interval '100 days'
            FROM generate_series(1, 10001) AS n
        """)

    for n, ws in [(n, LOCAL_WORKSPACE_ID) for n in (2, 4, 6, 7, 8, 9, 10, 11, 12, 13, 14)] + [
            (6, second), (10, second)]:
        with store.bind_workspace(ws), store.db() as conn:
            ident = str(n)
            conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,opening_id,status,
                              restore_override,description_digest)
                         VALUES (%s,'Fixture','Fixture','https://example.test',%s,'{}',%s,%s,
                                 CASE WHEN %s THEN '{}'::jsonb END,%s)""",
                         (ident, ident, ids[n], "Submitted" if n == 10 and ws == second else "Not applied yet",
                          n == 12, index_text.digest(posts[6]["content"].strip()) if n == 6 else None))
            conn.execute("""INSERT INTO assessments(version,job_id,state,input,result,description_digest)
                         VALUES (%s,%s,%s,'{}','{"outcome":"excluded"}',%s)""",
                         (ident, ident, "queued" if n == 11 else "complete",
                          index_text.digest(posts[16]["content"].strip()) if n == 6 and ws == LOCAL_WORKSPACE_ID
                          else None))
            if n == 13:
                conn.execute("""INSERT INTO decision_feedback(job_id,version,action,source)
                             VALUES (%s,%s,'skip','review')""", (ident, ident))
            if n == 14:
                conn.execute("UPDATE jobs SET surfaced_at=now() WHERE id=%s", (ident,))

    measured = json.loads(subprocess.check_output(
        [sys.executable, str(Path(__file__).resolve().parents[3] / "ops/retention-sizing.py")]))
    cohorts = {(r["age"], r["pin"], r["labeled"]): r for r in measured["cohorts"]}
    assert len(cohorts) == 8
    clean = cohorts["delete", "only_untouched_exclusions", False]
    assert (clean["roots"], clean["job_refs"], clean["multi_workspace_roots"]) == (3, 4, 1)
    assert cohorts["delete", "other_pin", False]["roots"] == 5
    assert cohorts["delete", "only_untouched_exclusions", True]["roots"] == 1
    assert cohorts["delete", "unpinned", False]["roots"] == 10002
    assert measured["candidate_family_rows"] == 4  # Three roots and one merged child.
    # One body is job-only, one assessment-only, and one also belongs to an open version.
    assert {(row["other_version"], row["workspace_ref"]): row["texts"]
            for row in measured["compressed_texts"]} == {(False, True): 2, (True, False): 1}


def test_texts_keep_reading_frames_written_before_and_with_a_trained_dictionary(rollback_database, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", rollback_database)
    texts = [f"Role {n}: build pipelines in Python and SQL for team {n % 37}. Remote in Brazil, pay {n * 7} BRL."
             for n in range(index_text.TRAINING_MIN)]
    with store.db(control=True) as conn, conn.transaction(force_rollback=True):
        plain, empty = index_text.save(conn, ["Written before any dictionary.", ""])
        dictionary = index_text.train(conn, texts)
        digests = index_text.save(conn, texts[:50])
        bodies = {bytes(row["digest"]): bytes(row["body"]) for row in conn.execute(
            "SELECT digest,body FROM rolewatch_index.texts WHERE digest=ANY(%s)", (digests,))}
        assert {zstandard.get_frame_parameters(body).dict_id for body in bodies.values()} == {dictionary}
        index_text._dictionaries.clear()
        index_text._decompressors.__dict__.clear()  # As a fresh process: the dictionary comes from the database.
        stored = conn.execute("""SELECT digest,'{}'::jsonb AS posting,body AS description_body
                                 FROM rolewatch_index.texts WHERE digest=ANY(%s)""", ([plain, empty, *digests],)).fetchall()
        assert index_text.decode(conn, next(row["description_body"] for row in stored if row["digest"] == empty)) == ""
        assert {bytes(row["digest"]): row["posting"]["description"] for row in index_text.describe(conn, stored)} == {
            plain: "Written before any dictionary.", empty: "", **dict(zip(digests, texts[:50], strict=True))}


def test_the_drained_queue_gives_its_index_space_back(boards, monkeypatch):
    def shrunk():
        with store.db(control=True) as conn:
            index_work.shrink_queue_index(conn)
        return index_rows("SELECT pg_relation_size('rolewatch_index.opening_work_pkey') AS n")[0]["n"] < 100_000

    with store.connect(autocommit=True) as conn:
        conn.execute("""INSERT INTO rolewatch_index.opening_work (job,opening_id)
                        SELECT 'locations',n FROM generate_series(1,20000) n""")
        conn.execute("DELETE FROM rolewatch_index.opening_work WHERE opening_id<>7")
        conn.execute("VACUUM rolewatch_index.opening_work")
    assert not shrunk()  # Little to gain.
    monkeypatch.setattr(index_work, "QUEUE_INDEX_SLACK", 0)
    with store.db(control=True) as conn:
        conn.execute("SELECT FROM rolewatch_index.opening_work")
        assert not shrunk()  # A job is using the queue.
    assert shrunk()


def test_retention_deletes_saved_reads_of_retired_steps_after_a_grace_period(boards, monkeypatch):
    ensure_search_indexes()
    current = ai_steps.digests()["description_facts"]
    kept = "f" * 64
    monkeypatch.setitem(read_reuse.KEPT, "description_facts", (read_reuse.Kept(kept),))
    reading = ai_steps.reading_digests(["description_facts"])["description_facts"]
    old, recent, carryable = ("1" * 64, "2" * 64, "3" * 64)
    # The grace counts from the change, which the newest read under a retired digest dates, so a rollback finds the
    # old read "g" of a step that changed yesterday.
    rows = [(old, "a", None, 4), (old, "b", "4" * 64, 4), (recent, "c", None, 1),
            (carryable, "d", reading, 4), (current, "e", None, 4), (kept, "f", None, 4),
            (recent, "g", None, 30)]
    with store.db(control=True) as conn:
        for step, read, reading_digest, days in rows:
            conn.execute("""INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts,reading_digest,saved_at)
                            VALUES (decode(%s,'hex'),%s,'{}'::jsonb,decode(%s,'hex'),now()-make_interval(days=>%s))""",
                         (step, read.encode(), reading_digest, days))

    def left():
        return sorted(row["read_digest"].decode() for row in index_rows("SELECT read_digest FROM rolewatch_index.saved_facts"))

    dry = index_retention.trim(lambda: None, apply=False)
    assert dry["steps"]["retired_reads"]["rows"] == 2 and left() == list("abcdefg")
    applied = index_retention.trim(lambda: None, apply=True)
    assert applied["steps"]["retired_reads"]["rows"] == 2 and left() == list("cdefg")
    assert (dry["saved_facts_storage"]["estimated_live_tuple_bytes"] -
            applied["saved_facts_storage"]["estimated_live_tuple_bytes"]) == applied["steps"]["retired_reads"]["bytes"]


def test_a_large_drop_closes_only_when_a_later_complete_read_confirms_it(boards):
    boards.rows[BOARD] = [listing(n) for n in (1, 2, 3)]
    crawl()

    known = index_rows("SELECT v.posting FROM rolewatch_index.posting_versions v "
                       "JOIN rolewatch_index.openings o ON o.id=v.opening_id WHERE o.title='Engineer 1'")[0]["posting"]
    partial = PartialBoardRead([known], TimeoutError("board unavailable"))
    before = sightings()
    # Two new openings in the first drop must not dilute the guard.
    for hours, result in ((12, [listing(1), listing(4), listing(5)]), (24, [listing(1)]), (36, []), (48, partial)):
        boards.rows[BOARD] = result
        crawl(hours)
        assert set(openings().values()) == {"open"}
        assert index_rows("SELECT state FROM rolewatch_index.sources WHERE url=%s", BOARD) == [{"state": "active"}]
        # Only the postings a held or partial read lists are seen again.
        after = sightings()
        assert (after["Engineer 1"]["last_seen"] > before["Engineer 1"]["last_seen"]) == (hours != 36)
        assert after["Engineer 2"] == before["Engineer 2"]
        before = after

    boards.rows[BOARD] = []
    crawl(60)
    assert set(openings().values()) == {"closed"}
    assert index_rows("SELECT state,pending_closure FROM rolewatch_index.sources WHERE url=%s", BOARD) == [
        {"state": "active", "pending_closure": None},
    ]


def test_five_failed_reads_pause_a_source(boards):
    boards.rows[BOARD] = OSError("Board unavailable")
    with stops.recording():
        for crawl_number in range(index_sources.SOURCE_FAILURE_LIMIT):
            crawl(12 * crawl_number)
    source, = index_rows("SELECT consecutive_failures,state FROM rolewatch_index.sources WHERE url=%s", BOARD)
    assert source == {"consecutive_failures": index_sources.SOURCE_FAILURE_LIMIT, "state": "paused"}
    # The alert names the source's kind and error, so the digest says what stopped and why.
    assert index_rows("SELECT reason FROM rolewatch_control.stops WHERE kind='index_source_paused'") == [
        {"reason": "repeated_failures: greenhouse (OSError)"}]
    reads = boards.reads.count(BOARD)
    crawl(60)
    assert boards.reads.count(BOARD) == reads
    # A day after it paused it is read again, and once more it fails, then a week after that.
    age_source(index_sources.PAUSED_FIRST_RETRY + timedelta(hours=1))
    crawl(72)
    assert boards.reads.count(BOARD) == reads + 1
    age_source(index_sources.PAUSED_FIRST_RETRY + timedelta(hours=1))
    crawl(84)
    assert boards.reads.count(BOARD) == reads + 1
    # A complete read resumes it.
    boards.rows[BOARD] = [listing(1)]
    age_source(index_sources.PAUSED_RETRY + timedelta(hours=1))
    crawl(96)
    source, = index_rows("SELECT consecutive_failures,state FROM rolewatch_index.sources WHERE url=%s", BOARD)
    assert source == {"consecutive_failures": 0, "state": "active"} and openings() == {"Engineer 1": "open"}


def test_boards_keep_being_read_while_their_whole_platform_is_down(boards):
    urls = [f"https://boards-api.greenhouse.io/v1/boards/employer{number}/jobs"
            for number in range(index_store.PLATFORM_DOWN_BOARDS + 1)]
    limit = index_sources.SOURCE_FAILURE_LIMIT
    with store.db(control=True) as conn:
        for url in urls:
            index_sources.register_source(conn, "greenhouse", url, "Acme", "workspace")
            boards.rows[url] = OSError("Platform unavailable")
        # Every board is one failure from its pause, and the last one paused earlier and is due its weekly retry.
        conn.execute("UPDATE rolewatch_index.sources SET consecutive_failures=%s,updated_at=now()-interval '8 days'",
                     (limit - 1,))
        conn.execute("UPDATE rolewatch_index.sources SET state='paused',consecutive_failures=%s WHERE url=%s",
                     (limit + 1, urls[-1]))
    crawl()
    states = "SELECT DISTINCT state,consecutive_failures FROM rolewatch_index.sources WHERE url=ANY(%s)"
    assert index_rows(states, urls) == [{"state": "active", "consecutive_failures": limit - 1}]
    # The first crawl after the platform recovers reads them all, and the one still broken after it pauses.
    for number, url in enumerate(urls[1:]):
        boards.rows[url] = [listing(number)]
    crawl(12)
    crawl(24)
    assert index_rows(states, urls[1:]) == [{"state": "active", "consecutive_failures": 0}]
    assert index_rows(states, urls[:1]) == [{"state": "paused", "consecutive_failures": limit}]


def test_a_board_gone_for_over_a_week_retires_and_closes_its_postings(boards):
    boards.rows[BOARD] = [listing(1)]
    crawl()
    boards.rows[BOARD] = HTTPError(BOARD, 404, "Not Found", None, None)
    with stops.recording():
        for crawl_number in range(1, index_sources.SOURCE_FAILURE_LIMIT + 1):
            crawl(12 * crawl_number)
        # The retry a day after the pause leaves it paused and its posting open; the weekly retry after it retires it.
        age_source(index_sources.PAUSED_FIRST_RETRY + timedelta(hours=1))
        crawl(84)
        assert index_rows("SELECT state FROM rolewatch_index.sources WHERE url=%s", BOARD) == [{"state": "paused"}]
        assert openings() == {"Engineer 1": "open"}
        age_source(index_sources.PAUSED_RETRY + timedelta(hours=1))
        crawl(96)
    assert index_rows("SELECT state FROM rolewatch_index.sources WHERE url=%s", BOARD) == [{"state": "retired"}]
    assert openings() == {"Engineer 1": "closed"}
    assert index_rows("SELECT reason FROM rolewatch_control.stops WHERE kind='index_source_retired'") == [
        {"reason": "board_gone: greenhouse"}]


def age_source(age, url=BOARD):
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.sources SET updated_at=now()-%s WHERE url=%s", (age, url))


def test_an_interrupted_crawl_resumes_without_reading_finished_sources(boards, monkeypatch):
    boards.rows[BOARD] = [listing(1)]
    boards.rows[OTHER_BOARD] = [listing(2, absolute_url="https://job-boards.greenhouse.io/globex/jobs/2")]
    saved, writes = index_store.record_source_read, []

    def stop_after_first(*args, **kwargs):
        writes.append(args)
        if len(writes) > 1:  # Sources save in parallel, so the worker stops at whichever saves second.
            raise SystemExit("worker stopped")
        return saved(*args, **kwargs)

    monkeypatch.setattr(index_store, "record_source_read", stop_after_first)
    with pytest.raises(SystemExit):
        crawl()
    monkeypatch.setattr(index_store, "record_source_read", saved)
    finished, = index_rows("""SELECT s.url FROM rolewatch_index.crawl_steps c
                              JOIN rolewatch_index.sources s ON s.id=c.source_id""")
    boards.reads.clear()
    crawl()
    assert boards.reads == [url for url in (BOARD, OTHER_BOARD) if url != finished["url"]]
    run, = index_rows("SELECT state FROM rolewatch_index.crawl_runs")
    assert run["state"] == "complete"
    assert len(index_rows("SELECT * FROM rolewatch_index.crawl_steps")) == 2


ICIMS_BOARD = "https://americas-cookmedical.icims.com/jobs"


@pytest.mark.parametrize("ending", ["deploy", "failure"])
def test_an_ending_worker_stops_its_reads_in_flight_and_the_next_worker_rereads_them(boards, monkeypatch, ending):
    boards.rows[OTHER_BOARD] = [listing(2, absolute_url="https://job-boards.greenhouse.io/globex/jobs/2")]
    boards.rows[BOARD] = [listing(1)]
    fetched = collect({"kind": "greenhouse", "url": BOARD, "name": "Acme"})
    monkeypatch.setattr(store, "_worker_draining", Event())
    read_source, read_on = index_crawl.read_source, []

    def end_during_read(source, **options):
        if source["url"] != BOARD:
            return read_source(source, **options)
        (store.drain_worker if ending == "deploy" else fail)()  # The worker ends while it reads Acme.
        try:
            source_http.check_stopped(BOARD)
        except source_http.ReadStopped as stopped:
            raise PartialBoardRead(fetched, stopped) from stopped
        read_on.append(source)

    monkeypatch.setattr(index_crawl, "read_source", end_during_read)
    with store.stop_worker_work_on_exit() as fail:
        crawl()
    run, = index_rows("SELECT state FROM rolewatch_index.crawl_runs")
    assert run["state"] == "running" and read_on == []
    if ending == "deploy":  # The read keeps what it fetched.
        assert openings() == {"Engineer 1": "open", "Engineer 2": "open"}
        assert [step["url"] for step in index_rows("""SELECT s.url FROM rolewatch_index.crawl_steps c
                                                     JOIN rolewatch_index.sources s ON s.id=c.source_id""")] == [OTHER_BOARD]
    # The next worker takes the run over and reads Acme again, then ends the run.
    store._worker_draining.clear()
    monkeypatch.setattr(index_crawl, "read_source", read_source)
    boards.reads.clear()
    crawl()
    assert BOARD in boards.reads and (ending == "failure" or len(boards.reads) == 1)
    run, = index_rows("SELECT state FROM rolewatch_index.crawl_runs")
    assert run["state"] == "complete"


@pytest.mark.parametrize("has_details", [True, False], ids=["partial-board", "before-first-posting"])
def test_workday_and_slow_sites_read_in_rolling_runs_of_their_own_that_hand_over_at_the_next_slot(boards, monkeypatch, has_details):
    sites = [f"https://t{number}.wd1.myworkdayjobs.com/wday/cxs/t{number}/Careers/jobs" for number in range(4)]
    with store.db(control=True) as conn:
        for number, url in enumerate(sites):
            index_sources.register_source(conn, "workday", url, f"T{number}", "harvest")
        index_sources.register_source(conn, "icims", ICIMS_BOARD, "Cook Medical", "harvest")
        # Site 1 was never read in full, site 2 was read before site 0.
        conn.execute("""UPDATE rolewatch_index.sources SET last_complete_read=CASE url WHEN %s THEN now()-interval '1 hour'
                            WHEN %s THEN now()-interval '2 hours' END WHERE kind='workday'""", (sites[0], sites[2]))
        # The daily dataset, which is on, read site 3, so the Workday runs leave it out.
        conn.execute("UPDATE rolewatch_index.sources SET feed_read_at=now() WHERE url=%s", (sites[3],))
    ids = {row["url"]: row["id"] for row in index_rows("SELECT id,url FROM rolewatch_index.sources")}
    due, reads, hand_over_after = [SLOT], [], [1]
    boards.rows[BOARD] = [listing(1)]
    fetched = collect({"kind": "greenhouse", "url": BOARD, "name": "Acme"})

    def read(source, *, read):
        reads.append(source["url"])
        if sum(url in sites for url in reads) == hand_over_after[0]:
            due[0] += timedelta(hours=12)  # The next slot comes during this read, which keeps what it fetched.
            stopped = source_http.ReadStopped(source["url"])
            if has_details:
                raise PartialBoardRead(fetched, stopped)
            raise stopped
        return []

    monkeypatch.setattr(index_sources, "due_slot", lambda now: due[0])
    monkeypatch.setattr(index_crawl, "read_source", read)
    monkeypatch.setattr(source_http, "PROXY_OPENERS", ())  # One lane, so the reads go in queue order.
    monkeypatch.setenv("ROLEWATCH_WORKDAY_FEED", "on")

    index_crawl.crawl_tick(uuid4(), "workday")
    assert reads == [sites[1]]
    run, = index_rows("SELECT * FROM rolewatch_index.crawl_runs WHERE scope='workday'")
    assert run["state"] == "complete"
    assert run["summary"]["left_unread"] == (2 if has_details else 3)
    assert run["summary"].get("failed_sources", 0) == 0
    # The cut-short read saved what it fetched, and records no step, so it counts as no read of its site.
    assert index_rows("SELECT * FROM rolewatch_index.crawl_steps") == []
    assert openings() == ({"Engineer 1": "open"} if has_details else {})
    assert index_rows("SELECT consecutive_failures FROM rolewatch_index.sources WHERE id=%s", ids[sites[1]]) == [
        {"consecutive_failures": 0}]
    # The boards run reads the boards, and the slow sites run the sites that read every posting's page.
    reads.clear()
    index_crawl.crawl_tick(uuid4(), "boards")
    assert sorted(reads) == sorted([BOARD, OTHER_BOARD])
    reads.clear()
    index_crawl.crawl_tick(uuid4(), "slow")
    assert reads == [ICIMS_BOARD]
    # The next slot's Workday run reads the least recently read in full first: the site the handover cut short, then
    # the ones the last run left.
    reads.clear()
    hand_over_after[0] = None
    index_crawl.crawl_tick(uuid4(), "workday")
    assert reads == [sites[1], sites[2], sites[0]]


def test_a_subset_crawl_reads_only_the_chosen_sources_and_leaves_the_scheduled_crawl_whole(boards, monkeypatch):
    boards.rows[BOARD] = [listing(1)]
    acme, = index_rows("SELECT id FROM rolewatch_index.sources WHERE url=%s", BOARD)
    monkeypatch.setattr(index_sources, "PLATFORM_HOST_SOURCES", 2)  # Acme and Globex share Greenhouse's host.
    register_feeds = Mock()
    monkeypatch.setattr(index_sources, "register_feeds", register_feeds)
    run, totals = index_crawl.crawl_subset(source_ids=[acme["id"]])
    assert boards.reads == [BOARD] and totals["new_openings"] == 1
    register_feeds.assert_not_called()
    report, = index_rows("SELECT state,write_ms FROM rolewatch_index.crawl_steps WHERE run_id=%s", run["id"])
    assert report["state"] == "complete" and report["write_ms"] is not None
    with store.db(control=True) as conn:
        assert index_sources.index_summary(conn)["new_on_last_crawl"] == 0
        # A subset of one paces its reads as the full crawl does.
        run = {"id": 0, "source_ids": None, "scope": "boards"}
        assert [source["platform"] for source in index_sources.crawl_sources(conn, run)] == [True, True]
        interrupted = index_sources.start_crawl(conn, uuid4(), source_ids=[acme["id"]])
    boards.reads.clear()
    crawl()
    assert sorted(boards.reads) == sorted([BOARD, OTHER_BOARD])
    register_feeds.assert_called_once()
    with store.db(control=True) as conn:
        resumed = index_sources.claim_crawl(conn, uuid4(), "boards")
    assert resumed["id"] == interrupted["id"]


@pytest.mark.parametrize("kind", ["personio", "recruitee"])
def test_index_posting_matches_a_board_read_for_workspace_ingestion(disposable_database, monkeypatch, profile, kind):
    case = next(case for case in ATS_FEEDS if case["kind"] == kind)
    read = saved_feed(monkeypatch, case)[0]
    with store.db(control=True) as conn:
        index_sources.register_source(conn, kind, case["board"], read["company"], "workspace")
    monkeypatch.setattr(index_crawl, "model_configured", lambda: False)
    crawl()
    indexed, = index_postings("""SELECT v.posting,v.description_digest,encode(v.version,'hex') AS version,v.facts AS board_facts
                             FROM rolewatch_index.posting_versions v
                             JOIN rolewatch_index.posting_presence p ON p.version_id=v.id
                             WHERE p.posting_key=%s""", read["key"])
    assert indexed["posting"] == json.loads(json.dumps(read))
    assert indexed["version"] == index_version.posting_version(kind, read)
    assert indexed["board_facts"] == index_version.read_board_facts(kind, read)

    def ingest(posting):
        with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
            with conn.transaction(force_rollback=True):
                run_id = workspace_store.enqueue_run(conn, "search")
                job_id, _ = ingest_fixture(conn, posting, profile, run_id)
                return conn.execute("""SELECT id,current_version,review_fingerprint,posting-'raw' AS posting
                                       FROM jobs WHERE id=%s""", (job_id,)).fetchone()

    with store.db(control=True) as conn:
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'rolewatch:local')",
                     (LOCAL_WORKSPACE_ID,))
        workspace_store.initialize_workspace(conn, LOCAL_WORKSPACE_ID)
    assert ingest(indexed["posting"]) == ingest(read)


def test_workspaces_read_the_index_but_cannot_write_it(disposable_database):
    with store.db(control=True) as conn:
        index_sources.register_source(conn, "greenhouse", BOARD, "Acme", "workspace")
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'user_alice')",
                     (LOCAL_WORKSPACE_ID,))
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        assert conn.execute("SELECT url FROM rolewatch_index.sources").fetchone()["url"] == BOARD
        assert not conn.execute("SELECT source_id FROM rolewatch_index.posting_presence").fetchall()
        with pytest.raises(InsufficientPrivilege), conn.transaction():
            conn.execute("SELECT last_seen FROM rolewatch_index.posting_presence")
        with pytest.raises(InsufficientPrivilege), conn.transaction():
            conn.execute("UPDATE rolewatch_index.sources SET state='retired'")
        with pytest.raises(InsufficientPrivilege), conn.transaction():
            conn.execute("""INSERT INTO rolewatch_index.openings (identity_keys,title,current_version_id)
                            VALUES ('{}','Engineer',1)""")


def test_index_workspace_is_never_claimed_or_counted_as_a_user(disposable_database):
    workspace, = index_rows("SELECT id FROM rolewatch_control.workspaces WHERE auth_subject=%s", INDEX_SUBJECT)
    assert workspace["id"] == INDEX_WORKSPACE_ID
    with store.db(control=True) as conn:
        assert screening_runs.claim_run(conn, uuid4()) is None
        assert screening_runs.claim_assessments(conn, uuid4()) == []
        assert not workspace_store.pilot_at_capacity(conn, 1)
    # Replay and local mode see a database with only the index workspace as empty.
    with pytest.raises(ValueError, match="No workspace exists"):
        screening.replay_workspace_id(None)


ORACLE_BOARD = "https://acme.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1"


def test_crawl_reads_details_only_for_requisitions_the_index_lacks_or_read_long_ago(disposable_database, monkeypatch):
    listed, detail_reads = ["1", "2"], []
    broken = set()

    def fetch(url, **_):
        if "recruitingCEJobRequisitions?" in url:
            return {"items": [{"TotalJobsCount": len(listed), "requisitionList": [{"Id": req} for req in listed]}]}
        req = url.split('Id="')[1].split('"')[0]
        detail_reads.append(req)
        if req in broken:
            raise ValueError("Invalid Oracle posting detail")
        return {"items": [{"Id": req, "Title": f"Analyst {req}", "ExternalDescriptionStr": "Model risk.",
                           "PrimaryLocation": "Austin, TX, United States", "PrimaryLocationCountry": "US"}]}

    monkeypatch.setattr(source_http, "fetch_json", fetch)
    monkeypatch.setattr(index_crawl, "model_configured", lambda: False)

    with store.db(control=True) as conn:
        index_sources.register_source(conn, "oracle", ORACLE_BOARD, "Acme", "workspace")
    crawl(scope="slow")
    assert sorted(detail_reads) == ["1", "2"]

    listed.append("3")
    detail_reads.clear()
    crawl(12, "slow")
    assert detail_reads == ["3"]
    assert openings() == {"Analyst 1": "open", "Analyst 2": "open", "Analyst 3": "open"}

    # Known details are reread by their age, whichever slots read the site, and the reread restarts their age.
    with store.db(control=True) as conn:
        conn.execute("""UPDATE rolewatch_index.posting_presence SET detail_read_at=now()-%s
                        WHERE posting_key LIKE '%%:1'""", (index_crawl.KNOWN_DETAIL_REFRESH_AGE,))
    for hours in (36, 48):
        detail_reads.clear()
        crawl(hours, "slow")
        assert detail_reads == (["1"] if hours == 36 else [])

    # A listed ad with a broken detail keeps its saved posting, while a delisted ad closes.
    listed.remove("3")
    broken.add("2")
    with store.db(control=True) as conn:
        aged = conn.execute("""UPDATE rolewatch_index.posting_presence SET detail_read_at=now()-%s
                              WHERE posting_key LIKE %s RETURNING detail_read_at""",
                            (index_crawl.KNOWN_DETAIL_REFRESH_AGE, "%:2")).fetchone()
    detail_reads.clear()
    crawl(60, "slow")
    assert detail_reads == ["2"]
    assert openings() == {"Analyst 1": "open", "Analyst 2": "open", "Analyst 3": "closed"}
    assert index_rows("""SELECT detail_read_at FROM rolewatch_index.posting_presence
                         WHERE posting_key LIKE %s""", "%:2") == [aged]


def test_crawl_lease_renews_while_a_source_write_runs(boards, monkeypatch):
    boards.rows[BOARD] = [listing(1)]
    upsert, locked = index_store.upsert_posting, []

    def upsert_while_renewing(conn, source_id, posting, **options):
        with store.db(control=True) as other:
            other.execute("SET LOCAL lock_timeout = '1s'")
            locked.append(other.execute("""SELECT count(*) AS n FROM rolewatch_index.crawl_runs
                                           WHERE id NOT IN (SELECT id FROM rolewatch_index.crawl_runs
                                                            FOR UPDATE SKIP LOCKED)""").fetchone()["n"])
        return upsert(conn, source_id, posting, **options)

    monkeypatch.setattr(index_store, "upsert_posting", upsert_while_renewing)
    monkeypatch.setattr(index_crawl, "INDEX_WRITERS", 1)  # So no other source's commit holds the row at the check.
    crawl()
    assert locked == [0]
    assert openings() == {"Engineer 1": "open"}


@pytest.fixture
def jobstream(boards, monkeypatch):
    """Register Arbetsförmedlingen's feed and serve its saved ads: a snapshot body, then one window per crawl."""
    from contextlib import contextmanager
    from io import BytesIO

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
    monkeypatch.setattr(index_crawl, "model_configured", lambda: False)
    with store.db(control=True) as conn:
        index_sources.register_source(conn, "jobtech", jobtech.FEED, "Arbetsförmedlingen", "feed")
    return state


def feed_source():
    source, = index_rows("""SELECT last_complete_read,last_yield,consecutive_failures,state
                            FROM rolewatch_index.sources WHERE kind='jobtech'""")
    return source


def test_a_change_feed_first_reads_its_snapshot_into_openings_and_registers_the_boards_its_ads_link(jobstream):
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


def test_a_feed_ad_whose_link_changes_to_another_requisition_merges_no_employer_openings(jobstream, boards):
    boards.rows[BOARD] = [listing(7), listing(9)]
    crawl()
    jobstream.window = [{**jobstream.linked, "application_details": {"url": f"{ACME_JOB}9"}}]
    crawl(12)
    assert {title: state for title, state in openings().items() if title.startswith("Engineer")} == {
        "Engineer 7": "open", "Engineer 9": "open"}
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.opening_merges") == [{"n": 0}]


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

    shown = index_rows("""SELECT v.posting, EXISTS (
                             SELECT FROM rolewatch_index.posting_presence p
                             JOIN rolewatch_index.sources s ON s.id=p.source_id
                             WHERE p.opening_id=o.id AND p.present AND s.kind='jobtech'
                         ) AS has_feed_copy FROM rolewatch_index.openings o
                         JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
                         WHERE o.title=%s AND o.state='open'""", title)
    assert [(row["posting"]["url"], row["has_feed_copy"]) for row in shown] == [(url, True)]
    # A feed ad already indexed on its own joins the employer's opening by a merge, which can be reversed.
    merges = index_rows("SELECT opening_id FROM rolewatch_index.opening_merges WHERE method='identity_key'")
    assert len(merges) == (late == "feed")
    if merges:
        with store.db(control=True) as conn:
            assert index_openings.unmerge_opening(conn, merges[0]["opening_id"])
        assert index_rows("SELECT count(*) AS n FROM rolewatch_index.openings WHERE title=%s AND state='open'",
                          title) == [{"n": 2}]
        # The reversed merge keeps them apart when the feed lists the ad again.
        jobstream.window = [jobstream.other]
        crawl(24)
        assert index_rows("SELECT count(*) AS n FROM rolewatch_index.openings WHERE title=%s AND state='open'",
                          title) == [{"n": 2}]


def test_an_employer_posting_two_feed_ads_link_joins_neither(jobstream, boards):
    from rolewatch.boards.common import plain

    title = plain(jobstream.other["headline"])
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.sources SET employer=%s WHERE url=%s",
                     (jobstream.other["employer"]["name"], BOARD))
    # The same job advertised for two towns: both ads link one employer page.
    twin = {**jobstream.other, "id": str(int(jobstream.other["id"]) + 1_000_000)}
    jobstream.snapshot = json.dumps([jobstream.linked, jobstream.other, twin, jobstream.unlinked]).encode()
    crawl()
    boards.rows[BOARD] = [listing(8, title=title, absolute_url=jobstream.other["application_details"]["url"])]
    crawl(12)

    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.openings WHERE title=%s AND state='open'",
                      title) == [{"n": 3}]
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.opening_merges") == [{"n": 0}]


def test_a_feed_removal_keeps_other_live_ads_for_the_opening(jobstream, boards):
    # Both ads link Acme's posting 7, so both join its opening, the only one the feed lists.
    boards.rows[BOARD] = [listing(7)]
    sibling = {**jobstream.linked, "id": str(int(jobstream.linked["id"]) + 1_000_000), "headline": "New feed copy"}
    jobstream.snapshot = json.dumps([jobstream.linked, sibling]).encode()
    crawl()
    feed_ads = lambda: [row["posting_key"].rsplit(":", 1)[1] for row in index_rows(
        """SELECT p.posting_key FROM rolewatch_index.posting_presence p
           JOIN rolewatch_index.openings o ON o.id=p.opening_id AND o.title='Engineer 7'
           WHERE p.posting_key LIKE 'jobtech:%%' AND p.present ORDER BY 1""")]
    assert feed_ads() == sorted((jobstream.linked["id"], sibling["id"]))
    # One window updates one ad and removes the other, and the next window replays the removal.
    jobstream.window = [{**jobstream.linked, "headline": "Updated"}, {"id": sibling["id"], "removed": True}]
    crawl(12)
    jobstream.window = [{"id": sibling["id"], "removed": True}]
    crawl(24)
    assert feed_ads() == [jobstream.linked["id"]] and openings()["Engineer 7"] == "open"
    assert feed_source()["state"] == "active"  # A replayed removal is not counted again, so it pauses nothing.


def test_a_change_feed_window_applies_changes_and_closes_the_ads_it_removes(jobstream):
    from rolewatch.boards.common import plain

    crawl()
    snapshot_read = feed_source()["last_complete_read"]
    jobstream.window = [{**jobstream.unlinked, "headline": "Renamed"}, {"id": jobstream.other["id"], "removed": True}]
    crawl(12)
    assert openings() == {plain(jobstream.linked["headline"]): "open", plain(jobstream.other["headline"]): "closed",
                          "Renamed": "open"}
    assert feed_source()["last_complete_read"] > snapshot_read and feed_source()["last_yield"] == 2


def test_a_change_window_removing_most_of_the_feed_is_held(jobstream):
    crawl()
    before = feed_source()
    jobstream.window = [{"id": jobstream.other["id"], "removed": True}, {"id": jobstream.unlinked["id"], "removed": True}]
    crawl(12)
    assert set(openings().values()) == {"open"}
    assert feed_source() == {**before, "state": "paused"}


def test_a_whole_snapshot_leaving_out_most_of_the_feed_pauses_it(jobstream, monkeypatch):
    from rolewatch.boards import jobtech

    monkeypatch.setattr(jobtech, "SNAPSHOT_BATCH", 1)
    jobstream.snapshot = jobstream.snapshot[:-1]  # A cut snapshot saves its ads but sets no cursor.
    crawl()
    jobstream.snapshot = json.dumps([jobstream.linked]).encode()
    crawl(12)
    assert set(openings().values()) == {"open"}
    assert feed_source()["state"] == "paused" and feed_source()["last_complete_read"] is None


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


def test_a_failure_paused_change_feed_resumes_only_once_its_whole_read_finishes(jobstream, monkeypatch):
    from rolewatch.boards import jobtech

    crawl()
    jobstream.window, windows, fetch = [], [], source_http.fetch_json

    def second_window_fails(url, **options):
        windows.append(url.startswith(jobtech.FEED))
        if windows.count(True) == 2 and windows[-1]:
            raise OSError("Stream unavailable")
        return fetch(url, **options)

    monkeypatch.setattr(source_http, "fetch_json", second_window_fails)
    with store.db(control=True) as conn:
        conn.execute("""UPDATE rolewatch_index.sources SET state='paused',consecutive_failures=%s,
                            last_complete_read=now()-interval '3 hours' WHERE kind='jobtech'""",
                     (index_sources.SOURCE_FAILURE_LIMIT,))
    for hour, state in ((12, "paused"), (24, "active")):
        before = feed_source()["last_complete_read"]
        age_source(index_sources.PAUSED_RETRY + timedelta(hours=1), jobtech.FEED)
        crawl(hour)
        # The first window moves the cursor, but only a whole read resumes the feed.
        assert feed_source()["last_complete_read"] > before and feed_source()["state"] == state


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


def test_the_dedup_pass_merges_a_repost_into_the_opening_its_board_closed_and_the_merge_reverses(boards):
    repost = {"title": "Data Engineer", "content": "Build streaming pipelines in Python for clinics."}
    boards.rows[BOARD] = [listing(1), listing(2), listing(3, **repost)]
    crawl()
    # The next read finds the repost in its place, seconds after the original was last seen.
    boards.rows[BOARD] = [listing(1), listing(2), listing(4, **repost)]
    crawl(12)
    index_dedup.dedup_tick()
    rows = {row["posting"]["key"]: row for row in index_rows("""
        SELECT o.id,o.state,o.merged_into,v.posting FROM rolewatch_index.posting_versions v
        JOIN rolewatch_index.openings o ON o.id=v.opening_id""")}
    original, reposted = (next(row for key, row in rows.items() if key.endswith(f":{number}")) for number in (3, 4))
    assert original["state"] == "open" and reposted["id"] == original["id"]
    merged, = index_rows("SELECT id,state,merged_into FROM rolewatch_index.openings WHERE state='merged'")
    assert merged["merged_into"] == original["id"]

    with store.db(control=True) as conn:
        assert index_openings.unmerge_opening(conn, merged["id"])
        assert not index_openings.unmerge_opening(conn, merged["id"])
    states = {row["id"]: row["state"] for row in index_rows("SELECT id,state FROM rolewatch_index.openings")}
    assert (states[original["id"]], states[merged["id"]]) == ("closed", "open")
    crawl(24)
    index_dedup.dedup_tick()
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.openings WHERE state='merged'")[0]["n"] == 0


@pytest.mark.parametrize("failure", [ValueError("invalid reply"),
                                     paid_usage.PaidUsageLimit("spent", None, reason="daily_budget")])
def test_a_failed_comparison_leaves_its_opening_for_the_next_pass_and_compares_the_rest(boards, monkeypatch, failure):
    second_board = "https://boards-api.greenhouse.io/v1/boards/acmejobs/jobs"
    with store.db(control=True) as conn:
        index_sources.register_source(conn, "greenhouse", second_board, "Acme", "workspace")
    roles = {1: {"title": "Data Engineer", "content": "Build streaming pipelines in Python for clinics."},
             2: {"title": "Product Manager", "content": "Own the scheduling roadmap with clinicians."}}
    boards.rows[BOARD] = [listing(number, **role) for number, role in roles.items()]
    boards.rows[second_board] = []
    crawl()
    boards.rows[second_board] = [
        listing(number + 6, absolute_url=f"https://job-boards.greenhouse.io/acmejobs/jobs/{number + 6}", **role)
        for number, role in roles.items()]
    compare = index_dedup._decide_new

    def fail_data_engineer(new, olders, postings, *pass_state):
        if postings[new]["title"] == "Data Engineer":
            raise failure
        return compare(new, olders, postings, *pass_state)

    monkeypatch.setattr(index_dedup, "_decide_new", fail_data_engineer)
    crawl(12)
    index_dedup.dedup_tick()
    rows = index_rows("""SELECT title,state,dedup_checked_at IS NOT NULL AS checked FROM rolewatch_index.openings
                         ORDER BY id""")
    # The first openings had nothing older to compare, so they are checked even by a pass the budget cut short.
    assert rows == [{"title": "Data Engineer", "state": "open", "checked": True},
                    {"title": "Product Manager", "state": "open", "checked": True},
                    {"title": "Data Engineer", "state": "open", "checked": False},
                    {"title": "Product Manager", "state": "merged", "checked": True}]


def test_code_settles_what_it_can_and_the_model_is_asked_once_about_openings_a_search_picked(boards, monkeypatch):
    second_board = "https://boards-api.greenhouse.io/v1/boards/acmejobs/jobs"
    with store.db(control=True) as conn:
        index_sources.register_source(conn, "greenhouse", second_board, "Acme", "workspace")
    text = "Build streaming pipelines in Python for clinics and own their schedules."
    boards.rows[BOARD] = [listing(1, title="Data Engineer", content=text), listing(2, title="Nurse", content=text),
                          listing(3, title="Analyst", content=text)]
    boards.rows[second_board] = []
    crawl()
    boards.rows[second_board] = [
        listing(number, title=title, content=content, absolute_url=f"https://job-boards.greenhouse.io/acmejobs/jobs/{number}")
        for number, title, content in ((7, "Data Engineer", text + " Weekend shift."), (8, "Nurse", text),
                                       (9, "Analyst", text + " Weekend shift."))]
    crawl(12)
    asked = []
    monkeypatch.setattr(index_dedup, "model_configured", lambda: True)
    refused = [paid_usage.PaidUsageLimit("spent", None, reason="daily_budget")]

    def verdict(first, _second):
        if refused and first["title"] == "Data Engineer":
            raise refused.pop()
        asked.append(first["title"])
        return "same" if first["title"] == "Analyst" else "different"

    monkeypatch.setattr(index_dedup, "model_verdict", verdict)
    monkeypatch.setattr(index_dedup, "DEDUP_MODEL_CALLS_PER_PASS", 1)
    monkeypatch.setattr(index_dedup, "DEDUP_CONCURRENCY", 1)
    index_dedup.dedup_tick()
    assert index_rows("SELECT title FROM rolewatch_index.openings WHERE state='merged'") == [{"title": "Nurse"}]
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.openings WHERE dedup_checked_at IS NULL") == [{"n": 0}]
    assert not asked
    # A search picks the older engineer and the newer analyst. A refused call is asked again by a later pass, a pass asks up to its limit,
    # and an answered pair is not asked again.
    with store.db(control=True) as conn:
        conn.execute("INSERT INTO rolewatch_control.workspaces(id,auth_subject) VALUES (%s,'person')", (LOCAL_WORKSPACE_ID,))
        conn.execute("""INSERT INTO jobs(workspace_id,id,title,company,url,current_version,posting,opening_id)
                        SELECT %s,title,title,'Acme','https://example.test','v1','{}',
                               CASE title WHEN 'Analyst' THEN max(id) ELSE min(id) END
                        FROM rolewatch_index.openings WHERE title<>'Nurse' GROUP BY title""", (LOCAL_WORKSPACE_ID,))
    for titles in ([], ["Data Engineer"], ["Data Engineer", "Analyst"], ["Data Engineer", "Analyst"]):
        index_dedup.dedup_tick()
        assert asked == titles
    # The analyst's job follows its merged opening to the one that stays.
    assert index_rows("""SELECT o.title,o.state,o.id=(SELECT min(id) FROM rolewatch_index.openings WHERE title=o.title) AS older
                         FROM jobs j JOIN rolewatch_index.openings o ON o.id=j.opening_id ORDER BY 1""") == [
        {"title": "Analyst", "state": "open", "older": True}, {"title": "Data Engineer", "state": "open", "older": True}]


def test_dedup_signs_each_opening_and_names_the_employer_by_its_best_spelling(boards):
    boards.rows[BOARD] = [
        listing(1, title="Data Engineer (m/w/d) - Berlin", location={"name": "Berlin, Germany"},
                content="At ACME Health we build software for clinics. Visit acmehealth.com."),
        listing(2, title="Nurse"),
    ]
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.sources SET employer='acmehealth'")
    crawl()
    index_dedup.dedup_tick()
    assert index_rows("""SELECT employer_key,role_key,city_keys,country_keys,dedup_checked_at IS NOT NULL AS checked
                         FROM rolewatch_index.openings ORDER BY id""") == [
        {"employer_key": "acmehealth", "role_key": "data engineer", "city_keys": ["berlin", "berlin/de"], "country_keys": ["DE"],
         "checked": True},
        {"employer_key": "acmehealth", "role_key": "nurse", "city_keys": [], "country_keys": [], "checked": True}]
    # A version not signed yet is placed by its board facts.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.openings SET signed_version_id=NULL,city_keys='{}',country_keys='{}'")
        # A role key signed under an older rule: the new key is looked up again, so the opening is compared again.
        conn.execute("UPDATE rolewatch_index.openings SET role_key='nürse' WHERE role_key='nurse'")
    index_dedup.sign_openings(lambda: None, Counter())
    assert index_rows("""SELECT city_keys,country_keys,dedup_checked_at IS NOT NULL AS checked
                         FROM rolewatch_index.openings ORDER BY id""") == [
        {"city_keys": ["berlin", "berlin/de"], "country_keys": ["DE"], "checked": True},
        {"city_keys": [], "country_keys": [], "checked": False}]
    # When the older opening's key moves onto a newer, compared opening's key, the newer one is compared again too.
    index_dedup.dedup_tick()
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.openings SET role_key='data engineer' WHERE role_key='nurse'")
        conn.execute("UPDATE rolewatch_index.openings SET signed_version_id=NULL,role_key='data enginéer' "
                     "WHERE id=(SELECT min(id) FROM rolewatch_index.openings)")
    index_dedup.sign_openings(lambda: None, Counter())
    assert [row["checked"] for row in index_rows(
        "SELECT dedup_checked_at IS NOT NULL AS checked FROM rolewatch_index.openings ORDER BY id")] == [False, False]
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.openings SET signed_version_id=NULL "
                     "WHERE id>(SELECT min(id) FROM rolewatch_index.openings)")
    index_dedup.sign_openings(lambda: None, Counter())
    assert index_rows("SELECT key,name,quality FROM rolewatch_index.employers") == [
        {"key": "acmehealth", "name": "ACME Health", "quality": employer_names.SPELLED}]
    with store.db(control=True) as conn:
        posting, = index_work.match_postings(conn, [(row["id"], row["current_version_id"]) for row in conn.execute(
            "SELECT id,current_version_id FROM rolewatch_index.openings WHERE role_key='nurse'")])
    assert (posting["posting"]["company"], posting["posting"]["employer_key"]) == ("ACME Health", "acmehealth")
    # A version dedup has not signed yet keeps its own company, not the identity signed for an earlier version.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.openings SET signed_version_id=NULL")
        posting, = index_work.match_postings(conn, [(row["id"], row["current_version_id"]) for row in conn.execute(
            "SELECT id,current_version_id FROM rolewatch_index.openings WHERE role_key='nurse'")])
    assert (posting["posting"]["company"], posting["posting"]["employer_key"]) == ("acmehealth", None)


def test_dedup_merges_one_copy_per_board_and_keeps_openings_a_board_lists_at_once(boards):
    second_board = "https://boards-api.greenhouse.io/v1/boards/acmejobs/jobs"
    with store.db(control=True) as conn:
        index_sources.register_source(conn, "greenhouse", second_board, "Acme", "workspace")
    copy = {"title": "Data Engineer", "content": "Build streaming pipelines in Python for clinics."}
    boards.rows[BOARD] = [listing(1, **copy)]
    boards.rows[second_board] = []
    crawl()
    boards.rows[second_board] = [
        listing(number, absolute_url=f"https://job-boards.greenhouse.io/acmejobs/jobs/{number}", **copy)
        for number in (7, 8)]
    crawl(12)
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.openings WHERE state='merged'") == [{"n": 0}]
    index_dedup.dedup_tick()
    index_dedup.dedup_tick()  # The third opening's candidate changed in the first pass.
    rows = index_rows("""SELECT state,merged_into IS NOT NULL AS merged,dedup_checked_at IS NOT NULL AS checked
                         FROM rolewatch_index.openings ORDER BY id""")
    assert rows == [{"state": "open", "merged": False, "checked": True},
                    {"state": "merged", "merged": True, "checked": True},
                    {"state": "open", "merged": False, "checked": True}]
    # The second board's other copy is no candidate at all, so it takes no place in the comparison budget.
    first, _, second = (row["id"] for row in index_rows("SELECT id FROM rolewatch_index.openings ORDER BY id"))
    with store.db(control=True) as conn:
        assert index_openings.dedup_pairs(conn, [second], timedelta(days=30)) == []
        # The board listed both at once, so they stay apart after one closes. One gone by an earlier read can repeat.
        conn.execute("UPDATE rolewatch_index.posting_presence SET present=false WHERE opening_id=%s", (first,))
        assert index_openings.dedup_pairs(conn, [second], timedelta(days=30)) == []
        conn.execute("""UPDATE rolewatch_index.posting_presence SET last_seen=now()-interval '12 hours'
                        WHERE opening_id=%s""", (first,))
        assert index_openings.dedup_pairs(conn, [second], timedelta(days=30)) == [(second, first)]
        # A pair already found different, such as a reversed merge, is not compared again.
        index_openings.record_dedup_decisions(conn, second, [(first, "different", {"method": "recheck"})])
        assert index_openings.dedup_pairs(conn, [second], timedelta(days=30)) == []


@pytest.fixture
def index_conn(conn):
    """Write the index inside the rollback transaction, as the worker's control role does."""
    conn.execute("SET LOCAL ROLE NONE")
    for url in (BOARD, OTHER_BOARD):
        index_sources.register_source(conn, "greenhouse", url, "Acme", "workspace")
    return conn


def index_state(conn, opening_id):
    state = conn.execute("""
        SELECT o.state,o.merged_into,o.identity_keys,o.published_at,
               ARRAY(SELECT v.posting FROM rolewatch_index.posting_versions v WHERE v.opening_id=o.id) AS postings,
               ARRAY(SELECT DISTINCT s.url FROM rolewatch_index.posting_presence p
                     JOIN rolewatch_index.sources s ON s.id=p.source_id
                     WHERE p.opening_id=o.id AND p.present ORDER BY 1) AS sources
        FROM rolewatch_index.openings o WHERE o.id=%s""", (opening_id,)).fetchone()
    return state | {"postings": sorted(index_text.unpack(conn, body)["key"] for body in state["postings"])}


def dated_posting(number, day):
    return index_posting(number, raw={"publishedAt": f"2026-06-{day:02}T00:00:00+00:00"})


def test_merge_and_unmerge_invalidate_the_workspace_with_only_the_moved_job(index_conn):
    conn = index_conn
    older = list_posting(conn, BOARD, index_posting(1))
    moved = list_posting(conn, OTHER_BOARD, index_posting(2))
    conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,opening_id,status)
                    VALUES ('job','Engineer','Acme','https://example.test','v1','{"key":"custom:2"}',%s,'Submitted')""",
                 (moved,))
    conn.execute("UPDATE rolewatch_index.posting_presence SET present=false WHERE opening_id=%s", (moved,))
    index_openings.refresh_openings(conn, [moved])

    def status():
        return (api_jobs.job_detail(conn, "job")["posting_status"],
                conn.execute("SELECT revision FROM inbox_revision WHERE workspace_id=%s",
                             (LOCAL_WORKSPACE_ID,)).fetchone()["revision"])

    assert status() == ("Closed", 1)
    assert index_openings.merge_openings(conn, moved, older, "model", {})
    assert status() == (None, 2)
    assert index_openings.unmerge_opening(conn, moved)
    assert status() == ("Closed", 3)


def test_a_merge_moves_postings_sources_and_keys_and_reverses_exactly(index_conn):
    older = list_posting(index_conn, BOARD, dated_posting(1, 10))
    newer = list_posting(index_conn, OTHER_BOARD, dated_posting(2, 1))
    # The merged opening's earlier publication date is the survivor's until the merge reverses.
    before = {opening_id: index_state(index_conn, opening_id) for opening_id in (older, newer)}
    # Two openings one board lists at once stay two roles, however alike a pass found them.
    same_board = list_posting(index_conn, BOARD, dated_posting(3, 2))
    assert not index_openings.merge_repeat(index_conn, same_board, older, "model", {"method": "model"})

    assert index_openings.merge_repeat(index_conn, newer, older, "model", {"method": "model"})
    assert not index_openings.merge_openings(index_conn, newer, older, "model", {"method": "model"})
    merged = index_state(index_conn, older)
    assert index_state(index_conn, newer) | {"identity_keys": None, "published_at": None} == {
        "state": "merged", "merged_into": older, "identity_keys": None, "published_at": None, "postings": [],
        "sources": []}
    assert merged["published_at"] == before[newer]["published_at"]
    assert merged["postings"] == ["custom:1", "custom:2"]
    assert merged["sources"] == sorted((BOARD, OTHER_BOARD))
    assert set(before[newer]["identity_keys"]) <= set(merged["identity_keys"])
    # The newer opening's posting now resolves to the older opening.
    assert list_posting(index_conn, OTHER_BOARD, index_posting(2)) == older
    # Each board still finds its own posting when the opening shows the other board's.
    list_posting(index_conn, BOARD, index_posting(1))
    other_board = index_conn.execute("SELECT id FROM rolewatch_index.sources WHERE url=%s", (OTHER_BOARD,)).fetchone()
    assert list(index_store.known_postings(index_conn, other_board)) == ["custom:2"]
    # Re-observing an older payload makes it the latest version again.
    list_posting(index_conn, BOARD, index_posting(1, description="New description"))
    before[older]["postings"].append("custom:1")
    list_posting(index_conn, BOARD, index_posting(1))
    assert index_openings.unmerge_opening(index_conn, newer)
    posting, = index_openings.dedup_postings(index_conn, [older])
    assert posting["posting"]["description"] == "Build data pipelines."
    assert {opening_id: index_state(index_conn, opening_id) for opening_id in (older, newer)} == before
    assert list_posting(index_conn, OTHER_BOARD, index_posting(2)) == newer
    assert not index_openings.unmerge_opening(index_conn, newer)


def test_a_merge_into_an_opening_merged_since_reverses_only_after_that_one(index_conn):
    first, second, third = (list_posting(index_conn, url, index_posting(number))
                            for number, url in ((1, BOARD), (2, OTHER_BOARD), (3, BOARD)))
    assert index_openings.merge_openings(index_conn, third, second, "model", {})
    assert index_openings.merge_openings(index_conn, second, first, "identity_key", {})
    with pytest.raises(ValueError, match=f"opening {second} first"):
        index_openings.unmerge_opening(index_conn, third)
    assert index_openings.unmerge_opening(index_conn, second)
    assert index_openings.unmerge_opening(index_conn, third)
    assert [index_state(index_conn, opening)["postings"] for opening in (first, second, third)] == [
        ["custom:1"], ["custom:2"], ["custom:3"]]


def test_reversing_one_of_several_merges_restores_what_that_merge_moved(index_conn):
    first, second, third = (list_posting(index_conn, BOARD, dated_posting(number, day))
                            for number, day in ((1, 10), (2, 1), (3, 5)))
    for opening in (second, third):
        assert index_openings.merge_openings(index_conn, opening, first, "model", {})
    assert index_openings.unmerge_opening(index_conn, second)
    # The survivor dates from its earliest remaining posting, not from before either merge.
    assert index_state(index_conn, first)["published_at"].day == 5
    # A posting whose new link reaches an older opening merges its own opening there, and the reversal returns it.
    bridged = list_posting(index_conn, OTHER_BOARD, index_posting(4))
    assert list_posting(index_conn, OTHER_BOARD, index_posting(4, application_url=index_posting(1)["url"])) == first
    assert index_openings.unmerge_opening(index_conn, bridged)
    assert index_state(index_conn, bridged) | {"identity_keys": None, "published_at": None} == {
        "state": "open", "merged_into": None, "identity_keys": None, "published_at": None,
        "postings": ["custom:4", "custom:4"], "sources": [OTHER_BOARD]}


LINKS = """SELECT o.state,ARRAY(SELECT DISTINCT source_id FROM rolewatch_index.posting_presence
                                WHERE opening_id=o.id AND present ORDER BY 1) AS sources
           FROM rolewatch_index.openings o"""


def test_a_read_that_merges_two_openings_links_only_the_surviving_one(boards):
    sources = {row["url"]: row["id"] for row in index_rows("SELECT id,url FROM rolewatch_index.sources")}
    run = claim(SLOT)
    index_store.record_source_read(run, BoardRead({"id": sources[BOARD], "kind": "greenhouse"}, [index_posting(1)]))
    index_store.record_source_read(run,
        BoardRead({"id": sources[OTHER_BOARD], "kind": "greenhouse"}, [index_posting(2)]))
    with store.db(control=True) as conn:
        index_sources.finish_crawl(conn, run, "complete")
    # The first posting reaches the second opening, then the next one bridges both openings.
    bridge = index_posting(6, url=index_posting(1)["url"], application_url=index_posting(2)["url"])
    index_store.record_source_read(claim(SLOT + timedelta(hours=12)),
        BoardRead({"id": sources[BOARD], "kind": "greenhouse"}, [index_posting(5, url=index_posting(2)["url"]), bridge]))
    assert index_rows(f"{LINKS} ORDER BY o.id") == [{"state": "open", "sources": sorted(sources.values())}, {"state": "merged", "sources": []}]
    merged, = index_rows("SELECT id FROM rolewatch_index.openings WHERE state='merged'")
    with store.db(control=True) as conn:
        assert index_openings.unmerge_opening(conn, merged["id"])
    # Each board's postings return to their own opening.
    assert index_rows(f"{LINKS} ORDER BY o.id") == [{"state": "open", "sources": [sources[BOARD]]},
                                                    {"state": "open", "sources": sorted(sources.values())}]


def test_a_posting_confirmed_gone_closes_even_when_the_read_is_held_or_partial(boards):
    sources = {row["url"]: row["id"] for row in index_rows("SELECT id,url FROM rolewatch_index.sources")}
    board = {"id": sources[BOARD], "kind": "greenhouse"}
    run = claim(SLOT)
    index_store.record_source_read(run, BoardRead(board, [index_posting(n) for n in (1, 2, 3)]))
    index_store.record_source_read(run,
        BoardRead({"id": sources[OTHER_BOARD], "kind": "greenhouse"}, [index_posting(4)]))
    opening = {row["posting_key"]: row["opening_id"] for row in index_rows(
        "SELECT posting_key,opening_id FROM rolewatch_index.posting_presence")}
    with store.db(control=True) as conn:
        assert index_openings.merge_openings(conn, opening["custom:4"], opening["custom:3"], "model", {})
        index_sources.finish_crawl(conn, run, "complete")
    # A read listing nothing is held, but the two postings whose pages are gone still close. The merged opening
    # stays open, since the other board still lists it.
    run = claim(SLOT + timedelta(hours=12))
    step = index_store.record_source_read(run, BoardRead(board, [], gone={"custom:2", "custom:3"}))
    assert (step["held_for_review"], step["closed"]) == (True, 1)
    with store.db(control=True) as conn:
        index_sources.finish_crawl(conn, run, "complete")

    def states():
        return [row["state"] for row in index_rows("SELECT state FROM rolewatch_index.openings WHERE id=ANY(%s) ORDER BY id",
                                                   [opening[f"custom:{n}"] for n in (1, 2, 3)])]
    assert states() == ["open", "closed", "open"]
    # A partial read closes a posting confirmed gone too.
    index_store.record_source_read(claim(SLOT + timedelta(hours=24)),
        BoardRead(board, [], failure=TimeoutError(), gone={"custom:1"}))
    assert states() == ["closed", "closed", "open"]


def test_unmerge_uses_latest_requisition_presence_after_a_complete_read(boards):
    sources = {row["url"]: row["id"] for row in index_rows("SELECT id,url FROM rolewatch_index.sources")}
    source = sources[BOARD]
    run = claim(SLOT)
    index_store.record_source_read(run,
        BoardRead({"id": source, "kind": "greenhouse"}, [index_posting(1), index_posting(2)]))
    index_store.record_source_read(run,
        BoardRead({"id": sources[OTHER_BOARD], "kind": "greenhouse"}, [index_posting(3)]))
    with store.db(control=True) as conn:
        ids = [row["id"] for row in conn.execute("SELECT id FROM rolewatch_index.openings ORDER BY id")]
        assert index_openings.merge_openings(conn, ids[1], ids[0], "model", {})
        index_sources.finish_crawl(conn, run, "complete")
    run = claim(SLOT + timedelta(hours=12))
    index_store.record_source_read(run, BoardRead({"id": source, "kind": "greenhouse"}, [index_posting(1)]))
    with store.db(control=True) as conn:
        assert list(index_store.known_postings(conn, {"id": source, "kind": "greenhouse"})) == ["custom:1"]
        assert index_openings.unmerge_opening(conn, ids[1])
        assert [index_state(conn, opening)["state"] for opening in ids] == ["open", "closed", "open"]
        assert list(index_store.known_postings(conn, {"id": sources[OTHER_BOARD], "kind": "greenhouse"})) == ["custom:3"]


def test_an_unchanged_copy_seen_again_shows_and_an_older_read_never_overwrites_a_newer_one(boards):
    sources = {row["url"]: row["id"] for row in index_rows("SELECT id,url FROM rolewatch_index.sources")}
    board, other = {"id": sources[BOARD], "kind": "greenhouse"}, {"id": sources[OTHER_BOARD], "kind": "greenhouse"}
    crawls = iter(range(0, 120, 12))

    def read(source, postings, **options):
        run = claim(SLOT + timedelta(hours=next(crawls)))
        step = index_store.record_source_read(run, BoardRead(source, postings, **options))
        with store.db(control=True) as conn:
            index_sources.finish_crawl(conn, run, "complete")
        return step
    read(board, [index_posting(1, title="Board title")])
    # The other board lists the same job, so its copy shows until the first board sees its own again.
    read(other, [index_posting(1, title="Other title")])
    assert openings() == {"Other title": "open"}
    read(board, [index_posting(1, title="Board title")])
    assert openings() == {"Board title": "open"}
    # A read that started before the source's latest saved read changes nothing.
    started = datetime.now(UTC)
    read(board, [index_posting(1, title="Board title")], started=started)
    assert read(board, [index_posting(1, title="Stale title")], started=started - timedelta(minutes=5))["seen"] == 0
    assert openings() == {"Board title": "open"}


def test_an_identity_bridge_merges_and_once_reversed_stays_split_after_one_side_later_merges(index_conn):
    older = list_posting(index_conn, BOARD, index_posting(1))
    survivor = list_posting(index_conn, OTHER_BOARD, index_posting(3))
    newer = list_posting(index_conn, OTHER_BOARD, index_posting(2))
    # A posting whose keys reach two openings merges them.
    bridge = index_posting(4, url=index_posting(1)["url"], application_url=index_posting(2)["url"])
    assert list_posting(index_conn, BOARD, bridge) == older
    assert index_conn.execute("SELECT method,into_id FROM rolewatch_index.opening_merges WHERE opening_id=%s",
                              (newer,)).fetchall() == [{"method": "identity_key", "into_id": older}]
    assert index_openings.unmerge_opening(index_conn, newer)
    # The reversed merge holds when the bridge and either side are listed again.
    for posting, url, expected in [(index_posting(2), OTHER_BOARD, newer), (bridge, BOARD, older)]:
        assert list_posting(index_conn, url, posting) == expected
    assert index_state(index_conn, newer)["state"] == "open"
    assert index_openings.merge_openings(index_conn, newer, survivor, "identity_key", {})

    assert list_posting(index_conn, OTHER_BOARD, index_posting(2)) == survivor
    assert index_state(index_conn, survivor)["state"] == "open"


def test_workday_postings_join_only_by_requisition(index_conn):
    for url in WVU_SITES:
        index_sources.register_source(index_conn, "workday", url, "WVU Medicine", "workspace")
    # The URL IDs of two requisitions used to be cut to the same alias, "jr26".
    nurse = list_posting(index_conn, WVU_SITES[0], workday_posting("JR26-51933", "Nurse"))
    therapist = list_posting(index_conn, WVU_SITES[0], workday_posting("JR26-33311", "Therapist"))
    assert nurse != therapist
    # A URL can add a revision the requisition lacks. The requisition on the tenant's other site is the same opening,
    # and the URL as written still names it.
    revised = workday_posting("R-2729682", "Engineer", url_requisition="R-2729682-1")
    engineer = list_posting(index_conn, WVU_SITES[0], revised)
    assert list_posting(index_conn, WVU_SITES[1], {**revised, "url": revised["url"].replace("WVUH", "Careers")}) == engineer
    assert set(job_store.identity_keys({"url": revised["url"]})) <= set(index_state(index_conn, engineer)["identity_keys"])


@pytest.mark.parametrize("newer_operation", ["match", "resume"])
def test_guest_resume_prefills_skills_and_rejects_a_superseded_upload(disposable_database, monkeypatch, newer_operation):
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    titles = ["Data Engineer", "Analytics Engineer", "Data Analyst", "Data Lead", "ETL Developer"]
    skills = ["SQL", "Python", "dbt", "Airflow", "PostgreSQL", "Snowflake"]
    monkeypatch.setattr(guest_preview.resume, "model_suggestions", lambda _: (
        {"work_history": [{"id": str(i), "title": title} for i, title in enumerate(titles)]}, {}, skills, []))
    with store.connection_pool(max_size=guest_preview.POOL_SIZE) as pool:
        monkeypatch.setattr(api.app.state, "guest_pool", pool, raising=False)
        client = TestClient(api.app)
        response = client.post("/internal/guest-preview/resume", content="\n".join([*titles, *skills]),
                               headers={"content-type": "text/plain"})
        assert response.status_code == 200
        preview_id = response.json()["preview_id"]
        parse = api_profile._resume_text

        async def parse_after_newer_operation(request):
            if newer_operation == "resume":
                guest_preview.reserve_resume(UUID(preview_id))
            else:
                with store.db(control=True) as conn:
                    guest_preview._reserve_preview(conn, UUID(preview_id))
            return await parse(request)

        monkeypatch.setattr(api_profile, "_resume_text", parse_after_newer_operation)
        stale = client.post("/internal/guest-preview/resume", content="Late résumé",
                            headers={"content-type": "text/plain", "x-preview-id": preview_id})
        assert stale.status_code == 422
        mismatched = client.post("/internal/guest-preview", json={
            "preview_id": preview_id, "resume_revision": str(uuid4()),
            "answers": {"titles": ["Data Engineer"], "residence": "BR"},
        })
        assert mismatched.status_code == 412
    result = response.json()
    assert result["titles"] == titles[:4]
    assert result["skills"] == skills[:5]
    with store.db(control=True) as conn:
        profile = conn.execute("SELECT profile FROM rolewatch_control.guest_previews WHERE id=%s",
                               (result["preview_id"],)).fetchone()["profile"]
    assert [guest_preview.resume.skill_name(fact) for fact in profile["facts"] if fact["id"].startswith("skill-")] == skills
    assert [role["title"] for role in profile["work_history"]] == titles


def test_guest_preview_screens_the_best_openings_flags_unknowns_and_carries_answers_into_a_new_account(
        boards, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    monkeypatch.setenv("INFERENCE_DAILY_USD", "0.002")
    text = "This is a remote role. Applicants must live in the United States."
    us_only, unread, brazil = (index_posting(number, title=f"Engineer {number}", description=f"{text} {number}")
                               for number in (1, 2, 3))
    location, detail = digests([description_facts.LOCATION_STEP, description_facts.STEP]).values()
    with store.db(control=True) as conn:
        for posting in (us_only, unread, brazil):
            list_posting(conn, BOARD, posting)
        for posting, area in ((us_only, ["US"]), (brazil, ["BR"])):
            claim_ = Claim(value=WorkOption(mode="remote", hiring_area=area), source="description",
                           ref="description", quote=posting["description"])
            store.save_posting_facts(location, index_store.location_digest(posting, index_version.read_board_facts("greenhouse", posting)),
                                     PostingFacts(work_options=Fact(claims=[claim_])), conn=conn)
        store.save_posting_facts(detail, description_facts.read_key(brazil), PostingFacts(), conn=conn)

    def query_vectors(*_):
        matching_cost = Decimal("0.001")
        paid_usage.record_usage(paid_usage.reserve_call("embedding", matching_cost), estimated_dollars=matching_cost)
        return []

    def unexpected_dispatch(*_, **__):
        pytest.fail("Matching was funded, but there is no budget left for a model call")

    monkeypatch.setattr(index_match, "query_vectors", query_vectors)
    monkeypatch.setattr(paid_usage, "OpenAI", lambda **_: nullcontext(
        SimpleNamespace(responses=SimpleNamespace(create=unexpected_dispatch))))
    monkeypatch.setattr(paid_usage, "count_response_input", lambda *_: 4096)
    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", unexpected_dispatch)
    with store.connection_pool(max_size=guest_preview.POOL_SIZE) as pool:
        monkeypatch.setattr(api.app.state, "guest_pool", pool, raising=False)
        client = TestClient(api.app)
        answers = {"titles": ["Data Engineer"], "residence": "BR", "work_arrangements": ["remote"]}
        for invalid_pay in ({"salary_minimum": -1}, {"pay_currency": "usd"}):
            assert client.post("/internal/guest-preview", json={"answers": answers | invalid_pay}).status_code == 422
        response = client.post("/internal/guest-preview", json={"answers": answers})
    assert response.status_code == 200
    preview_id = response.json()["preview_id"]
    matches = response.json()["matches"]
    # Confirmed Brazil ranks first, the unread opening stays flagged, and the US-only opening is excluded.
    assert [(match["title"], match["work_location"], match["needs_review"]) for match in matches] == [
        ("Engineer 3", {"arrangement": "remote", "places": ["Brazil"]}, False), ("Engineer 2", None, True)]
    # With the work they want described, signing up starts the account's first search.
    with store.db(control=True) as conn:
        conn.execute("""UPDATE rolewatch_control.guest_previews
                        SET criteria = jsonb_set(criteria, '{skills}', '["Build data pipelines"]') WHERE id=%s""",
                     (preview_id,))
    monkeypatch.setattr(screening_runs, "model_configured", lambda: True)
    workspace, _ = workspace_store.provision_workspace("user_alice", "alice@example.test")
    with store.bind_workspace(workspace):
        revision = UUID(response.json()["revision"])
        assert guest_preview.claim(preview_id, uuid4()) == "stale"
        with monkeypatch.context() as failed_save:
            failed_save.setattr(guest_preview, "save_profile", Mock(side_effect=ValueError("profile save failed")))
            with pytest.raises(ValueError, match="profile save failed"):
                guest_preview.claim(preview_id, revision)
        assert guest_preview.claim(preview_id, revision) == "claimed"
        assert guest_preview.claim(preview_id, revision) == "stale"
        with store.db() as conn:
            saved = workspace_store.profile_data(conn)
            assert conn.execute("SELECT count(*) AS total FROM runs WHERE kind='search'").fetchone()["total"] == 1
    assert (saved["criteria"]["titles"], saved["criteria"]["residence"]) == (["Data Engineer"], "BR")


@pytest.mark.parametrize(("passed", "drafts", "expected"), [
    pytest.param(range(6, 20), (), (12, 11, 10), id="ranked-shortlist"),
    pytest.param(range(15, 20), (1, 2, 3), (17, 16, 15), id="backfill-past-failed-fits"),
    pytest.param((1,), (), (1,), id="screening-deadline"),
])
def test_guest_preview_ranks_completed_screening_first(boards, monkeypatch, passed, drafts, expected):
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    with store.db(control=True) as conn:
        for number in range(1, 20):
            list_posting(conn, BOARD, index_posting(number, title=f"Data Engineer {number}"))
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    stop_at_deadline = len(passed) == 1
    if stop_at_deadline:
        ticks = iter([0, 0, guest_preview.START_SCREENING_SECONDS])
        monkeypatch.setattr(guest_preview, "monotonic", lambda: next(ticks))

    screened, refilled = [], Event()

    def screen(envelope, *, saved_facts_only, **_):
        posting = envelope["posting"]
        number = int(posting["title"].split()[-1])
        screened.append(number)
        assert saved_facts_only == (number > guest_preview.MAX_COLD_CANDIDATES)
        if number == guest_preview.PARALLEL + 1:
            refilled.set()
        if number == 1 and not stop_at_deadline:
            assert refilled.wait(timeout=5)
        if number in drafts:
            return posting, {"outcome": "needs_review"}, True
        if number in passed:
            return posting, {"outcome": "plausible", "preference_score": number}, False
        return posting, {"outcome": "excluded"}, False

    monkeypatch.setattr(guest_preview, "_screen", screen)
    with store.connection_pool(max_size=guest_preview.POOL_SIZE) as pool:
        monkeypatch.setattr(api.app.state, "guest_pool", pool, raising=False)
        response = TestClient(api.app).post("/internal/guest-preview", json={"answers": {
            "titles": ["Data Engineer"], "residence": "BR",
        }})

    assert response.status_code == 200
    assert [card["title"] for card in response.json()["matches"]] == [f"Data Engineer {number}" for number in expected]
    assert sorted(screened) == list(range(1, (guest_preview.PARALLEL if stop_at_deadline else max(expected)) + 1))
    with store.db(control=True) as conn:
        assert not conn.execute("SELECT 1 FROM rolewatch_index.read_demand LIMIT 1").fetchone()


@pytest.mark.parametrize("match_ready", [False, True], ids=["retryable-timeout", "partial-matches"])
def test_guest_preview_responds_before_slow_screening_and_preserves_its_lease(boards, monkeypatch, match_ready):
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    monkeypatch.setattr(guest_preview, "RESPONSE_SECONDS", 2.5 if match_ready else 1)
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    with store.db(control=True) as conn:
        for number in (1, 2, 3):
            list_posting(conn, BOARD, index_posting(number, title=f"Data Engineer {number}"))
    slow_started, finish, settled = Event(), Event(), Event()

    def screen(envelope, *, saved_facts_only, **_):
        assert not saved_facts_only
        posting = envelope["posting"]
        if posting["title"] != "Data Engineer 3":
            direct = posting["title"] == "Data Engineer 2"
            ranked = {"outcome": "plausible", "preference_score": 40 if direct else 90,
                      "preview_relationship": "target" if direct else "adjacent"}
            return posting, ranked if match_ready else None, False
        slow_started.set()
        assert finish.wait(timeout=10)
        return posting, {"outcome": "strong"}, False

    @asynccontextmanager
    async def test_lifespan(_app):
        yield

    preview = guest_preview.preview

    def track_settlement(reservation, progress):
        result = preview(reservation, progress)
        settled.set()
        return result

    monkeypatch.setattr(api.app.router, "lifespan_context", test_lifespan)
    monkeypatch.setattr(guest_preview, "preview", track_settlement)
    monkeypatch.setattr(guest_preview, "_screen", screen)
    with store.connection_pool(max_size=guest_preview.POOL_SIZE) as pool:
        monkeypatch.setattr(api.app.state, "guest_pool", pool, raising=False)
        with TestClient(api.app) as client:
            answers = {"titles": ["Data Engineer"], "residence": "BR"}
            preview_id = str(uuid4())
            stream = {"accept": "application/x-ndjson"}
            payload = {"answers": answers, "preview_id": preview_id}
            response = client.post("/internal/guest-preview", json=payload, headers=stream if match_ready else {})
            try:
                assert slow_started.is_set()
                assert response.status_code == (200 if match_ready else 504)
                if match_ready:
                    updates = [json.loads(line) for line in response.iter_lines()]
                    assert {"type": "checking", "checked": 2} in updates[:-1]
                    assert updates[-1]["status"] == 200 and "preview_id" not in updates[-1]
                    cards = updates[-1]["matches"]
                    assert [card["title"] for card in cards] == ["Data Engineer 2", "Data Engineer 1"]
                assert client.post("/internal/guest-preview", json=payload, headers=stream).status_code == 409
            finally:
                finish.set()
                assert settled.wait(timeout=5)
    with store.db(control=True) as conn:
        assert conn.execute("SELECT match_lease_expires_at FROM rolewatch_control.guest_previews WHERE id=%s",
                            (preview_id,)).fetchone()["match_lease_expires_at"] is None


def test_guest_preview_meters_screening_and_only_reuses_public_facts(boards, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    monkeypatch.setenv("GUEST_PREVIEW_DAILY_USD", "1")
    quote = "Fluent German is mandatory."
    previews = [str(uuid4()), str(uuid4())]
    resume_revision = str(uuid4())
    with store.db(control=True) as conn:
        list_posting(conn, BOARD, index_posting(1, description=quote))
        for preview_id in previews:
            conn.execute("""INSERT INTO rolewatch_control.guest_previews (id, profile)
                VALUES (%s, %s)""", (preview_id, Jsonb({"languages": ["German: beginner"], "_resume_revision": resume_revision})))

    matching_cost = Decimal("0.001")

    def query_vectors(*_, **_kwargs):
        paid_usage.record_usage(paid_usage.reserve_call("embedding", matching_cost), estimated_dollars=matching_cost)
        return []

    detail = description_facts.DetailReading.model_validate({
        "application_requirements": [], "employment": {"employment_types": [], "local_payroll_only": None},
        "pay": [], "employer_hq_country": None, "required_languages": [], "role_level": None,
        "duties_and_skills": {"statements": []}, "primary_work": []})
    fit = graph.FitAssessment(outcome="plausible", reason="Experience needs review.", evidence=[], uncertainties=[],
                              primary_work="unclear", requirements_fit="unknown", central_duty=None,
                              language_conflict=graph.LanguageConflict(quote=quote))
    confirmation = graph.ConflictConfirmation(confirmed=False)
    tokens = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
    calls = []

    def dispatch(model, _messages, *, config):
        assert store.current_workspace_id() == INDEX_WORKSPACE_ID
        assert config["configurable"]["rolewatch_openai_request"] == "budgeted"
        assert store._pool.get() is pool
        calls.append(model.schema)
        config["callbacks"][0].usage_metadata[model.name.partition(":")[2]] = tokens
        if model.schema is description_facts.DetailReading:
            return detail
        rank = graph.PreviewRank(score=60, relationship="unclear", duty_quote=None, fit_reason=None)
        parsed = {graph.FitAssessment: fit, graph.PreviewRank: rank}.get(model.schema, confirmation)
        return {"parsed": parsed, "raw": None, "parsing_error": None}

    monkeypatch.setattr(index_match, "query_vectors", query_vectors)
    monkeypatch.setattr(paid_usage._StructuredOpenAI, "invoke", dispatch)
    answers = {"titles": ["Data Engineer", "Analytics Engineer", "Data Analyst", "Data Lead", "ETL Developer"],
               "skills": ["Build data pipelines", "Python"],
               "residence": "BR", "work_arrangements": ["remote"]}
    with store.connection_pool(max_size=guest_preview.POOL_SIZE) as pool:
        monkeypatch.setattr(api.app.state, "guest_pool", pool, raising=False)
        client = TestClient(api.app)
        for preview_id in previews:
            response = client.post("/internal/guest-preview", json={
                "preview_id": preview_id, "answers": answers, "resume_revision": resume_revision,
            })
            assert response.status_code == 200
            assert response.json()["preview_id"] == preview_id
            assert [card["title"] for card in response.json()["matches"]] == ["Data Engineer"]
        # Today's spend still leaves room for matching, but the next fit reservation is too large.
        monkeypatch.setenv("GUEST_PREVIEW_DAILY_USD", "0.004")
        response = client.post("/internal/guest-preview", json={
            "preview_id": previews[-1], "answers": answers, "resume_revision": resume_revision,
        })
        assert response.status_code == 429
        assert response.json()["preview_id"] == previews[-1]

    # The second guest reuses public facts and makes new private calls. The denied preview dispatches neither.
    assert calls == [description_facts.DetailReading,
                     *([graph.FitAssessment, graph.ConflictConfirmation, graph.PreviewRank] * 2)]
    model_cost = paid_usage._openai_cost(graph.FIT_MODEL.partition(":")[2], tokens)
    with store.db(control=True) as conn:
        assert conn.execute("SELECT count(*) AS n FROM screening_replies").fetchone()["n"] == 0
        criteria = conn.execute("SELECT criteria FROM rolewatch_control.guest_previews WHERE id=%s",
                                (previews[-1],)).fetchone()["criteria"]
        assert (criteria["titles"], criteria["skills"]) == (answers["titles"], answers["skills"])
        assert [tuple(row.values()) for row in conn.execute("""SELECT budget, spent_dollars, reserved_dollars
            FROM rolewatch_control.daily_budgets WHERE workspace_id=%s ORDER BY budget""", (INDEX_WORKSPACE_ID,))] == [
            ("guest_preview", 3 * matching_cost + 6 * model_cost, 0), ("shared_reads", model_cost, 0)]
        assert [tuple(row.values()) for row in conn.execute("""SELECT provider, calls, estimated_dollars,
            reserved_dollars, unreported_dollars FROM rolewatch_control.provider_usage
            WHERE workspace_id=%s ORDER BY provider""", (INDEX_WORKSPACE_ID,))] == [
            ("embedding", 3, 3 * matching_cost, 0, 0), ("openai", 7, 7 * model_cost, 0, 0)]


def test_guest_retry_waits_for_the_running_match(disposable_database, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    preview_id = uuid4()
    matching, finish = Event(), Event()
    calls = []

    def screen(criteria, _profile, _progress):
        calls.append(criteria["titles"])
        matching.set()
        assert finish.wait(timeout=10)

    monkeypatch.setattr(guest_preview, "_screen_best", screen)
    request = {"preview_id": str(preview_id), "answers": {"titles": ["Data Engineer"], "residence": "BR"}}

    def post(payload=request):
        return TestClient(api.app).post("/internal/guest-preview", json=payload)

    def status():
        response = TestClient(api.app).get("/internal/guest-preview/status", params={"preview_id": str(preview_id)})
        assert response.status_code == 200
        return response.json()

    with store.connection_pool(max_size=guest_preview.POOL_SIZE) as pool, ThreadPoolExecutor(max_workers=1) as requests:
        monkeypatch.setattr(api.app.state, "guest_pool", pool, raising=False)
        workspace, _ = workspace_store.provision_workspace("user_retry", "retry@example.test")
        original = requests.submit(post)
        try:
            assert matching.wait(timeout=10)
            assert status()["revision"]
            assert post({"preview_id": str(preview_id), "answers": {
                **request["answers"], "titles": ["Analytics Engineer"]}}).status_code == 409
            with store.db(control=True) as conn:
                assert conn.execute("""SELECT criteria->'titles' AS titles FROM rolewatch_control.guest_previews
                                       WHERE id=%s AND match_lease_expires_at>now()""",
                                    (preview_id,)).fetchone() == {"titles": ["Data Engineer"]}
            with store.bind_workspace(workspace):
                assert guest_preview.claim(preview_id, UUID(status()["revision"])) == "claimed"
            assert post().status_code == 409
            assert calls == [["Data Engineer"]]
        finally:
            finish.set()
        assert original.result(timeout=10).status_code == 200
        # An abandoned match can be retried after its lease expires.
        with store.db(control=True) as conn:
            conn.execute("""UPDATE rolewatch_control.guest_previews SET match_lease_expires_at=now()-interval '1 second'
                            WHERE id=%s""", (preview_id,))
        retried = post()
        assert (retried.status_code, retried.json()["preview_id"]) == (200, str(preview_id))
        with store.db(control=True) as conn:
            conn.execute("SELECT FROM rolewatch_control.guest_previews WHERE id=%s FOR UPDATE", (preview_id,))
            assert requests.submit(post).result(timeout=8).status_code == 409
        with store.db(control=True) as conn:
            conn.execute("""UPDATE rolewatch_control.guest_previews SET created_at=now()-interval '2 days'
                            WHERE id=%s""", (preview_id,))
        # A stale cookie needs a new ID. An earlier signup claim cannot take the new preview.
        assert status()["revision"] is None
        assert post().status_code == 410
        with store.bind_workspace(workspace):
            assert guest_preview.claim(preview_id, UUID(retried.json()["revision"])) == "stale"
        assert calls == [["Data Engineer"], ["Data Engineer"]]


def test_overlapping_guest_previews_keep_connections_free_for_nested_fact_reads(boards, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_AUTH_MODE", "workos")
    matching = Barrier(3, timeout=10)
    concurrent_reads = Barrier(guest_preview.COLD_READS, timeout=1)
    slots = BoundedSemaphore(guest_preview.COLD_READS)

    def match(_workspace, brief, _settings, **_options):
        title, = brief["titles"]
        matching.wait()
        postings = [{"id": number, "posting": index_posting(f"{title[-1]}{number}", title=f"{title} Opening {number}",
                                                            index_board_version="fixture", board_facts={})}
                    for number in (1, 2)]
        return index_match.MatchResult(postings, False)

    @contextmanager
    def claim(step, key):
        assert slots.acquire(blocking=False), "A cold read started without a free slot"
        try:
            with store.claim_posting_facts(step, key):
                with suppress(BrokenBarrierError):
                    concurrent_reads.wait()
                yield
        finally:
            slots.release()

    monkeypatch.setattr(guest_preview.read_reuse, "SAVED_FACTS", guest_preview.read_reuse.SAVED_FACTS._replace(claim=claim))
    monkeypatch.setattr(index_match, "match", match)
    monkeypatch.setattr(graph, "assess_preview_preference",
                        lambda _envelope, **_options: ({"preference_score": 60}, 0))
    monkeypatch.setattr(description_facts, "extract", lambda *_: (PostingFacts(), None))
    with store.connection_pool(max_size=guest_preview.POOL_SIZE) as pool, ThreadPoolExecutor(max_workers=3) as requests:
        monkeypatch.setattr(api.app.state, "guest_pool", pool, raising=False)

        def preview(number):
            return TestClient(api.app).post("/internal/guest-preview", json={"answers": {
                "titles": [f"Data Engineer {number}"], "residence": "BR", "work_arrangements": ["remote"]}})

        responses = list(requests.map(preview, (1, 2, 3)))

    assert [response.status_code for response in responses] == [200] * 3
    assert [len(response.json()["matches"]) for response in responses] == [2] * 3
