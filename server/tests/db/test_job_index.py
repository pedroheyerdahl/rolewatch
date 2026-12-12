import json
import threading
from array import array
from base64 import b64encode
from collections import Counter
from concurrent.futures import CancelledError
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import chain
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from openai import APIStatusError, OpenAIError
from psycopg import sql
from psycopg.errors import InsufficientPrivilege
from psycopg.types.json import Jsonb

from rolewatch import (api, closure_audit, countries, description_facts, employers, guest_preview, index_cascade, index_crawl,
                       index_dedup, index_facts_batch, index_match, index_retention, index_store, index_version,
                       paid_usage, pilot, screening_runs, source_http, store, title_triage, worker)
from rolewatch.ai_steps import digests, reading_digests
from rolewatch import index_facts
from rolewatch.boards.facts import board_facts
from rolewatch.boards import ats_identity_key, ats_lead, posting_key, url_identity_key, workday
from rolewatch.collector import PartialBoardRead, collect
from rolewatch.config import INDEX_SUBJECT, INDEX_WORKSPACE_ID, LOCAL_WORKSPACE_ID
from rolewatch.eligibility import Settings, check, search_keys
from rolewatch.index_match import ensure_search_indexes
from rolewatch.evals.targets import index_match as match_target
from rolewatch.evals.targets.index_match import backtest
from rolewatch.posting_facts import Claim, Fact, PostingFacts, WorkOption, merge
from rolewatch.queues import ON_BOARD

BOARD = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
LOCATION_SILENT = description_facts.location_silent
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
    monkeypatch.setattr(index_crawl, "model_configured", lambda: False)
    with store.db(control=True) as conn:
        for name, url in (("Acme", BOARD), ("Globex", OTHER_BOARD)):
            index_store.register_source(conn, "greenhouse", url, name, "workspace")
            state.rows[url] = []
    return state


def crawl(hours=0, scope="boards"):
    """Run the scope's crawl for the slot that many hours after SLOT, as if it were that slot now, so a rolling run
    reads until the next slot's."""
    now, due_slot = SLOT + timedelta(hours=hours), index_store.due_slot
    with patch.object(index_store, "due_slot", lambda _: due_slot(now)):
        index_crawl.crawl_tick(uuid4(), scope, now=now)


def index_rows(sql, *args):
    with store.db(control=True) as conn:
        return conn.execute(sql, args).fetchall()


def settled_scan(conn):
    """A facts scan whose horizon is past every read saved so far. Another test's open transaction can hold the real
    horizon back, which keeps keys stale and the opening in the pool."""
    keys = index_facts.location_keys_scan(conn)
    return keys._replace(horizon=conn.execute("SELECT pg_current_xact_id() AS xid").fetchone()["xid"])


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


