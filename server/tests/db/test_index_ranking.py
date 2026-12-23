import json
import threading
from array import array
from base64 import b64encode
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import psycopg
import pytest
from fastapi.testclient import TestClient
from openai import OpenAIError

from rolewatch import (api, index_crawl, index_facts, index_match, index_store, index_version, index_work, job_store,
                       migrations, paid_usage, store)
from rolewatch.config import INDEX_WORKSPACE_ID, LOCAL_WORKSPACE_ID
from rolewatch.eligibility import Settings, search_keys
from rolewatch.evals.targets import index_match as match_target
from rolewatch.index_match import ensure_search_indexes
from rolewatch.posting_facts import Claim, Fact, PostingFacts, WorkOption
from tests.search_fixtures import new_workspace
from tests.index_fixtures import BOARD, SLOT, crawl, index_rows, listing, openings, ranked_scores


def test_query_embedding_reuses_only_the_same_workspace_brief(workspace_database, monkeypatch):
    embed = Mock(side_effect=[([[1, 0]], 0), ([[0, 1]], 0), ([[-1, 0]], 0)])
    monkeypatch.setattr(index_match, "embed", embed)
    brief = {"titles": ["Data engineer"], "skills": ["Python"], "residence": "BR"}
    assert index_match.query_vectors(brief) == [[1, 0]]
    assert index_match.query_vectors({**brief, "residence": "PT"}) == [[1, 0]]
    assert index_match.query_vectors({**brief, "skills": ["SQL"]}) == [[0, 1]]
    with store.bind_workspace(new_workspace("user_query_embedding")):
        assert index_match.query_vectors(brief) == [[-1, 0]]
    assert index_match.query_vectors(brief) == [[1, 0]]
    assert embed.call_count == 3