def test_closure_audit_reads_boards_again_and_saves_a_weekly_scorecard_of_wrong_opens_and_closes(boards, monkeypatch):
    boards.rows[BOARD] = [listing(1), listing(2), listing(3)]
    crawl()
    boards.rows[BOARD] = [listing(1), listing(2)]
    crawl(12)
    with store.db(control=True) as conn:
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'rolewatch:local')",
                     (LOCAL_WORKSPACE_ID,))
        store._initialize_workspace(conn, LOCAL_WORKSPACE_ID)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,restore_override)
                        VALUES ('two','Engineer 2','Acme',%s,'v1','{"raw":{}}','{"restored_from":"skipped"}')""",
                     (f"{ACME_JOB}2",))
        conn.execute("""INSERT INTO index_job_openings(job_id,opening_id)
                        SELECT 'two',id FROM rolewatch_index.openings WHERE title='Engineer 2'""")
    # Engineer 2 left the board after the last crawl, and the board lists the closed Engineer 3 again.
    boards.rows[BOARD] = [listing(1), listing(3)]

    closure_audit.audit_tick()
    monkeypatch.setattr(closure_audit, "_next_check", 0.0)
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
                        SELECT DISTINCT 'step',read_digest,'{}'::jsonb FROM rolewatch_index.posting_versions""")
        shared = conn.execute("""UPDATE rolewatch_index.posting_versions v SET read_digest=(
                                     SELECT read_digest FROM rolewatch_index.posting_versions
                                     WHERE opening_id=%s AND posting->>'description' NOT LIKE '%%Now hiring.')
                                 WHERE opening_id=%s RETURNING read_digest""",
                              (ids["Engineer 2"], ids["Engineer 1"])).fetchone()["read_digest"]
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'rolewatch:local')",
                     (LOCAL_WORKSPACE_ID,))
        store._initialize_workspace(conn, LOCAL_WORKSPACE_ID)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        # An application pins Engineer 3.
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,status)
                        VALUES ('three','Engineer 3','Acme',%s,'v1','{"raw":{}}','Submitted')""", (f"{ACME_JOB}3",))
        conn.execute("INSERT INTO index_job_openings(job_id,opening_id) VALUES ('three',%s)", (ids["Engineer 3"],))

    def versions():
        return {(row["title"], row["trimmed"]): row["n"] for row in index_rows("""
            SELECT o.title,v.posting->>'trimmed' AS trimmed,count(*) AS n FROM rolewatch_index.posting_versions v
            JOIN rolewatch_index.openings o ON o.id=v.opening_id GROUP BY 1,2""")}

    before = versions()
    assert before[("Engineer 2", None)] == 2
    dry = index_retention.trim(lambda: None, apply=False)
    assert versions() == before
    assert {step: total["rows"] for step, total in dry["steps"].items()} == {
        "embeddings": 4, "versions": 1, "saved_facts": 3, "excerpts": 1, "records": 1, "openings": 1}

    applied = index_retention.trim(lambda: None, apply=True)
    assert applied["steps"]["openings"]["rows"] == 1
    assert {key: n for key, n in versions().items() if key[0] in ENGINEERS} == {
        ("Engineer 1", None): 1, ("Engineer 2", "excerpt"): 1, ("Engineer 3", None): 1, ("Engineer 4", "record"): 1}
    # Only open postings keep their embeddings, and its text keeps the saved read it shares.
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.embeddings") == [{"n": 11}]
    assert {row["read_digest"] for row in index_rows("SELECT read_digest FROM rolewatch_index.saved_facts")} >= {shared}
    excerpt, = index_rows("""SELECT v.posting,v.board_facts_revision FROM rolewatch_index.posting_versions v
                             JOIN rolewatch_index.openings o ON o.id=v.opening_id WHERE o.title='Engineer 2'""")
    assert len(excerpt["posting"]["description"]) == index_dedup.DEDUP_DESCRIPTION_CHARS
    assert "raw" not in excerpt["posting"] and excerpt["posting"]["title"] == "Engineer 2"
    assert excerpt["board_facts_revision"] is None

    # Past dedup's window only a record stays.
    record, = index_rows("""SELECT v.posting FROM rolewatch_index.posting_versions v
                            JOIN rolewatch_index.openings o ON o.id=v.opening_id WHERE o.title='Engineer 4'""")
    assert "description" not in record["posting"]

    # Listed again with the same text, the posting gets its full text back.
    boards.rows[BOARD] = [listing(1, content=long_text), listing(2, content=long_text + " Now hiring.")] + stay
    crawl(36)
    reopened, = index_rows("""SELECT o.state,v.posting FROM rolewatch_index.openings o
                              JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
                              WHERE o.title='Engineer 2'""")
    assert reopened["state"] == "open" and "trimmed" not in reopened["posting"]
    assert reopened["posting"]["description"].endswith("Now hiring.")

    # The worker's daily run is a dry run until retention is turned on, and saves what it would remove.
    index_retention.retention_tick()
    card, = index_rows("SELECT scorecard FROM rolewatch_index.coverage_scorecards WHERE sample='retention'")
    assert card["scorecard"]["applied"] is False


def test_crawl_embeds_new_versions_once_and_ranks_only_the_current_version(boards, monkeypatch):
    boards.rows[BOARD] = [listing(1)]
    vectors_by_text = {"Engineer 1\nBuild data pipelines.": [1, 0],
                       "Engineer 1\nBuild streaming pipelines.": [0, 1],
                       "Data engineer": [1, 0], "Pipeline engineer": [-1, 0]}
    embedded = []

    def embed(_model, texts, **_):
        assert store.current_workspace_id() == INDEX_WORKSPACE_ID
        embedded.extend(texts)
        return [vectors_by_text[text] for text in texts], 0

    monkeypatch.setattr(index_crawl, "model_configured", lambda: True)
    monkeypatch.setattr(index_match, "invoke_embedding", embed)
    crawl()
    index_crawl.embed_tick()
    opening, = index_rows("SELECT id FROM rolewatch_index.openings")
    brief = {"titles": ["Data engineer", "Pipeline engineer"], "skills": []}
    with store.bind_workspace(INDEX_WORKSPACE_ID):
        vectors = index_match.query_vectors(brief, index_match.RANKING_ENGINE)
    with store.db(control=True) as conn:
        assert index_match.rank(conn, brief, vectors, Settings()) == [(opening["id"], 1.0)]

    boards.rows[BOARD] = [listing(1, metadata=[{"name": "Employment type", "value": "Part-time"}])]
    crawl(12)
    index_crawl.embed_tick()
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.posting_versions") == [{"n": 2}]
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.embeddings") == [{"n": 1}]
    assert index_rows("""SELECT v.board_facts#>>'{employment_types,claims,0,value}' AS employment
                         FROM rolewatch_index.openings o JOIN rolewatch_index.posting_versions v
                         ON (v.opening_id,v.version)=(o.id,o.current_version)""") == [{"employment": "part-time"}]

    boards.rows[BOARD] = [listing(1, content="Build streaming pipelines.")]
    crawl(24)
    crawl(36)
    index_crawl.embed_tick()
    with store.db(control=True) as conn:
        assert index_match.rank(conn, brief, vectors, Settings(), opening_ids=[opening["id"]]) == [(opening["id"], 0.0)]
        assert index_match.rank(conn, brief, vectors, Settings(), opening_ids=[opening["id"] + 1]) == []
    assert embedded.count("Engineer 1\nBuild data pipelines.") == 1
    assert embedded.count("Engineer 1\nBuild streaming pipelines.") == 1
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.embeddings") == [{"n": 2}]

    opening_id = opening["id"]
    with store.db(control=True) as conn:
        row, _, _ = next(index_store.match_facts(conn, [opening_id], ()))
        ref = {index_version.INDEX_BOARD_VERSION: row["version"], "key": conn.execute(
            "SELECT posting_key FROM rolewatch_index.posting_presence WHERE opening_id=%s", (opening_id,)).fetchone()["posting_key"]}
    old_revision = index_version.BOARD_FACTS_REVISION
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.posting_versions SET board_facts_revision='zzz' WHERE version=%s",
                     (row["version"],))
    monkeypatch.setattr(index_version, "BOARD_FACTS_REVISION", "updated-reader")
    replacement = PostingFacts(employer=Fact(claims=[Claim(value="Acme Inc.", source="board_field",
                                                            ref="company", quote="Acme")]))
    reader = Mock(return_value=replacement)
    monkeypatch.setattr(index_version, "board_facts", reader)
    reads_before = list(boards.reads)
    store.migrate(provision_local=True)
    monkeypatch.setattr(api, "local_workspace_id", lambda: LOCAL_WORKSPACE_ID)
    with TestClient(api.app):
        reader.assert_not_called()
    with store.db(control=True) as conn:  # Until the refresh saves them, the new reader reads the saved payload.
        assert next(index_store.match_facts(conn, [opening_id], ()))[1] == replacement
        assert reader.call_args.args[2]["description"] == "Build streaming pipelines."
        matched = index_store.match_postings(conn, [(opening_id, row["version"])])[0]["posting"]
        assert matched[index_version.INDEX_BOARD_VERSION] == row["version"]
        assert PostingFacts.model_validate(matched["board_facts"]) == replacement
        assert PostingFacts.model_validate(store.with_board_facts(ref, conn=conn)["board_facts"]) == replacement
        # A screening queued with no version reads the version its key now shows.
        unversioned = {**ref, index_version.INDEX_BOARD_VERSION: None}
        assert PostingFacts.model_validate(store.with_board_facts(unversioned, conn=conn)["board_facts"]) == replacement
    with monkeypatch.context() as older_worker:
        older_worker.setattr(index_version, "BOARD_FACTS_REVISION", old_revision)
        assert index_store.refresh_board_facts() == 0
    reader.reset_mock()
    assert index_store.refresh_board_facts() == 3
    assert boards.reads == reads_before and reader.call_count == 3
    with store.db(control=True) as conn:
        newer, board, _ = next(index_store.match_facts(conn, [opening_id], ()))
        assert newer["version"] == row["version"] and board == replacement
        assert store.with_board_facts(ref, conn=conn)["board_facts"]["employer"]["state"] == "stated"
    collect_posts = index_crawl.collect
    monkeypatch.setattr(index_crawl, "collect",
                        lambda source: [{**posting, "workplace": "onsite"} for posting in collect_posts(source)])
    boards.rows[BOARD] = [listing(1, content="Build streaming pipelines.", updated_at="2026-12-04T00:00:00Z")]
    crawl(48)
    crawl(60)
    assert reader.call_count == 3
    with store.db(control=True) as conn:
        newer, board, _ = next(index_store.match_facts(conn, [opening_id], ()))
        assert newer["version"] == row["version"] and board == replacement
        assert conn.execute("SELECT count(*) AS n FROM rolewatch_index.posting_versions").fetchone()["n"] == 3


def test_embedding_pages_run_at_once_and_a_failure_stops_the_pass_with_one_event(boards, monkeypatch, caplog):
    boards.rows[BOARD] = [listing(1), listing(2)]
    monkeypatch.setattr(index_crawl, "model_configured", lambda: True)
    monkeypatch.setattr(index_match, "EMBEDDING_BATCH", 1)
    together = threading.Barrier(2, timeout=10)

    def embed(*_args, **_kwargs):
        # Each opening is its own page. Neither request fails until both are in flight.
        together.wait()
        raise OpenAIError("Embedding provider unavailable")

    monkeypatch.setattr(index_match, "invoke_embedding", embed)
    crawl()
    caplog.clear()
    assert index_crawl.embed_tick() == 0
    assert [record.message for record in caplog.records].count("index_embedding_failed") == 1


def test_embedding_error_preserves_saved_batches_and_the_crawl_scorecard(boards, monkeypatch):
    boards.rows[BOARD] = [listing(1), listing(2)]
    monkeypatch.setattr(index_crawl, "model_configured", lambda: True)
    monkeypatch.setattr(index_match, "EMBEDDING_REQUEST_BYTES", 60)
    embedded = []
    fail = True

    def embed(_model, texts, **_):
        text, = texts
        if fail and embedded:
            raise OpenAIError("Embedding provider unavailable")
        embedded.append(text)
        return [[1, 0]], 0

    monkeypatch.setattr(index_match, "invoke_embedding", embed)
    crawl()
    assert index_crawl.embed_tick() == 1
    assert len(openings()) == 2
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.embeddings") == [{"n": 1}]
    assert index_rows("SELECT state FROM rolewatch_index.crawl_runs") == [{"state": "complete"}]

    fail = False
    crawl(12)
    index_crawl.embed_tick()
    assert sorted(embedded) == ["Engineer 1\nBuild data pipelines.", "Engineer 2\nBuild data pipelines."]
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.embeddings") == [{"n": 2}]


def test_crawls_share_the_daily_embedding_cap_and_pick_up_older_open_postings(boards, monkeypatch):
    boards.rows[BOARD] = [listing(1), listing(2), listing(3)]
    crawl()
    boards.rows[BOARD].pop()
    monkeypatch.setattr(index_crawl, "model_configured", lambda: True)
    monkeypatch.setattr(index_match, "EMBEDDING_BATCH", 1)
    monkeypatch.setenv("INDEX_EMBEDDING_DAILY_USD", "0.000001")
    now = SLOT

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return now.astimezone(tz)

    monkeypatch.setattr(paid_usage, "datetime", Clock)
    requested = []

    def create(*, input, dimensions, **_):
        text, = input
        requested.append(text)
        vector = b64encode(array("f", [1.0] * dimensions).tobytes()).decode()
        return SimpleNamespace(data=[SimpleNamespace(index=0, embedding=vector)],
                               usage=SimpleNamespace(prompt_tokens=len(text.encode())))

    monkeypatch.setattr(paid_usage, "OpenAI", lambda **_: SimpleNamespace(embeddings=SimpleNamespace(create=create)))
    crawl(12)
    index_crawl.embed_tick()
    crawl(24)
    index_crawl.embed_tick()
    assert len(requested) == 1
    now += timedelta(days=1)
    crawl(36)
    index_crawl.embed_tick()
    assert sorted(requested) == ["Engineer 1\nBuild data pipelines.", "Engineer 2\nBuild data pipelines."]
    assert openings()["Engineer 3"] == "closed"

    now += timedelta(days=1)
    boards.rows[BOARD].append(listing(3))
    crawl(48)
    index_crawl.embed_tick()
    assert requested[-1] == "Engineer 3\nBuild data pipelines."
    assert openings()["Engineer 3"] == "open"
    assert index_rows("""SELECT DISTINCT pg_typeof(embedding)::text AS type,
                         pg_column_size(embedding) AS bytes FROM rolewatch_index.embeddings""") == [
        {"type": "halfvec", "bytes": 1032},
    ]


def test_ranking_reads_the_hnsw_index_in_the_exact_order(boards, monkeypatch):
    boards.rows[BOARD] = [listing(number) for number in range(1, 121)]
    crawl()
    model = index_match.embedding_model()
    with store.db(control=True) as conn:
        conn.execute("""INSERT INTO rolewatch_index.embeddings (text_digest,model,embedding)
                        SELECT v.embedding_key,%s,ARRAY[cos(o.id),sin(o.id)]::halfvec
                        FROM rolewatch_index.openings o
                        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)""",
                     (model,))
    assert sorted(ensure_search_indexes(dimensions=2)) == sorted(index_match.search_indexes(2))
    assert ensure_search_indexes(dimensions=2) == []
    vectors = [[1, 0], [0, 1]]
    with store.db(control=True) as conn:
        exact = [(row["id"], row["score"]) for row in conn.execute("""
            SELECT o.id,1-least(e.embedding <=> '[1,0]',e.embedding <=> '[0,1]') AS score
            FROM rolewatch_index.openings o
            JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
            JOIN rolewatch_index.embeddings e ON e.text_digest=v.embedding_key ORDER BY score DESC,o.id""")]
        # A first pass settles the cut; reading the whole pool takes deeper passes and keeps the same order.
        assert index_match.rank(conn, {}, vectors, Settings(), limit=10) == exact[:10]
        assert index_match.rank(conn, {}, vectors, Settings(), limit=1) == exact[:1]
        conn.execute("SET LOCAL enable_seqscan = off")
        plan = conn.execute(sql.SQL("EXPLAIN {}").format(sql.SQL(index_match.NEAREST).format(
            dims=sql.Literal(2), model=sql.Literal(model), eligible=index_match.ELIGIBLE, exact=sql.SQL(""))),
            index_match._pool_params(conn, Settings()) | {"vector": "[1,0]", "depth": 5}).fetchall()
        assert index_match.ann_index_name(model) in str(plan)
    with store.db(control=True) as conn:
        assert index_match.rank(conn, {}, vectors, Settings()) == exact
    # A graph scan that pgvector's memory budget ends early returns short; ranking still reads the whole pool.
    scan = index_match.nearest
    monkeypatch.setattr(index_match, "nearest", lambda conn, vector, params, depth, exact=False: (
        scan(conn, vector, params, depth, exact=exact) if exact else scan(conn, vector, params, depth)[:3]))
    with store.db(control=True) as conn:
        assert index_match.rank(conn, {}, vectors, Settings()) == exact
    monkeypatch.setattr(index_match, "nearest", scan)
    with store.db(control=True) as conn:
        # Openings whose facts confirm the search rank as if CONFIRMED_BOOST closer, merged into the same order.
        confirmed = {opening for opening, _ in exact[::3]}
        conn.execute("""INSERT INTO rolewatch_index.location_keys
                            (opening_id,version,revision,read_digests,reads_saved,keys,confirmed)
                        SELECT o.id,o.current_version,%s,'{}','{}',NULL,%s
                        FROM rolewatch_index.openings o
                        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
                        WHERE o.id=ANY(%s)""",
                     (index_match.location_keys_revision(), search_keys(Settings()), list(confirmed)))
        boosted = sorted(((opening, score + index_match.CONFIRMED_BOOST * (opening in confirmed))
                          for opening, score in exact), key=lambda row: (-row[1], row[0]))
        assert index_match.rank(conn, {}, vectors, Settings(), limit=10) == boosted[:10]
        assert index_match.rank(conn, {}, vectors, Settings()) == boosted
    with store.db(control=True) as conn:
        conn.execute("UPDATE pg_index SET indisvalid=false WHERE indexrelid=%s::regclass",
                     (f"rolewatch_index.{index_match.ann_index_name(model)}",))
    assert ensure_search_indexes(dimensions=2) == [index_match.ann_index_name(model)]


def test_filtered_benchmark_ranks_survivors_and_counts_removed_positives(disposable_database, monkeypatch, tmp_path):
    from rolewatch.evals import __main__ as evals, recordings

    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    monkeypatch.setattr(index_match, "embed", lambda texts, **_: ([[1, 0] for _ in texts], 0))
    dataset = tmp_path / "panel.json"
    report = tmp_path / "report.json"
    dataset.write_text(json.dumps({
        "private": True, "version": "matching-test",
        "postings": [{"id": opening, "title": "Engineer", "description": "SQL"} for opening in (1, 2)],
        "cases": [{
            "id": "owner", "group": str(LOCAL_WORKSPACE_ID), "split": "private",
            "brief": {"titles": ["Engineer"], "skills": ["SQL"]},
            "positives": [1, 2], "negatives": [], "applied": [1, 2],
            "board_eligibility": {"opening_ids": [2], "excluded_by_rule": {"residence": 1},
                                  "excluded_positives": {"1": "residence"}},
        }],
    }))
    args = ["index_match", "--dataset", str(dataset), "--max-usd", "0"]
    original = dataset.read_bytes()
    with pytest.raises(SystemExit, match="2"):
        evals.main([*args, "--out", str(dataset)])
    assert dataset.read_bytes() == original

    assert evals.main([*args, "--out", str(report)]) == 0
    result = json.loads(report.read_text())
    item, = result["items"]
    assert item["after_check"] == {"pool_size": 1, "positives": 1, "excluded_by_rule": {"residence": 1},
                                   "excluded_positives": {"1": "residence"}}
    for engine in index_match.ENGINES:
        assert item["engines"][engine]["positive_ranks"] == {"1": None, "2": 1}
        assert item["engines"][engine]["depths"]["1000"]["recall"] == .5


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
    # A held source waits for review, however long ago it paused.
    age_source(index_store.PAUSED_RETRY + timedelta(days=1))
    crawl(36)
    assert boards.reads.count(BOARD) == 2


def test_five_failed_reads_pause_a_source(boards):
    boards.rows[BOARD] = OSError("Board unavailable")
    for crawl_number in range(index_store.SOURCE_FAILURE_LIMIT):
        crawl(12 * crawl_number)
    source, = index_rows("SELECT consecutive_failures,state FROM rolewatch_index.sources WHERE url=%s", BOARD)
    assert source == {"consecutive_failures": index_store.SOURCE_FAILURE_LIMIT, "state": "paused"}
    reads = boards.reads.count(BOARD)
    crawl(60)
    assert boards.reads.count(BOARD) == reads
    # A week after its last failure it is read again, and a complete read resumes it.
    boards.rows[BOARD] = [listing(1)]
    age_source(index_store.PAUSED_RETRY + timedelta(hours=1))
    crawl(72)
    source, = index_rows("SELECT consecutive_failures,state FROM rolewatch_index.sources WHERE url=%s", BOARD)
    assert source == {"consecutive_failures": 0, "state": "active"} and openings() == {"Engineer 1": "open"}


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
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.crawl_runs SET lease_expires_at=clock_timestamp()")
    boards.reads.clear()
    crawl()
    assert boards.reads == [url for url in (BOARD, OTHER_BOARD) if url != finished["url"]]
    run, = index_rows("SELECT state FROM rolewatch_index.crawl_runs")
    assert run["state"] == "complete"
    assert len(index_rows("SELECT * FROM rolewatch_index.crawl_steps")) == 2


ICIMS_BOARD = "https://americas-cookmedical.icims.com/jobs"


def test_a_draining_worker_saves_its_reads_in_flight_and_the_next_worker_rereads_them(boards, monkeypatch):
    boards.rows[OTHER_BOARD] = [listing(2, absolute_url="https://job-boards.greenhouse.io/globex/jobs/2")]
    boards.rows[BOARD] = [listing(1)]
    fetched = collect({"kind": "greenhouse", "url": BOARD, "name": "Acme"})
    monkeypatch.setattr(store, "_worker_draining", Event())
    read_source = index_crawl.read_source

    def drain_during_read(source, **options):
        if source["url"] != BOARD:
            return read_source(source, **options)
        options["outcomes"].setdefault("started", datetime.now(UTC))
        store.drain_worker()  # A deploy stops the worker while it reads Acme, which keeps what it fetched.
        raise PartialBoardRead(fetched, source_http.ReadStopped(BOARD))

    monkeypatch.setattr(index_crawl, "read_source", drain_during_read)
    crawl()
    run, = index_rows("SELECT state FROM rolewatch_index.crawl_runs")
    assert run["state"] == "running" and openings() == {"Engineer 1": "open", "Engineer 2": "open"}
    assert [step["url"] for step in index_rows("""SELECT s.url FROM rolewatch_index.crawl_steps c
                                                 JOIN rolewatch_index.sources s ON s.id=c.source_id""")] == [OTHER_BOARD]
    # The next worker takes the run over and reads Acme again, then ends the run.
    store._worker_draining.clear()
    monkeypatch.setattr(index_crawl, "read_source", read_source)
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.crawl_runs SET lease_expires_at=clock_timestamp()")
    boards.reads.clear()
    crawl()
    assert boards.reads == [BOARD]
    run, = index_rows("SELECT state FROM rolewatch_index.crawl_runs")
    assert run["state"] == "complete"


def test_workday_and_slow_sites_read_in_rolling_runs_of_their_own_that_hand_over_at_the_next_slot(boards, monkeypatch):
    sites = [f"https://t{number}.wd1.myworkdayjobs.com/wday/cxs/t{number}/Careers/jobs" for number in range(4)]
    with store.db(control=True) as conn:
        for number, url in enumerate(sites):
            index_store.register_source(conn, "workday", url, f"T{number}", "harvest")
        index_store.register_source(conn, "icims", ICIMS_BOARD, "Cook Medical", "harvest")
        # Site 1 was never read in full, site 2 was read before site 0.
        conn.execute("""UPDATE rolewatch_index.sources SET last_complete_read=CASE url WHEN %s THEN now()-interval '1 hour'
                            WHEN %s THEN now()-interval '2 hours' END WHERE kind='workday'""", (sites[0], sites[2]))
        # The daily dataset, which is on, read site 3, so the Workday runs leave it out.
        conn.execute("UPDATE rolewatch_index.sources SET feed_read_at=now() WHERE url=%s", (sites[3],))
    ids = {row["url"]: row["id"] for row in index_rows("SELECT id,url FROM rolewatch_index.sources")}
    due, reads, hand_over_after = [SLOT], [], [1]
    boards.rows[BOARD] = [listing(1)]
    fetched = collect({"kind": "greenhouse", "url": BOARD, "name": "Acme"})

    def read(source, *, outcomes):
        outcomes.setdefault("started", datetime.now(UTC))
        reads.append(source["url"])
        if sum(url in sites for url in reads) == hand_over_after[0]:
            due[0] += timedelta(hours=12)  # The next slot comes during this read, which keeps what it fetched.
            raise PartialBoardRead(fetched, source_http.ReadStopped(source["url"]))
        return []

    monkeypatch.setattr(index_store, "due_slot", lambda now: due[0])
    monkeypatch.setattr(index_crawl, "read_source", read)
    monkeypatch.setattr(source_http, "PROXY_OPENERS", ())  # One lane, so the reads go in queue order.
    monkeypatch.setenv("ROLEWATCH_WORKDAY_FEED", "on")

    index_crawl.crawl_tick(uuid4(), "workday")
    assert reads == [sites[1]]
    run, = index_rows("SELECT * FROM rolewatch_index.crawl_runs WHERE scope='workday'")
    assert run["state"] == "complete" and (run["summary"]["left_unread"], run["summary"]["failed_sources"]) == (2, 0)
    # The cut-short read saved what it fetched, and records no step, so it counts as no read of its site.
    assert index_rows("SELECT * FROM rolewatch_index.crawl_steps") == []
    assert openings() == {"Engineer 1": "open"}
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
    monkeypatch.setattr(index_store, "PLATFORM_HOST_SOURCES", 2)  # Acme and Globex share Greenhouse's host.
    run, totals = index_crawl.crawl_subset(source_ids=[acme["id"]])
    assert boards.reads == [BOARD] and totals["new_openings"] == 1
    report, = index_rows("SELECT state,write_ms FROM rolewatch_index.crawl_steps WHERE run_id=%s", run["id"])
    assert report["state"] == "complete" and report["write_ms"] is not None
    with store.db(control=True) as conn:
        assert index_store.index_summary(conn)["new_on_last_crawl"] == 0
        # A subset of one paces its reads as the full crawl does.
        run = {"id": 0, "source_ids": None, "scope": "boards"}
        assert [source["platform"] for source in index_store.crawl_sources(conn, run)] == [True, True]
    boards.reads.clear()
    crawl()
    assert sorted(boards.reads) == sorted([BOARD, OTHER_BOARD])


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
            conn.execute("""INSERT INTO rolewatch_index.openings (identity_keys,title,current_version)
                            VALUES ('{}','Engineer','v1')""")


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


def test_dedup_migration_records_each_source_posting_with_its_current_version(unmigrated_database, monkeypatch):
    with monkeypatch.context() as before:
        before.setattr(store, "MIGRATIONS", [step for step in store.MIGRATIONS if step[0] < 21])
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
    with monkeypatch.context() as dedup:
        dedup.setattr(store, "MIGRATIONS", [step for step in store.MIGRATIONS if step[0] <= 21])
        store.migrate()
    assert index_rows("""SELECT source_id,posting_key,opening_id,version,present FROM rolewatch_index.posting_presence
                         ORDER BY posting_key""") == [
        {"source_id": source_ids[BOARD], "posting_key": "board:1", "opening_id": opening,
         "version": "current", "present": True},
        {"source_id": source_ids[OTHER_BOARD], "posting_key": "other:1", "opening_id": opening,
         "version": "other", "present": False},
    ]


def test_case_twin_migration_keeps_one_source_per_board_and_its_sightings(unmigrated_database, monkeypatch):
    with monkeypatch.context() as before:
        before.setattr(store, "MIGRATIONS", [step for step in store.MIGRATIONS if step[0] < 52])
        store.migrate()
    twins = ["https://api.smartrecruiters.com/v1/companies/SIXT/postings",
             "https://api.smartrecruiters.com/v1/companies/sixt/postings"]
    levers = ["https://api.lever.co/v0/postings/Acme", "https://api.lever.co/v0/postings/acme"]
    key = "smartrecruiters:api.smartrecruiters.com:sixt:{}".format
    with store.db(control=True) as conn:
        for kind, url in [("smartrecruiters", url) for url in twins] + [("lever", url) for url in levers]:
            index_store.register_source(conn, kind, url, "Sixt", "harvest")
        ids = {row["url"]: row["id"] for row in conn.execute("SELECT id,url FROM rolewatch_index.sources")}
        conn.execute("UPDATE rolewatch_index.sources SET last_complete_read=now() WHERE id=%s", (ids[twins[1]],))
        opening, split = [conn.execute("""INSERT INTO rolewatch_index.openings (identity_keys,title,employer,current_version)
                                          VALUES ('{}','Engineer','Sixt','v') RETURNING id""").fetchone()["id"]
                          for _ in range(2)]
        conn.execute("""INSERT INTO rolewatch_index.posting_versions (opening_id,version,posting,source_id,embedding_key,read_digest)
                        VALUES (%s,'v',%s,%s,'v','v'),(%s,'v2',%s,%s,'v2','v2'),(%s,'v',%s,%s,'v','v')""",
                     (opening, Jsonb({"key": key(1)}), ids[twins[0]], opening, Jsonb({"key": key(2)}), ids[twins[0]],
                      split, Jsonb({"key": key(3)}), ids[twins[0]]))
        # Both read requisitions 1 and 3; only the older spelling still has requisition 2. An unmerge left the older
        # spelling's requisition 3 on an opening of its own.
        conn.cursor().executemany("""INSERT INTO rolewatch_index.posting_presence (source_id,posting_key,opening_id,version)
                                     VALUES (%s,%s,%s,%s)""",
                                  [(ids[twins[0]], key(1), opening, "v"), (ids[twins[1]], key(1), opening, "v"),
                                   (ids[twins[0]], key(2), opening, "v2"), (ids[twins[0]], key(3), split, "v"),
                                   (ids[twins[1]], key(3), opening, "v")])
    store.migrate()
    assert index_rows("SELECT state FROM rolewatch_index.openings WHERE id=%s", split) == [{"state": "closed"}]
    assert index_rows("SELECT url,state FROM rolewatch_index.sources ORDER BY id") == [
        {"url": twins[0], "state": "retired"}, {"url": twins[1], "state": "active"},
        {"url": levers[0], "state": "active"}, {"url": levers[1], "state": "active"}]
    assert index_rows("SELECT source_id,posting_key FROM rolewatch_index.posting_presence ORDER BY 2") == [
        {"source_id": ids[twins[1]], "posting_key": key(n)} for n in (1, 2, 3)]
    # The moved sighting's version moves with it, and so does the one the keeper shows; the twin keeps the rest.
    assert index_rows("""SELECT opening_id=%s AS split,version,source_id FROM rolewatch_index.posting_versions
                         ORDER BY 1,2""", split) == [
        {"split": False, "version": "v", "source_id": ids[twins[1]]},
        {"split": False, "version": "v2", "source_id": ids[twins[1]]},
        {"split": True, "version": "v", "source_id": ids[twins[0]]}]
    with store.db(control=True) as conn:
        assert not index_store.register_source(
            conn, "smartrecruiters", "https://api.smartrecruiters.com/v1/companies/SiXt/postings", "Sixt", "workspace")


def test_index_board_migration_rekeys_history_and_reads_unfilled_board_facts(unmigrated_database, monkeypatch):
    with monkeypatch.context() as before:
        before.setattr(store, "MIGRATIONS", [step for step in store.MIGRATIONS if step[0] < 35])
        store.migrate()
    text = "Build data pipelines."
    posting = index_posting(1, raw={"location": {"name": "Pune, India"}}, description=text)
    archived = {**posting, "raw": {}, "description": "Maintain data pipelines."}
    old_display = {**posting, "workplace": "onsite"}
    batch_display = {**posting, "workplace": "hybrid"}
    model, location = index_match.embedding_model(), index_match.fact_steps()[0]
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", BOARD, "Acme", "workspace")
        source = conn.execute("SELECT id,kind FROM rolewatch_index.sources WHERE url=%s", (BOARD,)).fetchone()
        opening = conn.execute("""INSERT INTO rolewatch_index.openings (identity_keys,title,employer,current_version)
                                  VALUES (%s,%s,'Acme','current') RETURNING id""",
                               (list(index_store._posting_keys(posting)), posting["title"])).fetchone()["id"]
        with conn.cursor() as rows:
            rows.executemany("""INSERT INTO rolewatch_index.posting_versions (opening_id,version,posting,source_id)
                                VALUES (%s,%s,%s,%s)""",
                             [(opening, "current", Jsonb(posting), source["id"]),
                              (opening, "old-display", Jsonb(old_display), source["id"]),
                              (opening, "batch-display", Jsonb(batch_display), source["id"]),
                              (opening, "archived", Jsonb(archived), source["id"])])
        conn.execute("""INSERT INTO rolewatch_index.posting_presence (source_id,posting_key,opening_id,version)
                        VALUES (%s,%s,%s,'current')""", (source["id"], posting["key"], opening))
        conn.execute("INSERT INTO rolewatch_index.embeddings VALUES ('old-display',%s,'[1,0]'::halfvec)", (model,))
        conn.execute("""INSERT INTO rolewatch_index.description_batches
                        (input_file_id,hold_day,hold_dollars,step_digest,items)
                        VALUES ('file',current_date,1,%s,%s)""",
                     (location, Jsonb({"input": [opening, "archived", "1"], "duplicate": [opening, "batch-display", "1"]})))
        conn.execute("INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts) VALUES (%s,%s,%s)",
                     (location, description_facts.read_key(posting), Jsonb(PostingFacts().model_dump(mode="json"))))

    assert store.migrate() == sum(number > 34 for number, _ in store.MIGRATIONS)
    assert all(row["read_digest"] == description_facts.read_key(row["posting"])
               for row in index_rows("SELECT posting,read_digest FROM rolewatch_index.posting_versions"))
    # The Workday file migration leaves the postings saved before it to our reads.
    assert index_rows("SELECT feed_owned FROM rolewatch_index.posting_presence") == [{"feed_owned": False}]
    index_store.activate_board_facts_reader()
    assert index_store.refresh_board_facts() == 0
    assert index_rows("SELECT posting FROM rolewatch_index.posting_versions WHERE version='old-display'") == []

    def read(hours, postings, *, complete=True, fetched=None):
        run = claim(SLOT + timedelta(hours=hours))
        index_store.record_source_read(run, source, postings, complete=complete, fetched=fetched)
        with store.db(control=True) as conn:
            index_store.finish_crawl(conn, run, "complete")

    read(0, [], complete=False)
    read(12, [posting], fetched=set())
    with store.db(control=True) as conn:
        row, board, saved = next(index_store.match_facts(conn, [opening], [location]))
        version = row["version"]
        assert version != "current" and location in saved
        # A version saved before board facts existed is read from its payload until the fill saves its facts.
        assert board.work_options.state == "stated"
        assert check(board, Settings(residence="BR", work_arrangements=["remote"])).outcome == "excluded"
        assert index_match.rank(conn, {}, [[1, 0]], Settings()) == [(opening, 1.0)]
        assert index_store.match_postings(conn, [(opening, version)])[0]["posting"]["raw"] == posting["raw"]
        items = conn.execute("SELECT items FROM rolewatch_index.description_batches").fetchone()["items"]
        archive_ref, duplicate_ref = tuple(items["input"][:2]), tuple(items["duplicate"][:2])
        assert duplicate_ref == (opening, "batch-display")
        assert index_store.postings_for_facts(conn, [archive_ref, duplicate_ref]) == {
            archive_ref: archived, duplicate_ref: batch_display,
        }

    # The one-off fill parses the saved posting at once; the next fetched read keeps the same version and facts.
    pilot.fill_board_facts(apply=False)
    assert index_rows("SELECT 1 FROM rolewatch_index.posting_versions WHERE board_facts_revision IS NOT NULL") == []
    pilot.fill_board_facts(apply=True)
    with store.db(control=True) as conn:
        assert next(index_store.match_facts(conn, [opening], [location]))[1].work_options.state == "stated"
    read(24, [posting], fetched={posting["key"]})
    with store.db(control=True) as conn:
        row, board, _ = next(index_store.match_facts(conn, [opening], [location]))
        assert row["version"] == version and board.work_options.state == "stated"
        assert conn.execute("SELECT count(*) AS count FROM rolewatch_index.posting_versions").fetchone()["count"] == 3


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
        index_store.register_source(conn, "oracle", ORACLE_BOARD, "Acme", "workspace")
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


def test_harvest_registers_valid_boards_and_skips_rejected_ones_for_the_same_crawl(boards, monkeypatch):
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
    # It is read once more at the end of the harvest.
    assert boards.reads == [board("flaky")] * 2
    # A later crawl reads a rejected board again only once its rejection is older than the backoff.
    boards.reads.clear()
    index_harvest.harvest("CC-MAIN-2027-03")
    assert boards.reads == [board("flaky")] * 2
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.harvest_rejections SET rejected_at=now()-%s",
                     (index_store.BOARD_REJECTION_DAYS,))
    boards.reads.clear()
    index_harvest.harvest("CC-MAIN-2027-04")
    assert sorted(boards.reads) == [board("broken"), board("flaky"), board("flaky"), board("gone")]


def test_harvest_registers_the_career_sites_a_workday_tenant_lists_without_reading_them(boards, monkeypatch):
    from rolewatch import index_harvest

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
def exa_search(boards, monkeypatch):
    """Answer each Exa search from a queue of result URLs, billed at its worst case, and plan the given queries."""
    from rolewatch import exa_client, source_discovery

    state = SimpleNamespace(results=[], queries=[], plans=[])

    def answer(request, endpoint, error_type, *, step):
        payload = json.loads(request.data)
        state.queries.append(payload["query"])
        urls = state.results.pop(0) if state.results else []
        if isinstance(urls, Exception):
            raise urls
        return json.dumps({"results": [{"url": url} for url in urls],
                           "costDollars": {"total": 0.007 + 0.001 * (payload["numResults"] - 10)}}).encode()

    monkeypatch.setenv("EXA_API_KEY", "test")
    monkeypatch.setattr(exa_client, "_read_body", answer)
    monkeypatch.setattr(source_discovery, "plan_queries", lambda: state.plans.pop(0) if state.plans else [])
    return state


def test_discovery_registers_a_searched_board_only_after_a_read_and_records_what_each_search_added(boards, exa_search):
    from rolewatch import source_discovery

    board = "https://boards-api.greenhouse.io/v1/boards/{}/jobs".format
    boards.rows |= {board("newco"): [listing(1)], board("gone"): HTTPError(board("gone"), 404, "Not Found", {}, None)}
    exa_search.plans = [[{"query": "Pflegefachkraft Stellenangebot", "scope": "ats"},
                         {"query": "vaga analista financeiro", "scope": "ats"}]]
    exa_search.results = [[f"{ACME_JOB}1", "https://job-boards.greenhouse.io/newco/jobs/1"],
                          ["https://job-boards.greenhouse.io/gone/jobs/2", "https://job-boards.greenhouse.io/newco/jobs/4"]]
    report = source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    assert report["greenhouse"] == {"candidates": 3, "known": 1, "validated": 1, "new": 1, "not_found": 1}
    assert index_rows("SELECT url FROM rolewatch_index.sources WHERE origin='discovery'") == [{"url": board("newco")}]
    assert index_rows("SELECT query,candidates,new_sources FROM rolewatch_index.discovery_searches ORDER BY id") == [
        {"query": "Pflegefachkraft Stellenangebot", "candidates": 2, "new_sources": 1},
        # A source two searches name is credited only to the first.
        {"query": "vaga analista financeiro", "candidates": 2, "new_sources": 0}]
    # A finished day does not run again.
    assert source_discovery.run_day("discovery-2026-12-08", Decimal("5")) is None


def test_a_rate_limited_day_fails_and_the_next_check_resumes_it(boards, exa_search):
    from rolewatch import exa_client, source_discovery

    exa_search.plans = [[{"query": "first", "scope": "ats"}, {"query": "second", "scope": "ats"}],
                        [{"query": "second", "scope": "ats"}]]
    exa_search.results = [[], exa_client.ExaError("Exa returned HTTP 429.", stop=True)]
    with pytest.raises(exa_client.ExaError):
        source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    assert index_rows("SELECT state FROM rolewatch_index.harvests") == [{"state": "failed"}]
    source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    assert exa_search.queries == ["first", "second", "second"]
    assert index_rows("SELECT state FROM rolewatch_index.harvests") == [{"state": "complete"}]


def test_discovery_stops_when_the_next_search_would_exceed_the_daily_budget(boards, exa_search):
    from rolewatch import source_discovery

    exa_search.plans = [[{"query": f"query {number}", "scope": "ats"} for number in range(5)]] * 3
    # Each search reserves $0.097. Two fit in $0.25. Spend settles at the billed cost, so the third does not fit.
    source_discovery.run_day("discovery-2026-12-08", Decimal("0.25"))
    assert exa_search.queries == ["query 0", "query 1"]
    assert index_rows("SELECT reserved_dollars,spent_dollars FROM rolewatch_control.daily_budgets") == [
        {"reserved_dollars": 0, "spent_dollars": Decimal("0.194")}]
    # A day that resumes with the same budget searches no more.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.harvests SET state='failed'")
    source_discovery.run_day("discovery-2026-12-08", Decimal("0.25"))
    assert exa_search.queries == ["query 0", "query 1"]


def test_discovery_looks_up_preferred_employers_no_source_names_first(boards, exa_search):
    from rolewatch import source_discovery

    store.migrate(provision_local=True)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("""UPDATE profile SET data=jsonb_set(data,'{criteria}',%s)""",
                     (Jsonb({"preferred_employers": ["Initech", "ACME", "Newco"]}),))
    with store.db(control=True) as conn:
        index_store.save_coverage_scorecard(conn, "audit", {"misses": [
            {"employer": "Newco", "url": "https://job-boards.greenhouse.io/newco/jobs/3"}]})
    initech, newco = (f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs" for slug in ("initech", "newco"))
    boards.rows[initech] = [listing(7)]
    boards.rows[newco] = [listing(3)]
    exa_search.results = [["https://job-boards.greenhouse.io/initech/jobs/7"]]
    source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    # The index already reads Acme's board, and a miss names Newco's, so only Initech costs a search.
    assert exa_search.queries == ["Initech careers"]
    assert index_rows("SELECT url FROM rolewatch_index.sources WHERE origin='discovery' ORDER BY url") == [
        {"url": initech}, {"url": newco}]
    # A paused board is no longer read, so Acme needs a lookup to find its replacement.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.sources SET state='paused' WHERE lower(employer)='acme'")
    exa_search.results = [[]]
    source_discovery.run_day("discovery-2026-12-09", Decimal("5"))
    assert exa_search.queries == ["Initech careers", "ACME careers"]


def test_discovery_looks_up_a_missed_employer_again_only_after_its_backoff(boards, exa_search, jsonld_site):
    from rolewatch import source_discovery

    jsonld_site.pages["https://initech.example/robots.txt"] = 404
    with store.db(control=True) as conn:
        index_store.save_coverage_scorecard(conn, "audit", {"misses": [
            # Initech's own site publishes no job sitemap, so only a search can find its careers page.
            {"employer": "Initech", "url": "https://initech.example/jobs/1"},
            # An ad on an aggregator's site names the aggregator, whose job sitemap holds only leads, so it still costs
            # a search.
            {"employer": "Elzinga Irnsum", "url": f"{AGGREGATOR}/vacature/hovenier/"},
            # Van der Zee's own site does, so reading it finds the source without a search.
            {"employer": "Van der Zee Logistiek", "url": f"{CAREERS}/vacatures/planner/"},
            # The index reads Acme's board, so its miss is a crawl failure and costs no search.
            {"employer": "Acme", "url": f"{ACME_JOB}9"},
            # A miss on a board the index lacks names that board, so it costs no search either.
            {"employer": "Newco", "url": "https://job-boards.greenhouse.io/newco/jobs/3"}]})
    boards.rows["https://boards-api.greenhouse.io/v1/boards/newco/jobs"] = [listing(3)]
    source_discovery.run_day("discovery-2026-12-08", Decimal("5"))
    source_discovery.run_day("discovery-2026-12-09", Decimal("5"))
    searched = ["Initech careers", "Elzinga Irnsum careers"]
    assert exa_search.queries == searched
    assert index_rows("SELECT url FROM rolewatch_index.sources WHERE origin='discovery' ORDER BY url") == [
        {"url": "https://boards-api.greenhouse.io/v1/boards/newco/jobs"},
        {"url": f"{AGGREGATOR}/job_listing-sitemap.xml"}, {"url": f"{CAREERS}/vacature-sitemap.xml"}]
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.discovery_employers SET retry_at=now()")
    source_discovery.run_day("discovery-2026-12-10", Decimal("5"))
    assert exa_search.queries == searched * 2
    assert index_rows("""SELECT attempts, retry_at > now() + interval '3 days' AS doubled
                         FROM rolewatch_index.discovery_employers WHERE employer='Initech'""") == [
        {"attempts": 2, "doubled": True}]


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
    monkeypatch.setattr(index_crawl, "model_configured", lambda: False)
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

    assert index_rows("""SELECT v.posting->>'url' AS url, EXISTS (
                             SELECT FROM rolewatch_index.posting_presence p
                             JOIN rolewatch_index.sources s ON s.id=p.source_id
                             WHERE p.opening_id=o.id AND p.present AND s.kind='jobtech'
                         ) AS has_feed_copy FROM rolewatch_index.openings o
                         JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
                         WHERE o.title=%s AND o.state='open'""", title) == [{"url": url, "has_feed_copy": True}]
    # A feed ad already indexed on its own joins the employer's opening by a merge, which can be reversed.
    merges = index_rows("SELECT opening_id FROM rolewatch_index.opening_merges WHERE method='identity_key'")
    assert len(merges) == (late == "feed")
    if merges:
        with store.db(control=True) as conn:
            assert index_store.unmerge_opening(conn, merges[0]["opening_id"])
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
                     (index_store.SOURCE_FAILURE_LIMIT,))
    for hour, state in ((12, "paused"), (24, "active")):
        before = feed_source()["last_complete_read"]
        age_source(index_store.PAUSED_RETRY + timedelta(hours=1), jobtech.FEED)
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
    boards.rows[BOARD] = [listing(1), listing(2), listing(4, **repost)]
    crawl(12)
    index_dedup.dedup_tick()
    rows = {row["key"]: row for row in index_rows("""
        SELECT o.id,o.state,o.merged_into,v.posting->>'key' AS key FROM rolewatch_index.posting_versions v
        JOIN rolewatch_index.openings o ON o.id=v.opening_id""")}
    original, reposted = (next(row for key, row in rows.items() if key.endswith(f":{number}")) for number in (3, 4))
    assert original["state"] == "open" and reposted["id"] == original["id"]
    merged, = index_rows("SELECT id,state,merged_into FROM rolewatch_index.openings WHERE state='merged'")
    assert merged["merged_into"] == original["id"]

    with store.db(control=True) as conn:
        assert index_store.unmerge_opening(conn, merged["id"])
        assert not index_store.unmerge_opening(conn, merged["id"])
    states = {row["id"]: row["state"] for row in index_rows("SELECT id,state FROM rolewatch_index.openings")}
    assert (states[original["id"]], states[merged["id"]]) == ("closed", "open")
    crawl(24)
    index_dedup.dedup_tick()
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.openings WHERE state='merged'")[0]["n"] == 0


def test_a_failed_comparison_leaves_its_opening_for_the_next_pass_and_compares_the_rest(boards, monkeypatch):
    second_board = "https://boards-api.greenhouse.io/v1/boards/acmejobs/jobs"
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", second_board, "Acme", "workspace")
    roles = {1: {"title": "Data Engineer", "content": "Build streaming pipelines in Python for clinics."},
             2: {"title": "Product Manager", "content": "Own the scheduling roadmap with clinicians."}}
    boards.rows[BOARD] = [listing(number, **role) for number, role in roles.items()]
    boards.rows[second_board] = []
    crawl()
    boards.rows[second_board] = [
        listing(number + 6, absolute_url=f"https://job-boards.greenhouse.io/acmejobs/jobs/{number + 6}", **role)
        for number, role in roles.items()]
    compare = index_dedup._decide_new

    def fail_data_engineer(new, olders, postings, totals):
        if postings[new]["title"] == "Data Engineer":
            raise ValueError("invalid reply")
        return compare(new, olders, postings, totals)

    monkeypatch.setattr(index_dedup, "_decide_new", fail_data_engineer)
    crawl(12)
    index_dedup.dedup_tick()
    rows = index_rows("""SELECT title,state,dedup_checked_at IS NOT NULL AS checked FROM rolewatch_index.openings
                         WHERE id>2 ORDER BY id""")
    assert rows == [{"title": "Data Engineer", "state": "open", "checked": False},
                    {"title": "Product Manager", "state": "merged", "checked": True}]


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
    # A version saved before the board stated work options is placed by the board reader from its payload.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.posting_versions SET board_facts=NULL")
        conn.execute("UPDATE rolewatch_index.openings SET signed_version=NULL,city_keys='{}',country_keys='{}'")
    index_dedup.sign_openings(lambda: None, Counter())
    assert index_rows("SELECT city_keys,country_keys FROM rolewatch_index.openings ORDER BY id")[0] == {
        "city_keys": ["berlin", "berlin/de"], "country_keys": ["DE"]}
    assert index_rows("SELECT key,name,quality FROM rolewatch_index.employers") == [
        {"key": "acmehealth", "name": "ACME Health", "quality": employers.SPELLED}]
    with store.db(control=True) as conn:
        posting, = index_store.match_postings(conn, [(row["id"], row["current_version"]) for row in conn.execute(
            "SELECT id,current_version FROM rolewatch_index.openings WHERE role_key='nurse'")])
    assert (posting["posting"]["company"], posting["posting"]["employer_key"]) == ("ACME Health", "acmehealth")
    # A version dedup has not signed yet keeps its own company, not the identity signed for an earlier version.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.openings SET signed_version=NULL")
        posting, = index_store.match_postings(conn, [(row["id"], row["current_version"]) for row in conn.execute(
            "SELECT id,current_version FROM rolewatch_index.openings WHERE role_key='nurse'")])
    assert (posting["posting"]["company"], posting["posting"]["employer_key"]) == ("acmehealth", None)


def test_recheck_reverses_past_merges_todays_rules_would_not_make(boards, capsys):
    boards.rows[BOARD] = [listing(1, title="Data Engineer"), listing(2, title="Product Manager"),
                          listing(3, title="Nurse"), listing(4, title="Nurse"),
                          listing(5, title="Analyst", location={"name": "Berlin, Germany"}),
                          listing(6, title="Analyst", location={"name": "Munich, Germany"})]
    crawl()
    ids = {row["title"]: row["id"] for row in index_rows("SELECT id,title FROM rolewatch_index.openings")}
    nurses, analysts = (sorted(row["id"] for row in index_rows(
        "SELECT id FROM rolewatch_index.openings WHERE title=%s", title)) for title in ("Nurse", "Analyst"))
    with store.db(control=True) as conn:
        assert index_store.merge_openings(conn, ids["Product Manager"], ids["Data Engineer"], "model", {})
        assert index_store.merge_openings(conn, nurses[1], nurses[0], "model", {})
        assert index_store.merge_openings(conn, analysts[1], analysts[0], "similarity", {})
        # Versions saved before board facts existed are placed by the board reader from their payload.
        conn.execute("UPDATE rolewatch_index.posting_versions SET board_facts=NULL")
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'rolewatch:local')",
                     (LOCAL_WORKSPACE_ID,))
        store._initialize_workspace(conn, LOCAL_WORKSPACE_ID)
        munich_key, = (row["posting_key"] for row in conn.execute(
            "SELECT posting_key FROM rolewatch_index.posting_presence WHERE opening_id=%s AND posting_key LIKE '%%:6'",
            (analysts[0],)))
    # A job found from the Munich posting while it sat in the Berlin opening is linked to that opening.
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                        VALUES ('munich','Analyst','Acme','https://example.test/job','v1',%s)""",
                     (Jsonb({"key": munich_key, "raw": {}}),))
        conn.execute("INSERT INTO index_job_openings(job_id,opening_id) VALUES ('munich',%s)", (analysts[0],))
    pilot.recheck_merges(apply=False)
    assert "{'kept': 1, 'reversed': 2}" in capsys.readouterr().out
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.openings WHERE state='merged'") == [{"n": 3}]
    pilot.recheck_merges(apply=True)
    assert index_rows("SELECT id,merged_into FROM rolewatch_index.openings WHERE state='merged'") == [
        {"id": nurses[1], "merged_into": nurses[0]}]
    assert index_rows("""SELECT opening_id,other_id,verdict,method FROM rolewatch_index.dedup_decisions
                         ORDER BY opening_id""") == [
        {"opening_id": ids["Product Manager"], "other_id": ids["Data Engineer"], "verdict": "different",
         "method": "recheck_candidate"},
        {"opening_id": analysts[1], "other_id": analysts[0], "verdict": "different", "method": "recheck_candidate"}]
    assert index_rows("SELECT opening_id FROM index_job_openings WHERE job_id='munich'") == [{"opening_id": analysts[1]}]