@pytest.mark.parametrize("focus_cut", [False, True])
def test_preview_reserves_screening_slots_for_focus_without_duplicate_openings(boards, monkeypatch, focus_cut):
    boards.rows[BOARD] = [listing(number) for number in range(1, 15)]
    crawl()
    embed = Mock(return_value=([[1, 0], [0, 1]], 0))
    monkeypatch.setattr(index_match, "embed", embed)
    with store.db(control=True) as conn:
        conn.execute("""
            INSERT INTO rolewatch_index.embeddings (text_digest,model,embedding)
            SELECT v.embedding_key,%s,CASE WHEN o.id <= 12 THEN '[1,0]' ELSE '[0,1]' END::halfvec
            FROM rolewatch_index.openings o
            JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
        """, (index_match.embedding_model(),))

    if focus_cut:
        original = index_match.ordered_candidates

        def rank(conn, vectors, settings, excluded):
            ranked = original(conn, vectors, settings, excluded)
            if vectors == [[0, 1]]:
                yield next(ranked)
                raise index_match.RankingCut
            yield from ranked

        monkeypatch.setattr(index_match, "ordered_candidates", rank)
    matches = index_match.match(None, {"titles": ["Software Engineer"], "skills": ["Rust"]},
                                Settings(), limit=14, queue_fact_reads=False, focus_slots=(9, 3))

    expected = [*range(1, 10), 13, 10, 11, 12, 14] if focus_cut else [*range(1, 10), 13, 14, 10, 11, 12]
    assert [row["id"] for row in matches.postings] == expected
    assert matches.ranking_cut is focus_cut
    embed.assert_called_once_with(["Software Engineer", "Software Engineer\nRust"], step=index_match.QUERY_STEP)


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
        vectors = index_match.query_vectors(brief)
    with store.db(control=True) as conn:
        assert ranked_scores(conn, vectors, Settings()) == [(opening["id"], 1.0)]

    boards.rows[BOARD] = [listing(1, metadata=[{"name": "Employment type", "value": "Part-time"}])]
    crawl(12)
    index_crawl.embed_tick()
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.posting_versions") == [{"n": 2}]
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.embeddings") == [{"n": 1}]
    assert index_rows("""SELECT v.facts AS board_facts FROM rolewatch_index.openings o
                         JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id""")[0]["board_facts"][
        "employment_types"]["claims"][0]["value"] == "part-time"

    boards.rows[BOARD] = [listing(1, content="Build streaming pipelines.")]
    crawl(24)
    crawl(36)
    index_crawl.embed_tick()
    with store.db(control=True) as conn:
        assert ranked_scores(conn, vectors, Settings()) == [(opening["id"], 0.0)]
    assert embedded.count("Engineer 1\nBuild data pipelines.") == 1
    assert embedded.count("Engineer 1\nBuild streaming pipelines.") == 1
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.embeddings") == [{"n": 2}]

    opening_id = opening["id"]
    with store.db(control=True) as conn:
        row, saved, _ = next(index_work.match_facts(conn, [opening_id], index_match.fact_steps()))
        ref = conn.execute("""SELECT encode(v.version,'hex') AS index_board_version,p.posting_key AS key
                              FROM rolewatch_index.posting_presence p JOIN rolewatch_index.posting_versions v ON v.id=p.version_id
                              WHERE p.opening_id=%s""", (opening_id,)).fetchone()
    old_revision = index_version.BOARD_FACTS_REVISION
    monkeypatch.setattr(index_version, "BOARD_FACTS_REVISION", "updated-reader")
    replacement = PostingFacts(employer=Fact(claims=[Claim(value="Acme Inc.", source="board_field",
                                                            ref="company", quote="Acme")]))
    reader = Mock(return_value=replacement)
    monkeypatch.setattr(index_version, "board_facts", reader)
    reads_before = list(boards.reads)
    migrations.migrate(provision_local=True)
    monkeypatch.setattr(api, "local_workspace_id", lambda: LOCAL_WORKSPACE_ID)
    with TestClient(api.app):
        reader.assert_not_called()
    with store.db(control=True) as conn:
        # Until the refresh reaches a version, its saved facts stay in use.
        assert next(index_work.match_facts(conn, [opening_id], index_match.fact_steps()))[1] == saved
        reader.assert_not_called()
        matched = index_work.match_postings(conn, [(opening_id, row["version_id"])])[0]["posting"]
        assert matched[index_version.INDEX_BOARD_VERSION] == ref[index_version.INDEX_BOARD_VERSION]
        assert PostingFacts.model_validate(matched["board_facts"]) == saved
        assert PostingFacts.model_validate(job_store.with_board_facts(ref, conn=conn)["board_facts"]) == saved
        # A missing snapshot can borrow current fields but cannot cache them against an old version.
        for missing in (None, "0" * 64):
            fallback = job_store.with_board_facts({**ref, index_version.INDEX_BOARD_VERSION: missing}, conn=conn)
            assert PostingFacts.model_validate(fallback["board_facts"]) == saved
            assert fallback[index_version.INDEX_BOARD_VERSION] is None
        conn.rollback()
    with monkeypatch.context() as older_worker:
        older_worker.setattr(index_version, "BOARD_FACTS_REVISION", old_revision)
        assert index_store.refresh_board_facts() == (0, 0)
    reader.reset_mock()
    assert index_store.refresh_board_facts() == (3, 3)
    assert boards.reads == reads_before and reader.call_count == 3
    with store.db(control=True) as conn:
        newer, board, _ = next(index_work.match_facts(conn, [opening_id], index_match.fact_steps()))
        assert newer["version_id"] == row["version_id"] and board == replacement
        assert job_store.with_board_facts(ref, conn=conn)["board_facts"]["employer"]["state"] == "stated"
        # One whose key the board no longer lists reads its version alone.
        unlisted = {**ref, "key": "greenhouse:fixture:unlisted"}
        assert PostingFacts.model_validate(job_store.with_board_facts(unlisted, conn=conn)["board_facts"]) == replacement
    collect_posts = index_crawl.collect
    monkeypatch.setattr(index_crawl, "collect",
                        lambda source: [{**posting, "workplace": "onsite"} for posting in collect_posts(source)])
    boards.rows[BOARD] = [listing(1, content="Build streaming pipelines.", updated_at="2026-12-04T00:00:00Z")]
    crawl(48)
    crawl(60)
    assert reader.call_count == 3
    with store.db(control=True) as conn:
        newer, board, _ = next(index_work.match_facts(conn, [opening_id], index_match.fact_steps()))
        assert newer["version_id"] == row["version_id"] and board == replacement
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
    queued = "SELECT 1 FROM rolewatch_index.opening_work WHERE job='embeddings'"
    assert index_rows(queued)
    assert index_rows("SELECT state FROM rolewatch_index.crawl_runs") == [{"state": "complete"}]

    fail = False
    crawl(12)
    index_crawl.embed_tick()
    assert sorted(embedded) == ["Engineer 1\nBuild data pipelines.", "Engineer 2\nBuild data pipelines."]
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.embeddings") == [{"n": 2}]
    assert not index_rows(queued)