def test_recheck_compares_a_survivor_again_after_a_reversal_takes_a_posting_back(boards, capsys):
    others = [f"https://boards-api.greenhouse.io/v1/boards/acme{name}/jobs" for name in ("de", "jobs")]
    with store.db(control=True) as conn:
        for board in others:
            index_store.register_source(conn, "greenhouse", board, "Acme", "workspace")
    boards.rows[BOARD] = [listing(1, title="Analyst", location={"name": "Berlin, Germany"})]
    boards.rows[others[0]] = [listing(2, title="Analyst", location={"name": "Berlin, Germany"})]
    boards.rows[others[1]] = []
    crawl()
    boards.rows[others[1]] = [listing(3, title="Analyst", location={"name": "Munich, Germany"})]
    crawl(12)
    index_dedup.dedup_tick()
    # Dedup merges the two Berlin copies; a past rule merged Munich into them too.
    (berlin, survivor), = ((row["id"], row["merged_into"]) for row in index_rows(
        "SELECT id,merged_into FROM rolewatch_index.openings WHERE state='merged'"))
    munich, = (row["id"] for row in index_rows("SELECT id FROM rolewatch_index.openings WHERE id NOT IN (%s,%s)",
                                                berlin, survivor))
    with store.db(control=True) as conn:
        assert index_store.merge_openings(conn, munich, survivor, "similarity", {})
        # Munich's posting is the survivor's newest, so Berlin's merge first meets it as the survivor's posting.
        conn.execute("""UPDATE rolewatch_index.posting_versions SET seen_at=now() + make_interval(secs => %s)
                        WHERE posting->>'key' LIKE '%%:' || %s""", (3, "3"))
        conn.execute("""UPDATE rolewatch_index.posting_versions SET seen_at=now() + make_interval(secs => %s)
                        WHERE posting->>'key' LIKE '%%:' || %s""", (2, "1"))
    pilot.recheck_merges(apply=True)
    assert "{'kept': 1, 'reversed': 1}" in capsys.readouterr().out
    assert index_rows("SELECT id,merged_into FROM rolewatch_index.openings WHERE state='merged'") == [
        {"id": berlin, "merged_into": survivor}]


def test_dedup_merges_one_copy_per_board_and_keeps_openings_a_board_lists_at_once(boards):
    second_board = "https://boards-api.greenhouse.io/v1/boards/acmejobs/jobs"
    with store.db(control=True) as conn:
        index_store.register_source(conn, "greenhouse", second_board, "Acme", "workspace")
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
    rows = index_rows("""SELECT state,merged_into IS NOT NULL AS merged,dedup_checked_at IS NOT NULL AS checked
                         FROM rolewatch_index.openings ORDER BY id""")
    assert rows == [{"state": "open", "merged": False, "checked": True},
                    {"state": "merged", "merged": True, "checked": True},
                    {"state": "open", "merged": False, "checked": True}]
    # The second board's other copy is no candidate at all, so it takes no place in the comparison budget.
    first, _, second = (row["id"] for row in index_rows("SELECT id FROM rolewatch_index.openings ORDER BY id"))
    with store.db(control=True) as conn:
        assert index_store.dedup_pairs(conn, [second], timedelta(days=30)) == []
        conn.execute("UPDATE rolewatch_index.posting_presence SET present=false WHERE opening_id=%s", (first,))
        assert index_store.dedup_pairs(conn, [second], timedelta(days=30)) == [(second, first)]


def index_posting(number, **changes):
    return {"key": f"custom:{number}", "url": f"https://careers.acme.example/jobs/{number}", "title": "Data Engineer",
            "company": "Acme", "location": "Remote", "description": "Build data pipelines.", "raw": {}, **changes}


@pytest.fixture
def index_conn(conn):
    """Write the index inside the rollback transaction, as the worker's control role does."""
    conn.execute("SET LOCAL ROLE NONE")
    for url in (BOARD, OTHER_BOARD):
        index_store.register_source(conn, "greenhouse", url, "Acme", "workspace")
    return conn


def list_posting(conn, url, posting, seen_at=None):
    source = conn.execute("SELECT id,kind FROM rolewatch_index.sources WHERE url=%s", (url,)).fetchone()
    opening_id, _, _ = index_store.upsert_posting(conn, source["id"], posting,
        version=index_version.posting_version(source["kind"], posting),
        facts=index_version.read_board_facts(source["kind"], posting), seen_at=seen_at)
    index_store._refresh_openings(conn, [opening_id])
    return opening_id


def index_state(conn, opening_id):
    return conn.execute("""
        SELECT o.state,o.merged_into,o.identity_keys,o.published_at,
               ARRAY(SELECT v.posting->>'key' FROM rolewatch_index.posting_versions v
                     WHERE v.opening_id=o.id ORDER BY 1) AS postings,
               ARRAY(SELECT DISTINCT s.url FROM rolewatch_index.posting_presence p
                     JOIN rolewatch_index.sources s ON s.id=p.source_id
                     WHERE p.opening_id=o.id AND p.present ORDER BY 1) AS sources
        FROM rolewatch_index.openings o WHERE o.id=%s""", (opening_id,)).fetchone()


def dated_posting(number, day):
    return index_posting(number, raw={"publishedAt": f"2026-06-{day:02}T00:00:00+00:00"})


def test_a_merge_moves_postings_sources_and_keys_and_reverses_exactly(index_conn):
    older = list_posting(index_conn, BOARD, dated_posting(1, 10))
    newer = list_posting(index_conn, OTHER_BOARD, dated_posting(2, 1))
    # The merged opening's earlier publication date is the survivor's until the merge reverses.
    before = {opening_id: index_state(index_conn, opening_id) for opening_id in (older, newer)}
    # Two openings one board lists at once stay two roles, however alike a pass found them.
    same_board = list_posting(index_conn, BOARD, dated_posting(3, 2))
    assert not index_store.merge_repeat(index_conn, same_board, older, "model", {"method": "model"})

    assert index_store.merge_repeat(index_conn, newer, older, "model", {"method": "model"})
    assert not index_store.merge_openings(index_conn, newer, older, "model", {"method": "model"})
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
    assert index_store.unmerge_opening(index_conn, newer)
    posting, = index_store.dedup_postings(index_conn, [older])
    assert posting["posting"]["description"] == "Build data pipelines."
    assert {opening_id: index_state(index_conn, opening_id) for opening_id in (older, newer)} == before
    assert list_posting(index_conn, OTHER_BOARD, index_posting(2)) == newer
    assert not index_store.unmerge_opening(index_conn, newer)


def test_a_merge_into_an_opening_merged_since_reverses_only_after_that_one(index_conn):
    first, second, third = (list_posting(index_conn, url, index_posting(number))
                            for number, url in ((1, BOARD), (2, OTHER_BOARD), (3, BOARD)))
    assert index_store.merge_openings(index_conn, third, second, "model", {})
    assert index_store.merge_openings(index_conn, second, first, "identity_key", {})
    with pytest.raises(ValueError, match=f"opening {second} first"):
        index_store.unmerge_opening(index_conn, third)
    assert index_store.unmerge_opening(index_conn, second)
    assert index_store.unmerge_opening(index_conn, third)
    assert [index_state(index_conn, opening)["postings"] for opening in (first, second, third)] == [
        ["custom:1"], ["custom:2"], ["custom:3"]]


def test_reversing_one_of_several_merges_restores_what_that_merge_moved(index_conn):
    first, second, third = (list_posting(index_conn, BOARD, dated_posting(number, day))
                            for number, day in ((1, 10), (2, 1), (3, 5)))
    for opening in (second, third):
        assert index_store.merge_openings(index_conn, opening, first, "model", {})
    assert index_store.unmerge_opening(index_conn, second)
    # The survivor dates from its earliest remaining posting, not from before either merge.
    assert index_state(index_conn, first)["published_at"].day == 5
    # A posting whose new link reaches an older opening merges its own opening there, and the reversal returns it.
    bridged = list_posting(index_conn, OTHER_BOARD, index_posting(4))
    assert list_posting(index_conn, OTHER_BOARD, index_posting(4, application_url=index_posting(1)["url"])) == first
    assert index_store.unmerge_opening(index_conn, bridged)
    assert index_state(index_conn, bridged) | {"identity_keys": None, "published_at": None} == {
        "state": "open", "merged_into": None, "identity_keys": None, "published_at": None,
        "postings": ["custom:4", "custom:4"], "sources": [OTHER_BOARD]}


LINKS = """SELECT o.state,ARRAY(SELECT DISTINCT source_id FROM rolewatch_index.posting_presence
                                WHERE opening_id=o.id AND present ORDER BY 1) AS sources
           FROM rolewatch_index.openings o"""


def claim(slot):
    with store.db(control=True) as conn:
        index_store.queue_crawl(conn, slot, "boards")
        return index_store.claim_crawl(conn, uuid4(), "boards")


def test_a_read_that_merges_two_openings_links_only_the_surviving_one(boards):
    sources = {row["url"]: row["id"] for row in index_rows("SELECT id,url FROM rolewatch_index.sources")}
    run = claim(SLOT)
    index_store.record_source_read(run, {"id": sources[BOARD], "kind": "greenhouse"}, [index_posting(1)], complete=True)
    index_store.record_source_read(run, {"id": sources[OTHER_BOARD], "kind": "greenhouse"}, [index_posting(2)], complete=True)
    with store.db(control=True) as conn:
        index_store.finish_crawl(conn, run, "complete")
    # The first posting reaches the second opening, then the next one bridges both openings.
    bridge = index_posting(6, url=index_posting(1)["url"], application_url=index_posting(2)["url"])
    index_store.record_source_read(claim(SLOT + timedelta(hours=12)), {"id": sources[BOARD], "kind": "greenhouse"},
                                   [index_posting(5, url=index_posting(2)["url"]), bridge], complete=True)
    assert index_rows(f"{LINKS} ORDER BY o.id") == [{"state": "open", "sources": sorted(sources.values())}, {"state": "merged", "sources": []}]
    merged, = index_rows("SELECT id FROM rolewatch_index.openings WHERE state='merged'")
    with store.db(control=True) as conn:
        assert index_store.unmerge_opening(conn, merged["id"])
    # Each board's postings return to their own opening.
    assert index_rows(f"{LINKS} ORDER BY o.id") == [{"state": "open", "sources": [sources[BOARD]]},
                                                    {"state": "open", "sources": sorted(sources.values())}]


def test_a_posting_confirmed_gone_closes_even_when_the_read_is_held_or_partial(boards):
    sources = {row["url"]: row["id"] for row in index_rows("SELECT id,url FROM rolewatch_index.sources")}
    board = {"id": sources[BOARD], "kind": "greenhouse"}
    run = claim(SLOT)
    index_store.record_source_read(run, board, [index_posting(n) for n in (1, 2, 3)], complete=True)
    index_store.record_source_read(run, {"id": sources[OTHER_BOARD], "kind": "greenhouse"}, [index_posting(4)], complete=True)
    opening = {row["posting_key"]: row["opening_id"] for row in index_rows(
        "SELECT posting_key,opening_id FROM rolewatch_index.posting_presence")}
    with store.db(control=True) as conn:
        assert index_store.merge_openings(conn, opening["custom:4"], opening["custom:3"], "model", {})
        index_store.finish_crawl(conn, run, "complete")
    # A read listing nothing is held, but the two postings whose pages are gone still close. The merged opening
    # stays open, since the other board still lists it.
    run = claim(SLOT + timedelta(hours=12))
    step = index_store.record_source_read(run, board, [], complete=True, gone=["custom:2", "custom:3"])
    assert (step["held_for_review"], step["closed"]) == (True, 1)
    with store.db(control=True) as conn:
        index_store.finish_crawl(conn, run, "complete")

    def states():
        return [row["state"] for row in index_rows("SELECT state FROM rolewatch_index.openings WHERE id=ANY(%s) ORDER BY id",
                                                   [opening[f"custom:{n}"] for n in (1, 2, 3)])]
    assert states() == ["open", "closed", "open"]
    # A partial read closes a posting confirmed gone too.
    index_store.record_source_read(claim(SLOT + timedelta(hours=24)), board, [], complete=False, gone=["custom:1"])
    assert states() == ["closed", "closed", "open"]


def test_unmerge_uses_latest_requisition_presence_after_a_complete_read(boards):
    sources = {row["url"]: row["id"] for row in index_rows("SELECT id,url FROM rolewatch_index.sources")}
    source = sources[BOARD]
    run = claim(SLOT)
    index_store.record_source_read(run, {"id": source, "kind": "greenhouse"}, [index_posting(1), index_posting(2)], complete=True)
    index_store.record_source_read(run, {"id": sources[OTHER_BOARD], "kind": "greenhouse"}, [index_posting(3)], complete=True)
    with store.db(control=True) as conn:
        ids = [row["id"] for row in conn.execute("SELECT id FROM rolewatch_index.openings ORDER BY id")]
        assert index_store.merge_openings(conn, ids[1], ids[0], "model", {})
        index_store.finish_crawl(conn, run, "complete")
    run = claim(SLOT + timedelta(hours=12))
    index_store.record_source_read(run, {"id": source, "kind": "greenhouse"}, [index_posting(1)], complete=True)
    with store.db(control=True) as conn:
        assert list(index_store.known_postings(conn, {"id": source, "kind": "greenhouse"})) == ["custom:1"]
        assert index_store.unmerge_opening(conn, ids[1])
        assert [index_state(conn, opening)["state"] for opening in ids] == ["open", "closed", "open"]
        assert list(index_store.known_postings(conn, {"id": sources[OTHER_BOARD], "kind": "greenhouse"})) == ["custom:3"]


def test_an_unchanged_copy_seen_again_shows_and_an_older_read_never_overwrites_a_newer_one(boards):
    sources = {row["url"]: row["id"] for row in index_rows("SELECT id,url FROM rolewatch_index.sources")}
    board, other = {"id": sources[BOARD], "kind": "greenhouse"}, {"id": sources[OTHER_BOARD], "kind": "greenhouse"}
    crawls = iter(range(0, 120, 12))

    def read(source, postings, **options):
        run = claim(SLOT + timedelta(hours=next(crawls)))
        step = index_store.record_source_read(run, source, postings, complete=True, **options)
        with store.db(control=True) as conn:
            index_store.finish_crawl(conn, run, "complete")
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
    assert index_store.unmerge_opening(index_conn, newer)
    # The reversed merge holds when the bridge and either side are listed again.
    for posting, url, expected in [(index_posting(2), OTHER_BOARD, newer), (bridge, BOARD, older)]:
        assert list_posting(index_conn, url, posting) == expected
    assert index_state(index_conn, newer)["state"] == "open"
    assert index_store.merge_openings(index_conn, newer, survivor, "identity_key", {})

    assert list_posting(index_conn, OTHER_BOARD, index_posting(2)) == survivor
    assert index_state(index_conn, survivor)["state"] == "open"


WVU_SITES = [f"https://wvu.wd1.myworkdayjobs.com/wday/cxs/wvu/{site}/jobs" for site in ("WVUH", "Careers")]


def workday_posting(requisition, title, *, url_requisition=None, site="WVUH"):
    return {"key": f"workday:wvu.wd1.myworkdayjobs.com:wvu:{requisition.lower()}", "title": title,
            "url": f"https://wvu.wd1.myworkdayjobs.com/{site}/job/Morgantown/{title}_{url_requisition or requisition}",
            "company": "WVU Medicine", "location": "Morgantown", "description": "Care for patients."}


def test_workday_postings_join_only_by_requisition(index_conn):
    for url in WVU_SITES:
        index_store.register_source(index_conn, "workday", url, "WVU Medicine", "workspace")
    # The URL IDs of two requisitions used to be cut to the same alias, "jr26".
    nurse = list_posting(index_conn, WVU_SITES[0], workday_posting("JR26-51933", "Nurse"))
    therapist = list_posting(index_conn, WVU_SITES[0], workday_posting("JR26-33311", "Therapist"))
    assert nurse != therapist
    # A URL can add a revision the requisition lacks. The requisition on the tenant's other site is the same opening,
    # and the URL as written still names it.
    revised = workday_posting("R-2729682", "Engineer", url_requisition="R-2729682-1")
    engineer = list_posting(index_conn, WVU_SITES[0], revised)
    assert list_posting(index_conn, WVU_SITES[1], {**revised, "url": revised["url"].replace("WVUH", "Careers")}) == engineer
    assert set(store.identity_keys({"url": revised["url"]})) <= set(index_state(index_conn, engineer)["identity_keys"])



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


def test_a_workday_file_saves_sightings_and_closes_what_three_files_in_a_row_leave_out(boards, tmp_path):
    from rolewatch import workday_feed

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
    assert index_rows("""SELECT v.posting->>'description' AS text FROM rolewatch_index.posting_presence p
                         JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
                         JOIN rolewatch_index.sources s ON s.id=p.source_id
                         WHERE s.url=%s AND p.posting_key ~ '33311$'""", WVU_SITES[0]) == [{"text": "Treat patients at home."}]
    assert (openings()["Cook"], openings()["Porter"]) == ("open", "closed")


def test_the_workday_file_reader_checks_the_manifest_at_most_hourly_whatever_it_finds(boards, monkeypatch):
    from rolewatch import workday_feed

    checks = []
    monkeypatch.setenv("ROLEWATCH_WORKDAY_FEED", "on")
    monkeypatch.setattr(workday_feed, "_checked_at", None)
    monkeypatch.setattr(workday_feed, "latest_file", lambda: checks.append(1) or (_ for _ in ()).throw(OSError("down")))
    now = datetime(2026, 12, 9, 15, tzinfo=UTC)
    for minutes in (0, 1, 59, 60):
        workday_feed.feed_tick(now=now + timedelta(minutes=minutes))
    assert len(checks) == 2


def test_the_workday_file_imports_apart_and_resumes_where_a_stopped_worker_left_it(boards, monkeypatch, tmp_path):
    from threading import Event

    from rolewatch import workday_feed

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