def test_crawls_share_the_daily_background_ceiling_and_pick_up_older_open_postings(boards, monkeypatch):
    boards.rows[BOARD] = [listing(1), listing(2), listing(3)]
    crawl()
    boards.rows[BOARD].pop()
    monkeypatch.setattr(index_crawl, "model_configured", lambda: True)
    monkeypatch.setattr(index_match, "EMBEDDING_BATCH", 1)
    monkeypatch.setenv("INFERENCE_DAILY_USD", "0.0000013334")  # Index work may spend $0.000001: one embedding a day.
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


def test_ranking_yields_the_exact_order(boards, operator_url, monkeypatch):
    boards.rows[BOARD] = [listing(number) for number in range(1, 121)]
    crawl()
    model = index_match.embedding_model()
    with store.db(control=True) as conn:
        conn.execute("""INSERT INTO rolewatch_index.embeddings (text_digest,model,embedding)
                        SELECT v.embedding_key,%s,ARRAY[cos(o.id),sin(o.id)]::halfvec
                        FROM rolewatch_index.openings o
                        JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id""",
                     (model,))
    # The embeddings are there, so this pass only gives the open postings their codes. It never waits for a crawl's save.
    with store.db(control=True) as conn:
        conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
        conn.execute("UPDATE rolewatch_index.openings SET state='closed' WHERE id=(SELECT max(id) FROM rolewatch_index.openings)")
        assert index_match.embed_openings(lambda: None) == 0
    uncoded = "SELECT count(*) AS n FROM rolewatch_index.open_postings WHERE code IS NULL"
    assert index_rows(uncoded) == [{"n": 0}]
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.openings SET state='closed'")
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.openings SET state='open'")
    assert index_rows(uncoded) == [{"n": 0}]  # A posting shown again has its embedding already.
    with store.db(control=True) as conn:
        conn.execute("CREATE INDEX openings_role_places ON rolewatch_index.openings (city_keys)")
    assert sorted(ensure_search_indexes()) == sorted(index_match.search_indexes())
    assert ensure_search_indexes() == []
    # The retired index is gone, and a posting naming hundreds of stores still fits the dedup indexes.
    with store.db(control=True) as conn:
        conn.execute("""UPDATE rolewatch_index.openings SET employer_key='acme',role_key='advisor',
                        city_keys=ARRAY(SELECT 'store-town-number-' || n || '/fr/idf' FROM generate_series(1,400) n)
                        WHERE id=(SELECT min(id) FROM rolewatch_index.openings)""")
        assert conn.execute("SELECT to_regclass('rolewatch_index.openings_role_places') AS old").fetchone()["old"] is None
    vectors = [[1, 0], [0, 1]]
    with store.db(control=True) as conn:
        exact = [(row["id"], row["score"]) for row in conn.execute("""
            SELECT o.id,1-least(e.embedding <=> '[1,0]',e.embedding <=> '[0,1]') AS score
            FROM rolewatch_index.openings o
            JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
            JOIN rolewatch_index.embeddings e ON e.text_digest=v.embedding_key ORDER BY score DESC,o.id""")]
        # Reading the whole pool takes more pages and keeps the same order.
        with monkeypatch.context() as paged:
            paged.setattr(index_match, "FIRST_DEPTH", 20)
            assert ranked_scores(conn, vectors, Settings()) == exact
        # With fewer finalists than postings, the codes pick ones on the search's side.
        with monkeypatch.context() as few:
            few.setattr(index_match, "FIRST_DEPTH", 20)
            few.setattr(index_match, "FINALISTS_PER_PLACE", 1)
            assert all(score > 0 for _, score in ranked_scores(conn, vectors, Settings(), limit=20))
    # A five-job preview ranks once: every page compares the whole index again.
    with monkeypatch.context() as preview:
        bounded = Mock(wraps=index_match.bounded)
        preview.setattr(index_match, "bounded", bounded)
        preview.setattr(index_match, "query_vectors", lambda _: vectors)
        matches = index_match.match(None, {}, Settings(), limit=5).postings
        assert [row["id"] for row in matches] == [opening for opening, _ in exact[:5]]
        assert [call.args[2].get("depth") or call.args[2]["finalists"] for call in bounded.call_args_list if {"depth", "finalists"} & call.args[2].keys()] == [index_match.FIRST_DEPTH * index_match.FINALISTS_PER_PLACE]
    with store.db(control=True) as conn:
        # Openings whose facts confirm the search rank as if CONFIRMED_BOOST closer, merged into the same order.
        confirmed = {opening for opening, _ in exact[::3]}
        conn.execute("""WITH list AS (INSERT INTO rolewatch_index.location_key_lists (id,confirmed)
                                      VALUES (gen_random_uuid(),%s) RETURNING id)
                        INSERT INTO rolewatch_index.location_keys (opening_id,version_id,reads_saved,list_id,snapshot_xmin)
                        SELECT o.id,o.current_version_id,'{}',(SELECT id FROM list),'0' FROM rolewatch_index.openings o
                        JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
                        WHERE o.id=ANY(%s)""",
                     (search_keys(Settings()), list(confirmed)))
        boosted = sorted(((opening, score + index_match.CONFIRMED_BOOST * (opening in confirmed))
                          for opening, score in exact), key=lambda row: (-row[1], row[0]))
        assert ranked_scores(conn, vectors, Settings(), limit=10) == boosted[:10]
        assert ranked_scores(conn, vectors, Settings()) == boosted
    with psycopg.connect(operator_url()) as conn:
        conn.execute("UPDATE pg_index SET indisvalid=false WHERE indexrelid=%s::regclass",
                     ("rolewatch_index.openings_role",))
    assert ensure_search_indexes() == ["openings_role"]