def test_a_candidate_a_workspace_needs_is_checked_first_and_shows_may_be_closed_until_then(boards, monkeypatch):
    from rolewatch import api

    snapshot = datetime(2026, 12, 9, 1, tzinfo=UTC)
    with store.db(control=True) as conn:
        index_store.register_source(conn, "workday", WVU_SITES[0], "WVU Medicine", "harvest")
        nurse = list_posting(conn, WVU_SITES[0], workday_posting("JR26-51933", "Nurse"))
        list_posting(conn, WVU_SITES[0], workday_posting("JR26-33311", "Therapist"))
        conn.execute("UPDATE rolewatch_index.posting_presence SET feed_missing_since=%s", (snapshot,))
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'rolewatch:local')",
                     (LOCAL_WORKSPACE_ID,))
        store._initialize_workspace(conn, LOCAL_WORKSPACE_ID)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
                        VALUES ('nurse','Nurse','WVU Medicine','https://example.test/job','v1','{"raw":{}}')""")
        conn.execute("INSERT INTO index_job_openings(job_id,opening_id) VALUES ('nurse',%s)", (nurse,))
        assert api.job_detail(conn, "nurse")["may_be_closed"]
    pages = {"Nurse": None, "Therapist": {"id": "JR26-33311", "title": "Therapist", "url": workday_posting(
        "JR26-33311", "Therapist")["url"], "description": "Care for patients.", "jobPostingInfo": {}}}
    checked = []

    def read_page(_source, path):
        checked.append(title := path.rsplit("/", 1)[1].split("_")[0])
        return pages[title]

    monkeypatch.setattr(index_crawl, "ADAPTERS", {"workday": SimpleNamespace(fetch_detail=read_page)})
    # The inbox job's candidate is due a check. The other waits for capacity the run has left.
    assert index_crawl.check_closure_candidates(lambda: None, lambda: False, due=True) == {
        "checked_live": 0, "checked_closed": 1}
    assert checked == ["Nurse"]
    assert index_crawl.check_closure_candidates(lambda: None, lambda: False, due=False) == {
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


CAREERS = "https://werkenbij.vanderzee.nl"
AGGREGATOR = "https://dewolffwerkt.nl"


@pytest.fixture
def sites(disposable_database, jsonld_site):
    return jsonld_site


def test_jsonld_crawl_closes_expired_postings_skips_pages_without_one_and_keeps_aggregator_ads_as_leads(sites,
                                                                                                         monkeypatch):
    from rolewatch.boards import jsonld

    planner = f"{CAREERS}/vacatures/planner/"
    sites.pages[planner] = sites.pages[planner].replace('"title": "Planner"',
                                                        '"title": "Planner", "validThrough": "2027-01-31"')
    with store.db(control=True) as conn:
        index_store.register_source(conn, "jsonld", f"{CAREERS}/vacature-sitemap.xml", "Van der Zee Logistiek",
                                    "harvest")
        index_store.register_source(conn, "jsonld", f"{AGGREGATOR}/job_listing-sitemap.xml", "dewolffwerkt.nl",
                                    "harvest", aggregator=True)
    teamleider = f"{CAREERS}/vacatures/teamleider/"
    sites.pages[teamleider], answer = 503, sites.pages[teamleider]
    crawl(scope="slow")
    assert openings() == {"Chauffeur CE": "open", "Planner": "open", "Heftruckchauffeur": "open"}
    # A page that failed in passing is retried by the next crawl, unlike a page without a posting.
    assert index_rows("SELECT retry FROM rolewatch_index.pages_without_posting WHERE key LIKE '%%/teamleider/'") == [
        {"retry": True}]
    sites.pages[teamleider] = answer
    assert [row["employer"] for row in index_rows("SELECT employer FROM rolewatch_index.leads ORDER BY employer")] == [
        "Bokma Bouw & Hoveniers", "Elzinga Irnsum", "Flevo Dijkstra"]

    # Past their validThrough, known postings are read again and close, even when they are most of the site.
    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 2, 1, tzinfo=tz)

    monkeypatch.setattr(jsonld, "datetime", Later)
    sites.reads.clear()
    crawl(12, "slow")
    assert openings() == {"Chauffeur CE": "closed", "Planner": "closed", "Heftruckchauffeur": "open"}
    assert index_rows("SELECT state FROM rolewatch_index.sources WHERE url=%s",
                      f"{CAREERS}/vacature-sitemap.xml") == [{"state": "active"}]
    # Known leads and pages found without a posting are not read again.
    assert not [url for url in sites.reads if url.startswith(f"{AGGREGATOR}/vacature/")
                or url.endswith(("/magazijnmedewerker/", "/vervuld/"))]
    assert sites.reads.count(teamleider) == 1
    assert index_rows("SELECT retry FROM rolewatch_index.pages_without_posting WHERE key LIKE '%%/teamleider/'") == [
        {"retry": False}]

    # A known page that answers without its markup keeps its opening, and a gone aggregator ad drops its lead.
    sites.pages[f"{CAREERS}/vacatures/heftruckchauffeur/"] = "<html><body>Even geduld...</body></html>"
    gone_ad = sorted(url for url in sites.pages if url.startswith(f"{AGGREGATOR}/vacature/"))[0]
    sites.pages[gone_ad] = 410
    monkeypatch.setattr(index_crawl, "KNOWN_DETAIL_REFRESH_AGE", timedelta(0))
    crawl(24, "slow")
    assert openings()["Heftruckchauffeur"] == "open"
    assert len(index_rows("SELECT key FROM rolewatch_index.leads")) == 2

    # A failed sitemap read closes nothing.
    sites.pages[f"{CAREERS}/vacature-sitemap.xml"] = 503
    crawl(36, "slow")
    assert openings()["Heftruckchauffeur"] == "open"


def test_wdc_harvest_registers_job_sitemaps_and_records_blocked_sites(sites, monkeypatch):
    from rolewatch import index_harvest

    sites.pages["https://geblokkeerd.nl/robots.txt"] = 403
    monkeypatch.setattr(index_harvest, "wdc_domains", lambda release: [
        "werkenbij.vanderzee.nl", "dewolffwerkt.nl", "geblokkeerd.nl", "indeed.co.uk", "myworkdayjobs.com", "co.uk"])
    assert index_harvest.run_harvest("WDC-2024-12") == {"jsonld": {
        "candidates": 3, "validated": 2, "new": 2, "blocked": 1}}
    assert index_rows("SELECT url,employer,aggregator FROM rolewatch_index.sources ORDER BY url") == [
        {"url": f"{AGGREGATOR}/job_listing-sitemap.xml", "employer": "dewolffwerkt.nl", "aggregator": True},
        {"url": f"{CAREERS}/vacature-sitemap.xml", "employer": "Van der Zee Logistiek", "aggregator": False}]
    assert index_rows("SELECT url,reason FROM rolewatch_index.harvest_rejections") == [
        {"url": "https://geblokkeerd.nl", "reason": "blocked"}]
    # A registered site is validated again, so a job sitemap it adds is found, and its known ones are not repeated.
    assert index_harvest.harvest("WDC-2024-12")["jsonld"] == {"candidates": 3, "validated": 2, "new": 0,
                                                              "rejected_earlier": 1}


def test_source_discovery_eval_scores_what_a_normal_crawl_of_the_discovered_sources_saves(jsonld_site, monkeypatch):
    import os

    from rolewatch import source_discovery
    from rolewatch.evals.targets import source_discovery as evaluation

    def discovered(label, _budget):
        with store.db(control=True) as conn:
            index_store.register_source(conn, "jsonld", f"{CAREERS}/vacature-sitemap.xml", "Van der Zee Logistiek",
                                        "discovery")
            index_store.register_source(conn, "jsonld", f"{AGGREGATOR}/job_listing-sitemap.xml", "dewolffwerkt.nl",
                                        "discovery", aggregator=True)
        return {"jsonld": {"new": 2}}  # The planner had no searches to run.

    monkeypatch.setenv("ROLEWATCH_EVAL_DB_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    monkeypatch.setattr(source_discovery, "run_day", discovered)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)  # The crawl would otherwise dedup and embed for real.
    settled = []
    monkeypatch.setattr(index_dedup, "dedup_new_openings", lambda check: settled.append(check) or {})
    snapshot = {"registry": [], "rejections": [], "misses": [], "references": [
        {"sample": "audit", "url": f"{CAREERS}/vacatures/planner/", "employer": "Van der Zee Logistiek",
         "title": "Planner", "location": ""},
        {"sample": "audit", "url": "https://elzinga.example/jobs/1", "employer": "Elzinga Irnsum",
         "title": "Hovenier", "location": ""}]}
    output = evaluation.run({"input": {"budget_usd": "1", "snapshot": snapshot}})
    # An aggregator's ads are leads, not openings, and cover no reference.
    assert {key: output[key] for key in ("searches", "sources_added", "openings", "leads", "misses_covered")} == {
        "searches": 0, "sources_added": 2, "openings": 3, "leads": 3,
        "misses_covered": {"audit": {"references": 2, "covered": 1}}}


def crawl_with_facts(hours=0, budget=Decimal(1)):
    crawl(hours)
    assert not index_facts.poll_index_facts(budget, select=True)


def test_description_facts_lease_recovers_without_releasing_another_worker(index_conn):
    original, replacement = uuid4(), uuid4()
    assert index_store.claim_description_facts(index_conn, original)
    assert not index_store.claim_description_facts(index_conn, replacement)
    index_conn.execute("UPDATE rolewatch_index.description_facts_lease SET expires_at=clock_timestamp()")
    assert index_store.claim_description_facts(index_conn, replacement)
    index_store.release_description_facts(index_conn, original)
    assert not index_store.claim_description_facts(index_conn, original)


@pytest.fixture
def location_batch(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")

    class Batch:
        terminal = False
        submitted = None
        on_submit = None
        silent = set()
        requests = ()
        response_details = {"cached_tokens": 20, "cache_write_tokens": 30}

        def __enter__(self):
            self.files = SimpleNamespace(create=self.upload, content=self.outputs)
            self.responses = SimpleNamespace(input_tokens=SimpleNamespace(count=self.count_input))
            self.batches = SimpleNamespace(create=self.submit, retrieve=self.retrieve, list=lambda **_: [self.submitted])
            return self

        def __exit__(self, *_):
            pass

        def with_options(self, *, max_retries):
            assert max_retries == 3
            return self

        def count_input(self, **body):
            assert set(body) == {"model", "input", "text", "reasoning", "truncation"}
            assert body["input"][0]["content"][0]["prompt_cache_breakpoint"] == {"mode": "explicit"}
            return SimpleNamespace(input_tokens=100)

        def upload(self, *, file, purpose, expires_after):
            assert purpose == "batch"
            self.requests = [json.loads(line) for line in file[1].splitlines()]
            return SimpleNamespace(id="file-input")

        def submit(self, *, input_file_id, endpoint, completion_window, **kwargs):
            assert input_file_id == "file-input"
            assert endpoint == "/v1/responses" and completion_window == "24h"
            self.submitted = SimpleNamespace(id="batch-1", input_file_id=input_file_id)
            if self.on_submit:
                self.on_submit()
            return self.submitted

        def retrieve(self, batch_id):
            assert batch_id == "batch-1"
            return SimpleNamespace(status="completed" if self.terminal else "in_progress",
                                   output_file_id="file-output", error_file_id=None)

        def outputs(self, file_id):
            assert file_id == "file-output"
            rows = []
            for item in reversed(self.requests):
                body = item["body"]
                posting = json.loads(body.get("input", body.get("messages"))[1]["content"])
                options = [] if posting["title"] in self.silent or "remote" not in posting["description"].lower() else [
                    {"mode": "remote", "area_quote": None, "hiring_area": ["United States", "Brazil"],
                     "worksites": [], "attendance": None, "zone_words": None, "quote": posting["description"]}]
                text = json.dumps({"work_options": options})
                completion = {"model": body["model"]}
                if item["url"] == index_facts_batch.CHAT_ENDPOINT:
                    completion.update(usage={"prompt_tokens": 100, "completion_tokens": 200},
                                      choices=[{"finish_reason": "stop", "message": {"content": text}}])
                else:
                    completion.update(status="completed",
                                      usage={"input_tokens": 100, "output_tokens": 200,
                                             "input_tokens_details": self.response_details},
                                      output=[{"type": "message",
                                               "content": [{"type": "output_text", "text": text}]}])
                rows.append(json.dumps({"custom_id": item["custom_id"], "response": {"body": completion}}))
            return SimpleNamespace(text="\n".join(rows))

    batch = Batch()
    monkeypatch.setattr(index_facts, "OpenAI", lambda **_: batch)
    # The fake batch stands in for the model on any text, so no description is silent here.
    monkeypatch.setattr(description_facts, "location_silent", lambda _posting: False)
    return batch


def test_index_facts_reuses_content_and_rereads_after_step_digest_changes(boards, location_batch, monkeypatch):
    title = "Same content across two postings"
    boards.rows[BOARD] = [listing(1, title=title), listing(2, title=title)]
    # Even provider I/O that needs a database transaction works with one pooled connection.
    location_batch.on_submit = lambda: index_rows("SELECT 1")
    with store.connection_pool(max_size=1) as pool, store.bind_connection_pool(pool):
        crawl_with_facts()
    assert len(location_batch.requests) == 1
    assert not index_rows("SELECT read_digest FROM rolewatch_index.saved_facts")
    location_batch.terminal = True
    index_facts.run_index_facts(Decimal(1))
    assert len(index_rows("SELECT read_digest FROM rolewatch_index.saved_facts")) == 1
    crawl_with_facts(12)
    assert not index_rows("SELECT batch_id FROM rolewatch_index.description_batches")

    row, = index_rows("SELECT reading_digest,reading FROM rolewatch_index.saved_facts")
    assert (row["reading_digest"], row["reading"]) == (reading_digest(), {"work_options": []})

    # A change to grounding alone maps the saved reading again instead of buying it again.
    location_batch.upload = lambda **_: pytest.fail("Bought a read that a saved reading holds")
    monkeypatch.setattr("rolewatch.countries.REGIONS", {**countries.REGIONS, "eu": ["DE", "FR"]})
    crawl_with_facts(24)
    assert len(index_rows("SELECT read_digest FROM rolewatch_index.saved_facts")) == 2
    del location_batch.upload

    monkeypatch.setattr(description_facts, "LOCATION_PROMPT", "location rules have changed")
    crawl_with_facts(36)
    index_facts.run_index_facts(Decimal(1))
    assert len(index_rows("SELECT read_digest FROM rolewatch_index.saved_facts")) == 3


def reading_digest():
    return reading_digests([description_facts.LOCATION_STEP])[description_facts.LOCATION_STEP]


def test_index_reads_run_in_several_batches_at_once(boards, location_batch, monkeypatch):
    monkeypatch.setattr(index_facts_batch, "MAX_REQUESTS", 1)
    boards.rows[BOARD] = [listing(1), listing(2), listing(3)]
    crawl_with_facts()
    batches = index_rows("SELECT items FROM rolewatch_index.description_batches ORDER BY id")
    keys = [key for batch in batches for key in batch["items"]]
    assert len(batches) == 3 and len(set(keys)) == 3
    # The reads the batches hold are not submitted again while they run.
    location_batch.upload = lambda **_: pytest.fail("Submitted a read a batch already holds")
    assert not index_facts.poll_index_facts(Decimal(1), select=True)
    assert len(index_rows("SELECT id FROM rolewatch_index.description_batches")) == 3


def test_index_reads_missing_board_facts_before_board_tags_that_prose_can_expand(disposable_database, location_batch):
    cases = json.loads((Path(__file__).parents[1] / "fixtures/posting_facts_eval.json").read_text())["cases"]
    payloads = {row["id"]: row["posting"]["board"]["payload"] for row in cases if row["posting"].get("board")}
    greenhouse = payloads["incident-greenhouse-worksites-attendance-form"]
    lever = payloads["incident-lever-remote-form-without-location-questions"]
    ashby = payloads["kept-ashby-remote-country-brazil"]
    ashby_url = "https://api.ashbyhq.com/posting-api/job-board/acme"
    description = "This position is remote anywhere in the United States or Brazil."
    settings = Settings(residence="BR", work_arrangements=["remote"])
    boards = {}
    examples = [
        ("greenhouse", BOARD, {**greenhouse, "location": {"name": ""}}, False),
        ("lever", "https://api.lever.co/v0/postings/acme", lever, False),
        ("greenhouse", BOARD, {**greenhouse, "location": {"name": "Onsite - Austin, TX"}}, True),
        ("ashby", ashby_url,
         {**ashby, "location": "United States", "address": {"postalAddress": {"addressCountry": "United States"}}}, True),
        ("ashby", ashby_url, ashby, False),
    ]
    with store.db(control=True) as conn:
        for number, (kind, url, raw, would_exclude) in enumerate(examples, 1):
            index_store.register_source(conn, kind, url, "Acme", "workspace")
            posting = index_posting(number, title=f"Engineer {number}", raw=raw, description=f"{description} ({number})")
            list_posting(conn, url, posting)
            facts = boards[posting["title"]] = board_facts(kind, raw, posting)
            if would_exclude:
                assert check(facts, settings).outcome == "excluded"

    location_batch.silent = {"Engineer 5"}
    index_facts.run_index_facts(Decimal(1), announce=lambda _: None)
    assert [json.loads(item["body"]["input"][1]["content"])["title"] for item in location_batch.requests] == [
        "Engineer 2", "Engineer 1", "Engineer 5", "Engineer 4", "Engineer 3"]
    location_batch.terminal = True
    summary = index_facts.run_index_facts(Decimal(1))
    assert summary["unread_share"] == 0
    assert summary["silent_share"] == 1 / 5
    assert summary["by_source_kind"]["ashby"]["silent_share"] == 1 / 2
    titles = {row["id"]: row["title"] for row in index_rows("SELECT id,title FROM rolewatch_index.openings")}
    step = digests((description_facts.LOCATION_STEP,))[description_facts.LOCATION_STEP]
    with store.db(control=True) as conn:
        assert not list(index_store.unread_versions(conn, step))
        for row, _, saved in index_store.match_facts(conn, titles, [step]):
            assert check(merge(boards[titles[row["id"]]], saved[step]), settings).outcome == "continue"


def test_collecting_a_big_batch_keeps_the_facts_lease_alive(disposable_database, monkeypatch):
    claim = uuid4()
    with store.db(control=True) as conn:
        assert index_store.claim_description_facts(conn, claim)
        conn.execute("UPDATE rolewatch_index.description_facts_lease SET expires_at=clock_timestamp()+interval '1 second'")
    monkeypatch.setattr(index_facts_batch, "RENEW_SECONDS", 0)
    assert list(index_facts_batch.holding_lease(["a", "b"], claim)) == ["a", "b"]
    row, = index_rows("SELECT expires_at > clock_timestamp() + interval '4 minutes' AS renewed FROM rolewatch_index.description_facts_lease")
    assert row["renewed"]
    # A lapsed lease that nobody took over is still ours, so a slow save does not cancel its own poll.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.description_facts_lease SET expires_at=clock_timestamp()-interval '1 second'")
    assert list(index_facts_batch.holding_lease(["a"], claim)) == ["a"]
    # Once another poll claims it, the stale poll stops and its save rolls back.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.description_facts_lease SET expires_at=clock_timestamp()-interval '1 second'")
        assert index_store.claim_description_facts(conn, uuid4())
    with pytest.raises(CancelledError):
        list(index_facts_batch.holding_lease(["a"], claim))


def test_settling_a_batch_commits_only_under_the_lease_it_still_holds(boards, location_batch, monkeypatch):
    boards.rows[BOARD] = [listing(1)]
    crawl_with_facts()
    job = index_rows("SELECT * FROM rolewatch_index.description_batches")[0]
    facts = {key: (PostingFacts(), {}) for key in job["items"]}
    mine, taken = uuid4(), uuid4()

    def lapse(conn):
        conn.execute("UPDATE rolewatch_index.description_facts_lease SET expires_at=clock_timestamp()-interval '1 second'")

    # Another poll took over a lapsed lease: the stale settle saves nothing and keeps the batch for its owner.
    with store.db(control=True) as conn:
        assert index_store.claim_description_facts(conn, mine)
        lapse(conn)
        assert index_store.claim_description_facts(conn, taken)
    with pytest.raises(CancelledError):
        index_facts_batch.finish(job, mine, facts, Decimal(0), 0, 0)
    assert index_rows("SELECT id FROM rolewatch_index.description_batches")
    assert not index_rows("SELECT 1 FROM rolewatch_index.saved_facts")

    # A settle that outlasts its lease with nobody replacing it commits and leaves a live lease for the next step.
    with store.db(control=True) as conn:
        index_store.release_description_facts(conn, taken)
        assert index_store.claim_description_facts(conn, mine)
    save = store.save_posting_facts

    def save_slowly(*args, conn, **kwargs):
        save(*args, conn=conn, **kwargs)
        lapse(conn)

    monkeypatch.setattr(store, "save_posting_facts", save_slowly)
    index_facts_batch.finish(job, mine, facts, Decimal(0), 0, 0)
    assert not index_rows("SELECT id FROM rolewatch_index.description_batches")
    assert index_rows("SELECT 1 FROM rolewatch_index.saved_facts")
    row, = index_rows("SELECT expires_at > clock_timestamp() + interval '4 minutes' AS live FROM rolewatch_index.description_facts_lease")
    assert row["live"]


def test_index_reads_start_on_their_own_poll_and_retry_a_lost_lease(boards, location_batch, monkeypatch):
    boards.rows[BOARD] = [listing(1)]
    crawl()
    # Only a selecting poll scans. The worker selects hourly, so reads never wait for a crawl to finish.
    assert not index_facts.poll_index_facts(Decimal(1), select=False)
    # With no budget to read, a new crawl still gets its coverage report, once.
    assert not index_facts.poll_index_facts(Decimal(0), select=True)
    row, = index_rows("SELECT summary FROM rolewatch_index.crawl_runs")
    assert row["summary"]["description_facts"]["unread"] == 1
    select = index_facts.unread_backlogs
    # A selection looks only at the newest `limit` unread versions, so a restart rescans a window, not the index.
    step = digests((description_facts.LOCATION_STEP,))[description_facts.LOCATION_STEP]
    with store.db(control=True) as conn:
        assert sum(map(len, select(conn, step, 0))) == 0
        assert sum(map(len, select(conn, step, 1))) == 1
    monkeypatch.setattr(index_facts, "unread_backlogs", lambda *_: pytest.fail("Selected without room for a read"))
    # A budget below the output cap's cost alone cannot buy a read.
    short = index_facts_batch.minimum_cost() - Decimal("0.000001")
    assert not index_facts.poll_index_facts(short, select=True)
    # A read another process saves after the unlocked selection is not submitted again.
    def select_then_read_elsewhere(conn, step_digest, limit):
        backlogs = select(conn, step_digest, limit)
        for key in chain.from_iterable(backlogs):
            store.save_posting_facts(step_digest, key, PostingFacts())
        return backlogs

    monkeypatch.setattr(index_facts, "unread_backlogs", select_then_read_elsewhere)
    assert not index_facts.poll_index_facts(Decimal(1), select=True)
    assert not location_batch.requests
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.saved_facts")
    monkeypatch.setattr(index_facts, "unread_backlogs", select)

    # A poll that finds another process holding the lease asks the next poll to select, rather than losing the selection.
    with store.db(control=True) as conn:
        assert index_store.claim_description_facts(conn, uuid4())
    assert index_facts.poll_index_facts(Decimal(1), select=True)
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.description_facts_lease")

    # The selection holds no lease, however long it runs. Losing the lease while submitting asks the next poll to select.
    renew = index_store.renew_description_facts

    def lose_lease(conn, claim_id):
        conn.execute("UPDATE rolewatch_index.description_facts_lease SET expires_at=clock_timestamp()")
        index_store.claim_description_facts(conn, uuid4())
        renew(conn, claim_id)

    monkeypatch.setattr(index_store, "renew_description_facts", lose_lease)
    assert index_facts.poll_index_facts(Decimal(1), select=True)
    assert not location_batch.requests and not index_rows("SELECT 1 FROM rolewatch_index.description_batches")
    monkeypatch.setattr(index_store, "renew_description_facts", renew)
    assert not index_facts.poll_index_facts(Decimal(1), select=True)
    assert len(location_batch.requests) == 1
    assert index_rows("SELECT batch_id FROM rolewatch_index.description_batches") == [{"batch_id": "batch-1"}]
    # A crawl that ends while the batch runs still gets its coverage report, and nothing else is submitted.
    location_batch.upload = lambda **_: pytest.fail("Submitted while a batch runs")
    crawl(12)
    assert not index_facts.poll_index_facts(Decimal(1), select=True)
    row, = index_rows("SELECT summary FROM rolewatch_index.crawl_runs ORDER BY id DESC LIMIT 1")
    assert row["summary"]["description_facts"]["unread"] == 1


def test_index_facts_poll_reads_one_window_at_a_time(boards, location_batch, monkeypatch):
    monkeypatch.setattr(index_facts, "SCAN_WINDOW", 1)
    boards.rows[BOARD] = [listing(number, title=f"Role {number}", content=f"Remote role {number}")
                          for number in range(1, 4)]
    crawl_with_facts()
    first, = (item["custom_id"] for item in location_batch.requests)
    # The batch in flight still counts as unread, so the next window reaches past it once the batch settles.
    location_batch.terminal = True
    assert not index_facts.poll_index_facts(Decimal(1), select=True)
    second, = (item["custom_id"] for item in location_batch.requests)
    assert second != first
    assert index_rows("SELECT count(*) AS saved FROM rolewatch_index.saved_facts") == [{"saved": 1}]


def test_index_reads_only_descriptions_that_name_a_work_mode_once_each(boards, location_batch, monkeypatch):
    monkeypatch.setattr(description_facts, "location_silent", LOCATION_SILENT)
    shared = "Remote role building data pipelines."
    restricted = "Build data pipelines. Candidates must be authorized to work in the United States."
    boards.rows[BOARD] = [listing(1), listing(2, title="Data Engineer", content=shared),
                          listing(3, title="Pipeline Engineer", content=shared),
                          listing(4, title="Platform Engineer", content=restricted)]
    detail, details = digests([description_facts.STEP])[description_facts.STEP], []

    def extract(posting, step):
        assert step == description_facts.STEP
        details.append(posting["title"])
        return PostingFacts(), {}

    monkeypatch.setattr(description_facts, "extract", extract)
    crawl()
    with store.db(control=True) as conn:  # A reader change leaves a silent posting's board facts to read from its payload.
        conn.execute("""UPDATE rolewatch_index.posting_versions SET board_facts_revision='stale'
                        WHERE posting->>'title'='Engineer 1'""")
    assert not index_facts.poll_index_facts(Decimal(1), select=True)
    # The two postings that share a description take one request. The silent ones take none, and the board-remote one
    # that says who may apply takes the detail read that screening reuses.
    request, = (json.loads(item["body"]["input"][1]["content"]) for item in location_batch.requests)
    assert request["description"] == shared
    assert details == ["Platform Engineer"]
    assert len(index_rows("SELECT 1 FROM rolewatch_index.saved_facts WHERE step_digest=%s", detail)) == 1
    location_batch.terminal = True
    summary = index_facts.run_index_facts(Decimal(1))
    assert summary["unread_share"] == 0
    claims = [row["facts"]["work_options"]["claims"] for row in index_rows(
        "SELECT facts FROM rolewatch_index.saved_facts WHERE step_digest<>%s ORDER BY facts::text", detail)]
    assert sorted(map(len, claims)) == [0, 0, 1, 1]


def test_index_location_batch_leaves_screening_call_capacity(boards, location_batch, monkeypatch):
    monkeypatch.setenv("ROLEWATCH_OPENAI_DAILY_CALL_LIMIT", "3")
    boards.rows[BOARD] = [listing(number, content=f"Build data pipelines {number}.") for number in range(1, 65)]
    user = uuid4()
    with store.db(control=True) as conn:
        conn.execute("INSERT INTO rolewatch_control.workspaces (id,auth_subject) VALUES (%s,'user_alice')", (user,))
    with store.bind_workspace(user):
        paid_usage.reserve_call("openai", Decimal("0.01"))

    crawl_with_facts()
    assert len(location_batch.requests) == 64

    with store.bind_workspace(user):
        paid_usage.reserve_call("openai", Decimal("0.01"), count=2)
        with pytest.raises(paid_usage.PaidUsageLimit) as reached:
            paid_usage.reserve_call("openai", Decimal("0.01"))
        assert reached.value.reason == "shared_openai"


@pytest.mark.parametrize("settlement,spend", [
    ("responses", Decimal("0.000054475")),
    ("missing_write_usage", Decimal("0.0000551")),
    ("legacy_chat", Decimal("0.000055")),
])
def test_crawl_reserves_batch_cost_after_the_crawl_and_settles_it_after_a_restart(
        boards, location_batch, settlement, spend, caplog):
    old_endpoint = settlement == "legacy_chat"
    first = "Work remotely from the United States and Brazil." if old_endpoint else "Workplace missing."
    boards.rows[BOARD] = [listing(1, content=first), listing(2, content="Board-tagged.",
                                                                location={"name": "Remote - Canada"})]
    budget = Decimal("0.0006")
    with store.bind_workspace(INDEX_WORKSPACE_ID), paid_usage.daily_budget("source_discovery", Decimal(3)):
        prior = paid_usage.reserve_call("openai", Decimal(2))
        paid_usage.record_usage(prior, estimated_dollars=Decimal(2))

    def on_submit():
        assert index_rows("SELECT state FROM rolewatch_index.crawl_runs") == [{"state": "complete"}]
        with store.bind_workspace(INDEX_WORKSPACE_ID), paid_usage.daily_budget("index_facts", budget):
            # A different transaction sees the outstanding hold before the provider returns.
            with pytest.raises(paid_usage.PaidUsageLimit, match="daily index_facts budget"):
                paid_usage.reserve_call("openai", Decimal("0.0003"))

    location_batch.on_submit = on_submit
    if settlement == "missing_write_usage":
        location_batch.response_details = {"cached_tokens": 20}
    crawl_with_facts(budget=budget)
    assert len(location_batch.requests) == 1
    batch, = index_rows("SELECT hold_dollars,endpoint FROM rolewatch_index.description_batches")
    # 100 counted input tokens at the cache-write rate and the complete 1,280 output cap.
    assert batch == {"hold_dollars": Decimal("0.00032625"), "endpoint": "/v1/responses"}
    ledger, = index_rows("SELECT spent_dollars,reserved_dollars FROM rolewatch_control.daily_budgets WHERE budget='index_facts'")
    assert ledger == {"spent_dollars": 0, "reserved_dollars": batch["hold_dollars"]}
    row, = index_rows("SELECT summary FROM rolewatch_index.crawl_runs")
    assert row["summary"]["description_facts"]["unread_share"] == 1
    # Simulate a worker losing the successful create response before it records the provider ID.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.description_batches SET batch_id=NULL")
        if old_endpoint:
            conn.execute("UPDATE rolewatch_index.description_batches SET endpoint=DEFAULT,step_digest=%s", ("0" * 64,))
            for item in location_batch.requests:
                item["url"] = index_facts_batch.CHAT_ENDPOINT
                item["body"]["messages"] = item["body"].pop("input")
    index_facts.run_index_facts(Decimal(0))
    assert index_rows("SELECT batch_id FROM rolewatch_index.description_batches") == [{"batch_id": "batch-1"}]
    # Allow collection while paid submission is disabled, such as after a worker restart.
    location_batch.terminal = True
    index_facts.run_index_facts(Decimal(0))
    ledger, = index_rows("SELECT spent_dollars,reserved_dollars FROM rolewatch_control.daily_budgets WHERE budget='index_facts'")
    assert ledger == {"spent_dollars": spend, "reserved_dollars": 0}
    settled, = (event for event in caplog.records if event.message == "index_location_batch_finished")
    assert (settled.reads, settled.paid_reads, settled.cache_hit_reads, settled.assumed_reads) == (1, 1, int(not old_endpoint), 0)
    assert settled.cost_usd == float(spend)
    row, = index_rows("SELECT summary FROM rolewatch_index.crawl_runs")
    if old_endpoint:
        saved, = index_rows("SELECT step_digest,facts FROM rolewatch_index.saved_facts")
        assert saved["step_digest"] == "0" * 64
        assert saved["facts"]["work_options"]["claims"][0]["value"]["mode"] == "remote"
        assert row["summary"]["description_facts"]["unread_share"] == 1
    else:
        assert row["summary"]["description_facts"]["by_source_kind"]["greenhouse"]["unread"] == 1
        assert row["summary"]["description_facts"]["silent_share"] == 1
    assert not index_rows("SELECT batch_id FROM rolewatch_index.description_batches")


def test_a_submit_cut_short_by_a_deploy_reuses_its_saved_input_counts(boards, location_batch, monkeypatch):
    boards.rows[BOARD] = [listing(number, content=f"Build data pipelines {number}.") for number in (1, 2)]
    crawl()
    upload = location_batch.upload

    def stop_worker(**_):
        raise CancelledError

    monkeypatch.setattr(location_batch, "upload", stop_worker)
    assert index_facts.poll_index_facts(Decimal(1), select=True)
    assert len(index_rows("SELECT input_tokens FROM rolewatch_index.read_input_tokens")) == 2
    monkeypatch.setattr(location_batch, "upload", upload)

    def count_shared_request_only(**body):
        assert json.loads(body["input"][1]["content"])["title"] == "", "Counted a saved read again"
        return SimpleNamespace(input_tokens=100)

    monkeypatch.setattr(location_batch, "count_input", count_shared_request_only)
    assert not index_facts.poll_index_facts(Decimal(1), select=True)
    assert len(location_batch.requests) == 2
    # Settling the batch drops its counts.
    location_batch.terminal = True
    index_facts.run_index_facts(Decimal(0))
    assert not index_rows("SELECT 1 FROM rolewatch_index.read_input_tokens")


@pytest.mark.parametrize("rejected_title", [None, "Engineer 2", ""], ids=["budget", "one_posting", "shared_request"])
def test_batch_counts_other_reads_when_one_is_too_large_or_invalid(
        boards, location_batch, monkeypatch, caplog, rejected_title):
    boards.rows[BOARD] = [
        listing(1, content="First job."), listing(2, content="Expensive job."), listing(3, content="Third job."),
    ]

    def count_input(**body):
        posting = json.loads(body["input"][1]["content"])
        if posting["title"] == rejected_title:
            response = httpx.Response(400, request=httpx.Request("POST", "https://api.openai.com"))
            raise APIStatusError("Input count failed", response=response, body=None)
        return SimpleNamespace(input_tokens=50_000 if posting["title"] == "Engineer 2" else 100)

    monkeypatch.setattr(location_batch, "count_input", count_input)
    crawl_with_facts(budget=Decimal("0.0007"))
    if rejected_title == "":
        assert not location_batch.requests
        assert "index_facts_failed" in caplog.messages
        return
    titles = {json.loads(item["body"]["input"][1]["content"])["title"] for item in location_batch.requests}
    assert titles == {"Engineer 1", "Engineer 3"}
    if rejected_title:
        assert "index_location_count_rejected" in caplog.messages
    batch, = index_rows("SELECT hold_dollars FROM rolewatch_index.description_batches")
    assert batch["hold_dollars"] == Decimal("0.0006525")


def test_extractor_drift_queues_replacement_and_rejects_a_still_live_missing_opening(
    disposable_database, monkeypatch,
):
    from rolewatch import extracted

    root, employer = "https://acme-careers.com/", "Acme"
    listing_url = root + "careers"
    urls = [f"{listing_url}/{i}" for i in range(1, 4)]
    pages = {url: f'<header>Acme</header><h1>Engineer {i}</h1><p>Build data tools.</p>'
                  '<a class="apply" href="/apply">Apply</a>' for i, url in enumerate(urls, 1)}
    original = '<ul>' + ''.join(f'<li><a href="{url}">Engineer {i}</a></li>'
                                for i, url in enumerate(urls, 1)) + '</ul>'
    pages[listing_url] = original
    spec = extracted.ExtractorSpec.model_validate({
        "listing_url": listing_url,
        "listing": {"format": "html", "script": None, "rows": "li", "url": "a", "title": "a", "next": None},
        "detail": {"format": "html", "script": None, "title": "h1", "location": None,
                   "description": "p", "apply": ".apply"},
    })
    def invoke_writer(*_args):
        call = paid_usage.reserve_call("openai", Decimal("0.0001"))
        paid_usage.record_usage(call, estimated_dollars=Decimal("0.00001"))
        return spec

    write_spec = Mock(side_effect=invoke_writer)

    def read_page(_site, url):
        if url in pages:
            page = pages[url]
            return page if isinstance(page, extracted.PageSample) else extracted.PageSample(url=url, body=page)
        raise HTTPError(url, 404, "Gone", None, None)

    monkeypatch.setattr(extracted.PublicSite, "read", read_page)
    monkeypatch.setattr(extracted, "write_spec", write_spec)
    monkeypatch.setattr(index_crawl, "model_configured", lambda: True)
    monkeypatch.setenv("EXTRACTOR_WRITER_DAILY_USD", "1")
    with store.db(control=True) as conn:
        index_store.record_harvested_board(conn, "discovery", {"kind": "jsonld", "url": root.rstrip("/")},
                                          "invalid", "discovery")
        index_store.record_employer_lookups(conn, [{"key": "acme", "employer": employer, "url": urls[0]}], (1, 7))
        assert index_store.queue_extractors(conn, []) == 1
        assert index_store.queue_extractors(conn, []) == 0
    row, = index_rows("SELECT id FROM rolewatch_index.sources WHERE kind='extracted'")
    source_id = row["id"]

    _, onboarded = index_crawl.crawl_subset(source_ids=[source_id])
    assert onboarded["extractor_specs_accepted"] == 1
    expected = {f"Engineer {i}": "open" for i in range(1, 4)}
    assert openings() == expected
    original_detail = pages[urls[0]]
    pages[urls[0]] = original_detail.replace("<h1>", '<div role="heading">').replace("</h1>", "</div>")
    with monkeypatch.context() as refresh:
        refresh.setattr(index_crawl, "KNOWN_DETAIL_REFRESH_AGE", timedelta(0))
        _, changed_detail = index_crawl.crawl_subset(source_ids=[source_id])
    assert (changed_detail["extractor_drifted"], changed_detail["closed"]) == (1, 0)
    assert openings() == expected

    pages[urls[0]] = original_detail
    index_crawl.crawl_subset(source_ids=[source_id])
    assert write_spec.call_count == 1

    pages[listing_url] = '<ul>' + ''.join(f'<li><a href="{url}">Engineer {i}</a></li>'
                                         for i, url in enumerate(urls[:1], 1)) + '</ul>'
    _, drifted = index_crawl.crawl_subset(source_ids=[source_id])
    assert (drifted["extractor_drifted"], drifted["closed"]) == (1, 0)
    assert openings() == expected

    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.extractors SET generate_after=now()")
    _, rejected = index_crawl.crawl_subset(source_ids=[source_id])
    assert (rejected["extractor_specs_accepted"], rejected["closed"], write_spec.call_count) == (0, 0, 2)
    assert openings() == expected
    assert index_rows("SELECT spec,needs_generation FROM rolewatch_index.extractors") == [
        {"spec": spec.model_dump(), "needs_generation": True}
    ]

    assert index_rows("SELECT consecutive_failures FROM rolewatch_index.sources WHERE kind='extracted'") == [
        {"consecutive_failures": 1},
    ]

    # The next read sees a normal empty listing, one gone page, one filled notice and one redirect.
    pages[listing_url] = "<main>No open roles</main>"
    del pages[urls[0]]
    pages[urls[1]] = "<header>Acme</header><h1>This role has been filled</h1>"
    pages[urls[2]] = extracted.PageSample(url=listing_url, body=pages[listing_url])
    _, settled = index_crawl.crawl_subset(source_ids=[source_id])
    assert (settled["extractor_specs_accepted"], settled["closed"], write_spec.call_count) == (0, 3, 2)
    assert openings() == dict.fromkeys(expected, "closed")
    pages[listing_url] = original
    pages[urls[0]] = "<header>Acme</header><h1>Engineer 1</h1><p>Build data tools.</p>"
    _, reopened = index_crawl.crawl_subset(source_ids=[source_id])
    assert reopened["seen"] == 1
    assert openings() == {"Engineer 1": "open", "Engineer 2": "closed", "Engineer 3": "closed"}

    # A static shell pauses this source and preserves the last known posting.
    pages[listing_url] = '<main id="root"></main><script src="/jobs.js"></script>'
    _, shell = index_crawl.crawl_subset(source_ids=[source_id])
    assert (shell["extractor_empty_shells"], shell["closed"], write_spec.call_count) == (1, 0, 2)
    assert index_rows("SELECT state FROM rolewatch_index.sources WHERE kind='extracted'") == [{"state": "paused"}]
    assert openings()["Engineer 1"] == "open"


def test_extractor_writes_reject_an_outdated_snapshot_and_ignore_skipped_generation(disposable_database):
    root = "https://careers.acme.com/"
    job_url = root + "jobs/1"
    older, newer = datetime.now(UTC) - timedelta(seconds=1), datetime.now(UTC)
    with store.db(control=True) as conn:
        index_store.record_harvested_board(conn, "discovery", {"kind": "jsonld", "url": root.rstrip("/")},
                                          "invalid", "discovery")
        index_store.queue_extractors(conn, [{"url": job_url, "employer": "Acme"}])
        source = conn.execute("SELECT id,kind FROM rolewatch_index.sources WHERE kind='extracted'").fetchone()
        assert root not in index_store.employer_source_urls(conn)
        first = index_store.start_crawl(conn, uuid4(), source_ids=[source["id"]])
    with store.db(control=True) as conn:
        second = index_store.start_crawl(conn, uuid4(), source_ids=[source["id"]])
        assert index_store.claim_extractor_generation(conn, source["id"], None)
        assert not index_store.claim_extractor_generation(conn, source["id"], None)

    index_store.record_source_read(second, source, [], complete=False, started=newer, generation_deferred=True)
    with store.db(control=True) as conn:
        stale = index_store.start_crawl(conn, uuid4(), source_ids=[source["id"]])
    posting = {"key": "web:" + job_url, "url": job_url, "title": "Engineer", "company": "Acme",
               "description": "Build data tools.", "raw": {}}
    step = index_store.record_source_read(first, source, [posting], complete=True, started=older,
                                          extractor_spec={"listing_url": root})
    assert step["new_openings"] == 1
    superseded = index_store.record_source_read(stale, source, [], complete=True, started=newer, gone=[posting["key"]])
    assert superseded["closed"] == 0
    assert openings() == {"Engineer": "open"}
    with store.db(control=True) as conn:
        assert index_store.extractor_state(conn, source["id"])["read_started_at"] == older
        assert root in index_store.employer_source_urls(conn)


def test_pending_extractor_keeps_fresh_alternatives_to_its_expired_sample(disposable_database):
    root = "https://careers.acme.com/"
    limit = index_store.EXTRACTOR_SAMPLE_URLS
    expired = [root + f"jobs/{i}" for i in range(2 * limit)]
    fresh = root + "jobs/new"
    with store.db(control=True) as conn:
        index_store.record_harvested_board(conn, "discovery", {"kind": "jsonld", "url": root.rstrip("/")},
                                          "invalid", "discovery")
        old_misses = [{"url": job, "employer": "Acme"} for job in expired]
        assert index_store.queue_extractors(conn, old_misses) == 1
        misses = [*old_misses, {"url": fresh, "employer": "Acme"}]
        source_id = conn.execute("SELECT id FROM rolewatch_index.sources WHERE url=%s", (root,)).fetchone()["id"]
        assert index_store.queue_extractors(conn, misses) == 0
        assert index_store.extractor_state(conn, source_id)["sample_urls"] == expired[limit:]
        assert index_store.queue_extractors(conn, misses) == 0
        assert index_store.extractor_state(conn, source_id)["sample_urls"] == [fresh, *expired[:limit - 1]]


def test_guest_preview_screens_the_best_openings_flags_unknowns_and_carries_answers_into_a_new_account(
        boards, monkeypatch):
    text = "This is a remote role. Applicants must live in the United States."
    us_only, unread, brazil = (index_posting(number, title=f"Engineer {number}", description=f"{text} {number}")
                               for number in (1, 2, 3))
    location = digests([description_facts.LOCATION_STEP])[description_facts.LOCATION_STEP]
    with store.db(control=True) as conn:
        for posting in (us_only, unread, brazil):
            list_posting(conn, BOARD, posting)
        for posting, area in ((us_only, ["US"]), (brazil, ["BR"])):
            claim_ = Claim(value=WorkOption(mode="remote", hiring_area=area), source="description",
                           ref="description", quote=posting["description"])
            store.save_posting_facts(location, description_facts.read_key(posting),
                                     PostingFacts(work_options=Fact(claims=[claim_])), conn=conn)
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    monkeypatch.setattr(description_facts, "extract", lambda posting, step: (PostingFacts(), None))
    answers = guest_preview.Answers(titles=["Data Engineer"], residence="BR", work_arrangements=["remote"])
    preview_id, matches = guest_preview.preview(answers, None)
    # The US-only opening never reaches screening. The unread one stays, flagged, and the Brazil one is not.
    assert [(match["title"], match["work_location"], match["needs_review"]) for match in matches] == [
        ("Engineer 2", None, True), ("Engineer 3", {"arrangement": "remote", "places": ["Brazil"]}, False)]
    # A spent guest budget keeps the answers under the same preview.
    def spent(*_):
        raise paid_usage.PaidUsageLimit("Guest previews reached today's limit.", None)

    monkeypatch.setattr(index_match, "query_vectors", spent)
    assert guest_preview.preview(answers, preview_id) == (preview_id, None)
    # With the work they want described, signing up starts the account's first search.
    with store.db(control=True) as conn:
        conn.execute("""UPDATE rolewatch_control.guest_previews
                        SET criteria = jsonb_set(criteria, '{skills}', '["Build data pipelines"]') WHERE id=%s""",
                     (preview_id,))
    monkeypatch.setattr(screening_runs, "model_configured", lambda: True)
    workspace, _ = store.provision_workspace("user_alice", "alice@example.test")
    with store.bind_workspace(workspace):
        assert guest_preview.claim(preview_id)
        assert not guest_preview.claim(preview_id)
        with store.db() as conn:
            saved = store.profile_data(conn)
            assert conn.execute("SELECT count(*) AS total FROM runs WHERE kind='search'").fetchone()["total"] == 1
    assert (saved["criteria"]["titles"], saved["criteria"]["residence"]) == (["Data Engineer"], "BR")


def test_match_fills_the_cut_keeps_unread_board_tags_and_skips_openings_keys_rule_out(boards, monkeypatch):
    settings = Settings(residence="BR", work_arrangements=["remote"], employment_types=["full-time"])
    ashby = "https://api.ashbyhq.com/posting-api/job-board/acme"
    us_remote = {"workplaceType": "Remote", "location": "United States", "employmentType": "Contract",
                 "address": {"postalAddress": {"addressCountry": "United States"}}}
    tagged = index_posting(2, title="Engineer 2", raw=us_remote)
    tagged_facts = board_facts("ashby", us_remote, tagged)
    assert check(tagged_facts, settings).criterion == "employment_types"
    assert check(tagged_facts, settings.model_copy(update={"employment_types": []})).criterion == "residence"
    text = "Applicants must live in the United States."
    excluded = index_posting(1, title="Engineer 1", description=text)
    quoted = Claim(value=WorkOption(mode="remote", hiring_area=["US"]), source="description",
                   ref="description", quote=text)
    step = description_facts.LOCATION_STEP
    with store.db(control=True) as conn:
        index_store.register_source(conn, "ashby", ashby, "Acme", "workspace")
        excluded_id = list_posting(conn, BOARD, excluded)
        tagged_id = list_posting(conn, ashby, tagged)
        unknown_id = list_posting(conn, BOARD, index_posting(3, title="Engineer 3"))
        store.save_posting_facts(digests([step])[step], description_facts.read_key(excluded),
                                 PostingFacts(work_options=Fact(claims=[quoted])), conn=conn)
    monkeypatch.setattr(index_match, "MATCH_PAGE", 1, raising=False)
    monkeypatch.setattr(index_match, "MATCH_CANDIDATES", 2, raising=False)
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        assert index_match.match(LOCAL_WORKSPACE_ID, {}, settings) == [tagged_id, unknown_id]
    # The openings the match checked without a location read go to the front of the reads, until each is read.
    location = digests([step])[step]
    with store.db(control=True) as conn:
        demanded, *rest = index_facts.unread_backlogs(conn, location, 10)
        assert sorted(opening for opening, _ in demanded.values()) == [tagged_id, unknown_id]
        assert all(set(demanded).isdisjoint(backlog) for backlog in rest)
        store.save_posting_facts(location, description_facts.read_key(tagged), PostingFacts(), conn=conn)
        assert index_store.prune_read_demand(conn, location) == 1
    assert index_rows("SELECT opening_id FROM rolewatch_index.read_demand") == [{"opening_id": unknown_id}]
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                     (location, description_facts.read_key(tagged)))
    # Once the facts scan saves location keys, the read opening is left out before ranking. Keys from older rules,
    # or from before a newer saved read, are ignored until a scan recomputes them.
    revision = index_match.location_keys_revision()
    with store.db(control=True) as conn:
        index_store.save_location_keys(conn, settled_scan(conn), revision)
        assert index_match.unranked(conn, settings, []) == [tagged_id, unknown_id]
        monkeypatch.setattr(index_match, "location_keys_revision", lambda: "older")
        assert index_match.unranked(conn, settings, []) == sorted([excluded_id, tagged_id, unknown_id])
        monkeypatch.setattr(index_match, "location_keys_revision", lambda: revision)
    brazil = Claim(value=WorkOption(mode="remote", hiring_area=["BR"]), source="description", ref="description",
                   quote=text)
    # Replacing the location read itself keeps the opening, in ranking and in the unranked tail, until a scan reads the
    # new facts. That scan keeps it for Brazil, and restoring the US-only read hides it again after the next scan.
    monkeypatch.setattr(index_match, "MATCH_CANDIDATES", 3, raising=False)
    for claim_, kept in ((brazil, True), (quoted, False)):
        with store.db(control=True) as conn:
            store.save_posting_facts(digests([step])[step], description_facts.read_key(excluded),
                                     PostingFacts(work_options=Fact(claims=[claim_])), conn=conn)
            assert excluded_id in index_match.unranked(conn, settings, [])
        with store.bind_workspace(LOCAL_WORKSPACE_ID):
            # The page check, which reads the facts directly, decides it.
            assert (excluded_id in index_match.match(LOCAL_WORKSPACE_ID, {}, settings)) == kept
        with store.db(control=True) as conn:
            index_store.save_location_keys(conn, settled_scan(conn), revision)
            assert (excluded_id in index_match.unranked(conn, settings, [])) == kept
    # A screening read adds Brazil while a concurrent scan, which cannot see it yet, saves keys from the older facts.
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.location_keys")
    with store.db(control=True) as screening:
        store.save_posting_facts(index_match.fact_steps()[1], description_facts.read_key(excluded),
                                 PostingFacts(work_options=Fact(claims=[brazil])), conn=screening)
        with store.db(control=True) as scan:
            stale = index_facts.location_keys_scan(scan)
            assert [row[0] for row in stale.rows] == [excluded_id]
            index_store.save_location_keys(scan, stale, revision)
    with store.db(control=True) as conn:
        assert index_match.unranked(conn, settings, []) == sorted([excluded_id, tagged_id, unknown_id])
        # The next scan sees the read and keeps the opening for Brazil.
        keys = index_facts.location_keys_scan(conn)
        index_store.save_location_keys(conn, keys, revision)
        assert index_match.unranked(conn, settings, []) == sorted([excluded_id, tagged_id, unknown_id])
    # A slow scan reads the US-only facts. Newer scans start, see the Brazil read, and publish, so the slow scan's
    # keys are discarded instead of hiding the opening.
    detail = index_match.fact_steps()[1]
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.location_keys")
        conn.execute("DELETE FROM rolewatch_index.saved_facts WHERE step_digest=%s", (detail,))
    with store.db(control=True) as conn:
        slow = index_facts.location_keys_scan(conn)
    assert [row[0] for row in slow.rows] == [excluded_id]
    with store.db(control=True) as conn:
        store.save_posting_facts(detail, description_facts.read_key(excluded),
                                 PostingFacts(work_options=Fact(claims=[brazil])), conn=conn)
    for _ in range(2):
        with store.db(control=True) as conn:
            assert index_store.save_location_keys(conn, index_facts.location_keys_scan(conn), revision)
    with store.db(control=True) as conn:
        assert not index_store.save_location_keys(conn, slow, revision)
        assert index_match.unranked(conn, settings, []) == sorted([excluded_id, tagged_id, unknown_id])

@pytest.fixture
def match_search(boards, monkeypatch):
    store.migrate(provision_local=True)
    boards.rows[BOARD] = [listing(1), listing(2), listing(3)]
    crawl()
    monkeypatch.setattr(worker, "source_run", lambda *_args, **_kwargs: None)

    def query(*_):
        call = paid_usage.reserve_call("embedding", Decimal("0.002"))
        paid_usage.record_usage(call, input_tokens=10, estimated_dollars=Decimal("0.001"))
        return []

    monkeypatch.setattr(index_match, "query_vectors", query)
    monkeypatch.setattr(worker, "SCREENING_GRAPH",
                        SimpleNamespace(invoke=lambda *_args, **_kw: {"result": {"outcome": "strong"}}))
    profile = {"facts": [], "criteria": {"titles": ["Engineer"], "skills": ["Build pipelines"], "residence": "BR"}}

    def run(kind="live"):
        with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
            conn.execute("UPDATE profile SET data=%s", (Jsonb(profile),))
            run_id = store.enqueue_run(conn, kind)
        with store.db(control=True) as conn:
            claimed = screening_runs.claim_run(conn, uuid4())
        assert claimed["id"] == run_id
        worker.run_claimed(claimed)
        return run_id

    def screen():
        with store.db(control=True) as conn:
            tasks = screening_runs.claim_assessments(conn, uuid4())
        with store.bind_workspace(LOCAL_WORKSPACE_ID):
            for task in tasks:
                worker.assess(task, worker.SCREENING_GRAPH)
        return tasks

    return run, profile, screen


def test_backtest_ranks_strong_positives_without_triage_or_screening(match_search, monkeypatch):
    _, profile, _ = match_search
    original_query = index_match.query_vectors
    vector = [1.0, *([0.0] * (index_match.EMBEDDING_DIMENSIONS - 1))]

    def query(*args):
        original_query(*args)
        return [vector]

    def unexpected(*_args, **_kwargs):
        pytest.fail("The backtest must not triage or screen")

    monkeypatch.setattr(index_match, "query_vectors", query)
    monkeypatch.setattr(title_triage, "read_batch", unexpected)
    monkeypatch.setattr(worker, "SCREENING_GRAPH", SimpleNamespace(invoke=unexpected))
    with store.db(control=True) as conn:
        conn.execute("""INSERT INTO rolewatch_index.embeddings (text_digest,model,embedding)
            SELECT DISTINCT embedding_key,%s,%s::halfvec FROM rolewatch_index.posting_versions""",
            (index_match.embedding_model(), index_match.vector_text(vector)))
    postings = index_rows("""SELECT o.id,v.posting FROM rolewatch_index.openings o JOIN rolewatch_index.posting_versions v
                              ON (v.opening_id,v.version)=(o.id,o.current_version) ORDER BY o.id""")
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("UPDATE profile SET data=%s", (Jsonb(profile),))
        found = store.enqueue_run(conn, "live")
        applied, restored, weak = [store.ingest_posting(conn, row["posting"], profile, found)[0] for row in postings]
        store.record_status(conn, applied, "Submitted")
        conn.execute("""UPDATE jobs SET restore_override='{"restored_from":"screened"}' WHERE id=%s""", (restored,))
        conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"strong"}'
                        WHERE job_id=%s""", (weak,))
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (found,))
        labels = index_store.matching_labels(conn)
    assert labels["positive"] == {row["id"] for row in postings[:2]}

    # A read limits the restored positive to the US, and the location keys leave it out before ranking. It still
    # counts against recall, through the audit's check.
    us_only = Claim(value=WorkOption(mode="remote", hiring_area=["US"]), source="description", ref="description",
                    quote="US only")
    with store.db(control=True) as conn:
        store.save_posting_facts(index_match.fact_steps()[0], description_facts.read_key(postings[1]["posting"]),
                                 PostingFacts(work_options=Fact(claims=[us_only])), conn=conn)
    with store.db(control=True) as conn:
        index_store.save_location_keys(conn, settled_scan(conn), index_match.location_keys_revision())

    with store.bind_workspace(INDEX_WORKSPACE_ID):
        report = match_target.audit(LOCAL_WORKSPACE_ID, labels)
    assert postings[1]["id"] not in report["ranked_labels"]
    assert report["eligible_openings"] == [postings[0]["id"], postings[2]["id"]]
    score = match_target.score_audits([(str(LOCAL_WORKSPACE_ID), report)], {})
    assert score["strong_positives"] == score["positives_with_ranking"] == 2
    assert score["cuts"]["1000"]["recall"]["hits"] == 1
    assert [drop["opening_id"] for drop in score["positive_check_drops"]] == [postings[1]["id"]]

    monkeypatch.setattr(index_match, "query_vectors", unexpected)
    result = backtest({}, query_replies=None)
    assert result["ranking"] == {"query_recording_missing": 1}
    assert result["strong_positives"] == result["positives_checked"] == 2
    assert result["cuts"]["1000"]["recall"]["recall"] is None


def test_live_match_requeues_assessments_when_their_board_facts_change(match_search, monkeypatch):
    run, _, screen = match_search
    run()
    monkeypatch.setattr(index_version, "BOARD_FACTS_REVISION", "updated-reader")
    revised = PostingFacts(employer=Fact(claims=[Claim(value="Acme Inc.", source="board_field", ref="company", quote="Acme")]))
    monkeypatch.setattr(index_version, "board_facts", lambda *_: revised)
    index_store.activate_board_facts_reader()
    assert index_store.refresh_board_facts() == 3
    assert len(screen()) == 3
    assert index_rows("SELECT state,count(*) AS n FROM assessments GROUP BY state ORDER BY state") == [
        {"state": "queued", "n": 3}, {"state": "superseded", "n": 3},
    ]
    assert len(screen()) == 3
    assert index_rows("SELECT count(*) AS n FROM assessments WHERE state='complete'") == [{"n": 3}]


def test_live_match_screens_index_only_jobs_and_reuses_assessments(match_search, monkeypatch):
    run, profile, screen = match_search
    title_batches = []

    def unavailable(batch, _brief):
        title_batches.append(batch)
        raise TimeoutError

    monkeypatch.setattr(title_triage, "read_batch", unavailable)
    posting, = index_rows("""SELECT posting FROM rolewatch_index.posting_versions
                              WHERE posting->>'title'='Engineer 1'""")
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        board_run = store.enqueue_run(conn, "live")
        job_id, queued, _ = store.ingest_posting(conn, posting["posting"], profile, board_run)
        assert queued
        board = store.add_source(conn, "Acme", "greenhouse", BOARD)
        store.record_presence(conn, board["id"], [job_id])
        screening_runs.settle_run(conn, board_run, collected=True)
    run()
    assert index_rows("SELECT count(*) AS n FROM jobs") == [{"n": 3}]
    assert index_rows("""SELECT count(*) AS n FROM assessments WHERE input->'posting' ? 'index_board_version'
                         AND NOT input->'posting' ? 'board_facts'""") == [{"n": 2}]
    assert index_rows("SELECT job_id FROM index_job_openings JOIN jobs ON id=job_id WHERE title='Engineer 1'") == [
        {"job_id": job_id},
    ]
    assert len(screen()) == 3
    assert index_rows("SELECT DISTINCT state,result->>'outcome' AS outcome FROM assessments") == [
        {"state": "complete", "outcome": "strong"},
    ]
    run()
    with store.db(control=True) as conn:  # An old assessment naming a version the index dropped is never reused.
        conn.execute("""UPDATE assessments SET input=jsonb_set(input,'{posting,index_board_version}','"gone"')
                        WHERE input->'posting' ? 'index_board_version'""")
    profile["criteria"]["target_levels"] = ["senior"]
    run()
    assert index_rows("SELECT count(*) AS n FROM assessments") == [{"n": 3}]
    assert title_batches == [("Engineer 2", "Engineer 3")]

    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        store.record_status(conn, job_id, "Decided not to apply")
    profile["criteria"]["residence"] = "CA"
    run()
    assert index_rows("SELECT count(*) AS n FROM assessments") == [{"n": 5}]
    profile["facts"] = [{"kind": "skill", "text": "Built data pipelines"}]
    run()
    assert index_rows("SELECT count(*) AS n FROM assessments") == [{"n": 7}]
    assert index_rows("SELECT status FROM jobs WHERE id=%s", job_id) == [{"status": "Decided not to apply"}]
    assert index_rows("SELECT workspace_id,calls FROM rolewatch_control.provider_usage WHERE provider='embedding'") == [
        {"workspace_id": LOCAL_WORKSPACE_ID, "calls": 5},
    ]
    assert index_rows("SELECT * FROM rolewatch_control.daily_budgets") == []
    first, second = index_rows("SELECT id FROM rolewatch_index.openings ORDER BY id LIMIT 2")
    with store.db(control=True) as conn:
        assert index_store.merge_openings(conn, second["id"], first["id"], "model", {})
    assert index_rows(f"SELECT title FROM jobs j WHERE {ON_BOARD} ORDER BY title") == [
        {"title": "Engineer 1"}, {"title": "Engineer 2"}, {"title": "Engineer 3"},
    ]