def test_stale_key_lookup_starts_from_the_new_reads(disposable_database):
    with store.db(control=True) as conn:
        steps = list(index_match.fact_steps())

        def plan(horizon):
            return str(conn.execute("EXPLAIN " + index_work.STALE_KEY_OPENINGS,
                                    {"steps": [bytes.fromhex(step) for step in steps], "horizon": horizon}).fetchall())

        conn.execute("ALTER TABLE rolewatch_index.posting_versions DROP CONSTRAINT posting_versions_opening_id_fkey,"
                     "DROP CONSTRAINT posting_versions_source_id_fkey")
        conn.execute("""INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts,saved_xid)
                        SELECT decode(%s,'hex'),decode(md5(n::text),'hex'),'{}',n::text::xid8
                        FROM generate_series(1,50000) n""", (steps[0],))
        conn.execute("""INSERT INTO rolewatch_index.posting_versions (id,opening_id,source_id,version,embedding_key,read_digest,
                                                                      posting,facts,location_digest)
                        SELECT n,n,0,md5(n::text)::bytea,'','','','',decode(md5(n::text),'hex')
                        FROM generate_series(1,50000) n""")
        conn.execute("""INSERT INTO rolewatch_index.location_keys (opening_id,version_id,reads_saved,list_id,snapshot_xmin)
                        SELECT n,n,'{}',gen_random_uuid(),'0' FROM generate_series(1,50000) n""")
        conn.execute("ANALYZE rolewatch_index.saved_facts,rolewatch_index.posting_versions,"
                     "rolewatch_index.location_keys")
        # After a complete scan, only the newest reads need a lookup against the keys.
        assert "saved_facts_saved_xid" in plan("49990")