def test_a_search_holds_only_the_openings_of_the_batch_it_saves(match_search, monkeypatch):
    run, _, _ = match_search
    monkeypatch.setattr(index_cascade, "SAVE_BATCH_SIZE", 1)
    original, locked = store.ingest_posting, []

    def ingest(conn, posting, *args, opening_id, **kwargs):
        # A crawl write to every other matched opening goes through while this batch saves.
        with psycopg.connect(store.database_url(), autocommit=True) as other:
            locked.append(len(other.execute("""SELECT id FROM rolewatch_index.openings WHERE id<>%s
                                               FOR UPDATE NOWAIT""", (opening_id,)).fetchall()))
        return original(conn, posting, *args, opening_id=opening_id, **kwargs)

    monkeypatch.setattr(store, "ingest_posting", ingest)
    run()
    assert locked == [2, 2, 2]


def read_in_run(conn, posting, profile, run_id, watched=True):
    """Save a posting in a run as a watched board's read would, or as an earlier index batch of the run would."""
    job_id = store.ingest_posting(conn, posting, profile, run_id)[0]
    if watched:
        store.record_presence(conn, store.add_source(conn, "Acme", "greenhouse", BOARD)["id"], [job_id])
    return job_id


@pytest.mark.parametrize("watched", [True, False])
def test_a_watched_refresh_keeps_its_newer_text_when_the_same_run_matches_the_opening(match_search, monkeypatch, watched):
    run, profile, _ = match_search
    posting, = index_rows("SELECT posting FROM rolewatch_index.posting_versions WHERE posting->>'title'='Engineer 1'")
    newer = {**posting["posting"], "description": "Read from the watched board after the last crawl."}

    def refresh(claimed, **_):
        with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
            read_in_run(conn, newer, profile, claimed["id"], watched)

    monkeypatch.setattr(worker, "source_run", refresh)
    with store.db(control=True) as conn:  # A merged-in replacement requisition the board posting doesn't name.
        conn.execute("""UPDATE rolewatch_index.openings SET identity_keys=identity_keys || 'ats:replacement'::text
                        WHERE title='Engineer 1'""")
    run()
    assert index_rows("""SELECT j.posting->>'description' AS description, x.opening_id IS NOT NULL AS linked
                         FROM jobs j LEFT JOIN index_job_openings x ON x.job_id=j.id
                         WHERE j.title='Engineer 1'""") == [{
        # Text a resumed run saved from the index earlier is refreshed from the index's current version.
        "description": newer["description"] if watched else posting["posting"]["description"], "linked": True}]
    # The link still saves the opening's aliases, so later reposts resolve to this job.
    assert index_rows("""SELECT o.identity_keys <@ j.identity_keys AS kept FROM jobs j
                         JOIN index_job_openings x ON x.job_id=j.id JOIN rolewatch_index.openings o ON o.id=x.opening_id
                         WHERE j.title='Engineer 1'""") == [{"kept": True}]


def test_a_watched_refresh_keeps_no_opening_a_split_took_from_it(match_search, monkeypatch):
    run, profile, _ = match_search
    monkeypatch.setenv("INDEX_TITLE_TRIAGE", "0")
    posting, = index_rows("SELECT posting FROM rolewatch_index.posting_versions WHERE posting->>'title'='Engineer 1'")
    split, = index_rows("SELECT id, identity_keys FROM rolewatch_index.openings WHERE title='Engineer 2'")

    def refresh(claimed, **_):  # The board's job still holds an alias of the opening a reversed merge split off.
        with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
            store.remember_identities(conn, read_in_run(conn, posting["posting"], profile, claimed["id"]),
                                      split["identity_keys"])

    monkeypatch.setattr(worker, "source_run", refresh)
    run()
    assert index_rows("""SELECT j.title FROM index_job_openings x JOIN jobs j ON j.id=x.job_id
                         WHERE x.opening_id=%s""", split["id"]) == [{"title": "Engineer 2"}]


def test_live_index_timeout_settles_the_run_partial(match_search, monkeypatch):
    run, _, _ = match_search

    def timeout(*_):
        raise TimeoutError

    monkeypatch.setattr(index_match, "query_vectors", timeout)
    run_id = run()
    assert index_rows("SELECT state FROM runs WHERE id=%s", run_id) == [{"state": "partial"}]
    assert index_rows("SELECT state FROM run_steps WHERE run_id=%s AND step_id='index_match'", run_id) == [
        {"state": "error"},
    ]



@pytest.mark.parametrize("newer_representative", [False, True])
def test_live_match_resolves_reversed_openings_as_separate_jobs(match_search, monkeypatch, newer_representative):
    run, _, _ = match_search
    monkeypatch.setenv("INDEX_TITLE_TRIAGE", "0")
    older, newer, _ = [row["id"] for row in index_rows("SELECT id FROM rolewatch_index.openings ORDER BY id")]
    bridge = index_posting(4, url=ACME_JOB + "1", application_url=ACME_JOB + "2")
    with store.db(control=True) as conn:
        assert list_posting(conn, BOARD, bridge) == older
        if newer_representative:
            conn.execute("""UPDATE rolewatch_index.openings SET current_version=(
                SELECT version FROM rolewatch_index.posting_versions WHERE opening_id=%s AND posting->>'url'=%s
            ) WHERE id=%s""", (older, ACME_JOB + "2", older))
    run()
    prior, = index_rows("SELECT job_id FROM index_job_openings WHERE opening_id=%s", older)
    with store.db(control=True) as conn:
        assert index_store.unmerge_opening(conn, newer)
    run()
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        links = {row["opening_id"]: row["job_id"] for row in conn.execute(
            "SELECT opening_id,job_id FROM index_job_openings WHERE opening_id=ANY(%s)", ([older, newer],))}
        assert links[older] != links[newer]
        owned = newer if newer_representative else older
        assert links[owned] == prior["job_id"]
        store.record_status(conn, links[owned], "Submitted")
        assert index_store.decided_openings(conn) == [owned]



def posting_status(job_id):
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        return conn.execute(f"SELECT {api.POSTING_STATUS} AS status, {ON_BOARD} AS open FROM jobs j WHERE id=%s",
                            (job_id,)).fetchone()


def test_an_application_found_in_the_index_closes_when_its_opening_closes(match_search, boards):
    run, _, _ = match_search
    run()
    job, = index_rows("SELECT id FROM jobs WHERE title='Engineer 1'")
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        store.record_status(conn, job["id"], "Submitted")
    assert posting_status(job["id"]) == {"status": None, "open": True}
    boards.rows[BOARD] = [listing(2), listing(3)]
    crawl(12)
    assert posting_status(job["id"]) == {"status": "Closed", "open": False}


WORKDAY_REPOST = "https://acme.wd1.myworkdayjobs.com/en-US/Careers/job/Remote/Engineer_JR26-51933"


def test_hand_over_links_discovery_jobs_and_applications_to_their_openings_and_drops_untracked_sightings(match_search, capsys):
    from rolewatch import pilot
    from tests.search_fixtures import POSTING

    _, profile, _ = match_search
    first, second, third = index_rows("""SELECT opening_id, posting FROM rolewatch_index.posting_versions
                                             WHERE posting->>'title' LIKE 'Engineer %%' ORDER BY posting->>'title'""")
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        found = store.enqueue_run(conn, "live")
        # An application no source sights any more still gets the index's verdict on its opening.
        applied = store.ingest_posting(conn, first["posting"], profile, found)[0]
        conn.execute("UPDATE jobs SET status='Submitted' WHERE id=%s", (applied,))
        # Discovery history alone knew the application's replacement requisition on the same board.
        board, _ = ats_lead(first["posting"]["url"])
        conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state,job_id)
                        VALUES (%s,'https://example.test/repost','Engineer 1','','',%s,'99','verified',%s)""",
                     (found, Jsonb(board), applied))
        # A Workday lead's requisition is the routing ID; its URL keeps the dashed requisition exact.
        conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state,job_id)
                        VALUES (%s,%s,'Engineer 1','','',%s,'jr26','verified',%s)""",
                     (found, WORKDAY_REPOST, Jsonb(ats_lead(WORKDAY_REPOST)[0]), applied))
        # A copy merged into the application after its discovery round keeps that round's leads.
        merged = store.ingest_posting(conn, third["posting"], profile, found)[0]
        conn.execute("UPDATE jobs SET duplicate_of=%s WHERE id=%s", (applied, merged))
        conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state,job_id)
                        VALUES (%s,'https://example.test/merged','Engineer 1','','',%s,'98','known',%s)""",
                     (found, Jsonb(board), merged))
        # A web page that links Engineer 2's application shares that opening's identity keys, not its posting key.
        web = {**second["posting"], "key": "web:acme-engineer-2", "url": "https://acme.example/careers/engineer-2",
               "application_url": second["posting"]["url"]}
        copied = store.ingest_posting(conn, web, profile, found)[0]
        gone = store.ingest_posting(conn, POSTING, profile, found)[0]
        store.record_presence(conn, "web", [copied, gone])
        store.record_presence(conn, "old-page", [gone])
        store.record_absences(conn, "old-page")
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (found,))

    pilot.hand_over_postings(apply=False)
    assert "Nothing changed" in capsys.readouterr().out
    assert [posting_status(job)["open"] for job in (copied, gone)] == [True, True]
    assert index_rows("SELECT count(*) AS n FROM index_job_openings") == [{"n": 0}]
    pilot.hand_over_postings(apply=True)
    assert [posting_status(job)["open"] for job in (applied, copied, gone)] == [True, True, False]
    assert sorted(row["job_id"] for row in index_rows("SELECT job_id FROM index_job_openings")) == sorted(
        [applied, copied])
    # A retired source's last check no longer says the page is there; one that found it gone stands.
    assert index_rows("SELECT source_id,on_board,last_check_present FROM job_sources ORDER BY source_id,job_id") == [
        {"source_id": "old-page", "on_board": False, "last_check_present": False},
        {"source_id": "web", "on_board": False, "last_check_present": None},
        {"source_id": "web", "on_board": False, "last_check_present": None}]
    replacements = [ats_identity_key(posting_key(board["kind"], board["url"], req)) for req in ("99", "98")]
    replacements.append(url_identity_key(WORKDAY_REPOST))
    assert index_rows("SELECT %s::text[] <@ identity_keys AS kept FROM jobs WHERE id=%s", replacements, applied) == [
        {"kept": True}]


def test_hand_over_drops_the_stale_sighting_of_a_job_a_run_already_linked(match_search):
    from rolewatch import pilot

    _, profile, _ = match_search
    version, = index_rows("SELECT opening_id, posting FROM rolewatch_index.posting_versions WHERE posting->>'title'='Engineer 3'")
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        found = store.enqueue_run(conn, "live")
        job = store.ingest_posting(conn, version["posting"], profile, found)[0]
        conn.execute("INSERT INTO index_job_openings(job_id,opening_id) VALUES (%s,%s)", (job, version["opening_id"]))
        store.record_presence(conn, "web", [job])
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.openings SET state='closed' WHERE id=%s", (version["opening_id"],))
    assert posting_status(job)["open"]
    pilot.hand_over_postings(apply=True)
    # The crawl's verdict now stands, and the run's link is kept.
    assert not posting_status(job)["open"]
    assert index_rows("SELECT job_id FROM index_job_openings") == [{"job_id": job}]


def test_a_resumed_run_keeps_its_committed_index_match(match_search, monkeypatch):
    _, profile, _ = match_search
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("UPDATE profile SET data=%s", (Jsonb(profile),))
        run_id = store.enqueue_run(conn, "live")
        screening_runs.save_run_step(conn, run_id, "index_match", "Index matching")
    monkeypatch.setattr(index_cascade, "live_run", matching := Mock())
    with store.db(control=True) as conn:
        claimed = screening_runs.claim_run(conn, uuid4())
    assert claimed["id"] == run_id
    worker.run_claimed(claimed)
    assert not matching.called
    assert index_rows("SELECT state FROM runs WHERE id=%s", run_id) == [{"state": "complete"}]


def test_live_index_triage_retries_after_the_limit_and_reuses_saved_decisions(match_search, monkeypatch):
    from rolewatch import graph

    run, profile, _ = match_search
    reply = Mock(return_value={"raw": None, "parsed": {"excluded": [0, 1, 2]}})
    monkeypatch.setattr(graph, "structured_model", lambda *_args, **_kwargs: SimpleNamespace(invoke=reply))

    limit = paid_usage.PaidUsageLimit("Daily model limit", SLOT.date(), reason="account_screening")
    with monkeypatch.context() as capped:
        capped.setattr(screening_runs, "reserve_screening_call", Mock(side_effect=limit))
        run_id = run()
    assert index_rows("SELECT state FROM runs WHERE id=%s", run_id) == [{"state": "partial"}]
    assert index_rows("SELECT state,category FROM run_steps WHERE run_id=%s AND step_id='index_match'", run_id) == [
        {"state": "partial", "category": "account_screening"},
    ]
    reply.assert_not_called()

    run()
    run()
    assert reply.call_count == 1
    assert index_rows("SELECT used FROM screening_usage") == [{"used": 1}]
    assert index_rows("SELECT count(*) AS n FROM jobs") == [{"n": 0}]

    profile["criteria"]["skills"] = ["Build streaming pipelines"]
    run()
    assert reply.call_count == 2
    assert index_rows("SELECT used FROM screening_usage") == [{"used": 2}]