def test_a_match_past_its_deadline_screens_the_candidates_it_found(boards, monkeypatch, caplog):
    text = "Applicants must live in the United States."
    boards.rows[BOARD] = [listing(1), listing(2, content=text), listing(3)]
    crawl()
    first, second, _ = index_rows("SELECT opening_id AS id,encode(location_digest,'hex') AS location_digest "
                                  "FROM rolewatch_index.posting_versions ORDER BY 1")
    in_us = Claim(value=WorkOption(mode="remote", hiring_area=["US"]), source="description", ref="description", quote=text)
    with store.db(control=True) as conn:
        store.save_posting_facts(index_match.fact_steps()[0], second["location_digest"],
                                 PostingFacts(work_options=Fact(claims=[in_us])), conn=conn)
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    monkeypatch.setattr(index_match, "MATCH_SECONDS", 1)
    # The check drops the second opening, so the match needs another page. That one outlasts the deadline: its statement
    # is cancelled, and the match returns the candidate from the first.
    monkeypatch.setattr(index_match, "FIRST_DEPTH", 2)
    monkeypatch.setattr(index_match, "MATCH_CANDIDATES", 2)
    monkeypatch.setattr(index_match, "RANKED", index_match.RANKED.replace(
        "WHERE", "WHERE (cardinality(%(excluded)s::bigint[]) = 0 OR pg_sleep(30) IS NOT NULL) AND"))
    caplog.clear()
    settings = Settings(work_arrangements=["remote"], residence="BR")
    started = datetime.now()
    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        matches = index_match.match(LOCAL_WORKSPACE_ID, {}, settings)
    assert [row["id"] for row in matches.postings] == [first["id"]]
    assert matches.ranking_cut
    assert datetime.now() - started < timedelta(seconds=10)
    cut, = [record for record in caplog.records if record.message == "index_match_cut"]
    assert (cut.candidates, cut.workspace_id) == (1, str(LOCAL_WORKSPACE_ID))


def test_location_keys_catch_up_on_every_selection_before_the_slow_steps(boards, monkeypatch):
    boards.rows[BOARD] = [listing(1), listing(2), listing(3)]
    crawl()
    step = index_match.fact_steps()[0]
    with store.db(control=True) as conn:
        for row in conn.execute("SELECT encode(location_digest,'hex') AS location_digest "
                                "FROM rolewatch_index.posting_versions").fetchall():
            store.save_posting_facts(step, row["location_digest"], PostingFacts(), conn=conn)

    def refused(**_):
        # The code check and the paid reads can run for an hour or be cut short by a deploy, so the keys are already
        # current.
        assert index_rows("SELECT count(*) AS n FROM rolewatch_index.location_keys") == [{"n": 3}]
        raise RuntimeError("The code check failed")

    monkeypatch.setattr(index_facts, "settle_locations", refused)
    monkeypatch.setattr(index_facts, "KEYS_PER_SCAN", 1)
    # A selection publishes every key due, one scan page after another, before those steps.
    with pytest.raises(RuntimeError, match="code check failed"):
        index_facts.poll_index_facts(select=True)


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
    assert "failures" not in result["quality"]
    assert result["quality"]["engine_gates"]["dense_per_title"] == {
        "gain_at_1000": 0, "no_loss_at_300": True, "passed": False,
    }
    item, = result["items"]
    assert item["after_check"] == {"pool_size": 1, "positives": 1, "excluded_by_rule": {"residence": 1},
                                   "excluded_positives": {"1": "residence"}}
    for engine in match_target.ENGINES:
        assert item["engines"][engine]["positive_ranks"] == {"1": None, "2": 1}
        assert item["engines"][engine]["depths"]["1000"]["recall"] == .5
