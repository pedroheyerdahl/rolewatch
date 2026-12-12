from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import ANY, Mock
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from rolewatch import (
    api, description_facts, index_cascade, index_match, index_store, index_version, paid_usage,
    screening_runs, store, worker,
)
from rolewatch.ai_steps import digests
from rolewatch.boards.facts import board_facts
from rolewatch.boards import ats_identity_key, ats_lead, posting_key, url_identity_key
from rolewatch.config import INDEX_WORKSPACE_ID, LOCAL_WORKSPACE_ID
from rolewatch.eligibility import Settings, check
from rolewatch.evals.targets import index_match as match_target
from rolewatch.evals.targets.index_match import backtest
from rolewatch.posting_facts import ApplicationRequirement, Claim, Fact, PostingFacts, WorkOption
from rolewatch.queues import ON_BOARD
from rolewatch import index_facts, read_reuse, title_triage
from tests.index_fixtures import (
    ACME_JOB, BOARD, SLOT, crawl, index_posting, index_rows, list_posting, listing,
)


def settled_scan(conn):
    """A facts scan whose horizon is past every read saved so far. Another test's open transaction can hold the real
    horizon back, which keeps keys stale and the opening in the pool."""
    keys = index_facts.location_keys_scan(conn)
    return keys._replace(horizon=conn.execute("SELECT pg_current_xact_id() AS xid").fetchone()["xid"])


def test_match_uses_authorization_from_before_the_detail_schema_changed(boards, monkeypatch):
    previous_detail = "a1b4ac71257ce4aa9267f99a44bc65b4406306d7e91352d3662bdd5c62682450"
    assert index_match.location_keys_revision() == "9d86b2ab0e818952e817bdeb3165fcaaf71b317ff6a01ad1268a73a695c19fc1"
    description = "You must be authorized to work in the United States."
    posting = index_posting(1, description=description, raw={"location": {"name": "Remote"}})
    requirement = Claim(value=ApplicationRequirement(kind="work_authorization", country="US"),
                        source="description", ref="description", quote=description)
    old_facts = PostingFacts(application_requirements=Fact(claims=[requirement])).model_dump(mode="json")
    old_facts["mandatory_duties"] = {"claims": []}
    previous_reply = "432f52e38c98f6b0d57f36419efca2231988ed1f81368ef248fbe08b8a431314"
    reply = {
        "application_requirements": [{"kind": "work_authorization", "country": "United States", "cadence": None,
                                      "quote": {"$at": [0, len(description)]}}],
        "employment": {"employment_types": [], "local_payroll_only": None},
        "pay": [], "employer_hq_country": None, "role_level": None, "primary_work": [],
    }
    location, _ = index_match.fact_steps()
    key = description_facts.read_key(posting)
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    with store.db(control=True) as conn:
        list_posting(conn, BOARD, posting)
        conn.execute("""INSERT INTO rolewatch_index.saved_facts (step_digest, read_digest, facts, reading_digest, reading)
                        VALUES (%s, %s, %s, %s, %s)""", (previous_detail, key, Jsonb(old_facts), previous_reply, Jsonb(reply)))
        store.save_posting_facts(location, key, description_facts.silent_location_facts(), conn=conn)
    # A saved authorization conflict keeps the opening out of the ranked cut even before any location keys exist.
    settings = Settings(residence="BR", work_arrangements=["remote"])
    assert index_match.match(None, {}, settings) == []

    # A grounding-only revision can reapply the rules to the full historical reply without buying a model read.
    monkeypatch.setattr(description_facts, "LEVEL_WORDS", description_facts.LEVEL_WORDS | {"entry": r"\bjunior\b"})
    current = index_match.fact_steps()[1]
    assert current != previous_detail
    step = description_facts.STEP
    assert read_reuse.carry_posting(step, key, posting).application_requirements.claims == [requirement]
    with store.db(control=True) as conn:
        row = conn.execute("SELECT reading FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                           (current, key)).fetchone()
        assert row["reading"] == {name: value for name, value in reply.items() if name != "primary_work"}
    assert index_match.match(None, {}, settings) == []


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
        conn.execute("INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts) VALUES (%s,%s,%s)",
                     (digests([step])[step], description_facts.read_key(excluded),
                      Jsonb(PostingFacts(work_options=Fact(claims=[quoted])).model_dump(mode="json"))))

    def without_embeddings(conn):
        order = index_match.ordered_candidates(conn, (), settings, index_match.MATCH_CANDIDATES)
        return [opening for opening, _ in order]

    monkeypatch.setattr(index_match, "MATCH_PAGE", 1)
    monkeypatch.setattr(index_match, "MATCH_CANDIDATES", 2, raising=False)
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        assert [row["id"] for row in index_match.match(LOCAL_WORKSPACE_ID, {}, settings)] == [tagged_id, unknown_id]
    # The openings the match checked without a location read go to the front of the reads, until each is read.
    location = digests([step])[step]
    with store.db(control=True) as conn:
        demanded, *rest = index_facts.unread_backlogs(conn, location, 10)
        assert sorted(opening for opening, _ in demanded.values()) == [tagged_id, unknown_id]
        assert all(set(demanded).isdisjoint(backlog) for backlog in rest)
        store.save_posting_facts(location, description_facts.read_key(tagged), PostingFacts(), conn=conn)
        assert index_store.prune_read_demand(conn, location) == 1
    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        assert [row["id"] for row in index_match.match(LOCAL_WORKSPACE_ID, {}, settings)] == [unknown_id]
    assert index_rows("SELECT opening_id FROM rolewatch_index.read_demand") == [{"opening_id": unknown_id}]
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                     (location, description_facts.read_key(tagged)))
    # Once the facts scan saves location keys, the read opening is left out before ranking. Keys from older rules,
    # or from before a newer saved read, are ignored until a scan recomputes them.
    revision = index_match.location_keys_revision()
    with store.db(control=True) as conn:
        index_store.save_location_keys(conn, settled_scan(conn), revision)
        assert without_embeddings(conn) == [tagged_id, unknown_id]
        monkeypatch.setattr(index_match, "location_keys_revision", lambda: "older")
        assert without_embeddings(conn) == sorted([excluded_id, tagged_id, unknown_id])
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
            assert excluded_id in without_embeddings(conn)
        with store.bind_workspace(LOCAL_WORKSPACE_ID):
            # The page check, which reads the facts directly, decides it.
            assert (excluded_id in [row["id"] for row in index_match.match(LOCAL_WORKSPACE_ID, {}, settings)]) == kept
        with store.db(control=True) as conn:
            index_store.save_location_keys(conn, settled_scan(conn), revision)
            assert (excluded_id in without_embeddings(conn)) == kept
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
        assert without_embeddings(conn) == sorted([excluded_id, tagged_id, unknown_id])
        # The next scan sees the read and keeps the opening for Brazil.
        keys = index_facts.location_keys_scan(conn)
        index_store.save_location_keys(conn, keys, revision)
        assert without_embeddings(conn) == sorted([excluded_id, tagged_id, unknown_id])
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
        assert without_embeddings(conn) == sorted([excluded_id, tagged_id, unknown_id])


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
    postings = index_rows("""SELECT o.id,v.version,v.posting FROM rolewatch_index.openings o JOIN rolewatch_index.posting_versions v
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
        conn.execute("""DELETE FROM rolewatch_index.embeddings WHERE text_digest IN (
                        SELECT embedding_key FROM rolewatch_index.posting_versions WHERE opening_id=%s)""",
                     (postings[2]["id"],))

    hydrate = Mock(wraps=index_store.match_postings)
    monkeypatch.setattr(index_store, "match_postings", hydrate)
    with store.bind_workspace(INDEX_WORKSPACE_ID):
        report = match_target.audit(LOCAL_WORKSPACE_ID, labels)
        # A label beyond the checked cut is still audited, and a fetched but unchecked label counts in the pool.
        with monkeypatch.context() as short:
            short.setattr(match_target, "RECALL_CUTS", (1,))
            for page_size, unpooled in ((1, [postings[2]["id"]]), (2, [])):
                short.setattr(index_match, "MATCH_PAGE", page_size)
                cut = match_target.audit(LOCAL_WORKSPACE_ID, labels | {"dismissed": {postings[2]["id"]}})
                assert cut["eligible_openings"] == [postings[0]["id"]]
                assert cut["unpooled_labels"] == unpooled
                assert (cut["pool_size"], cut["embedded_pool"]) == (page_size, 1)
                assert cut["check_drops"] == report["check_drops"]
    assert report["ranked_openings"] == [postings[0]["id"], postings[2]["id"]]
    assert report["ranked_labels"] == [postings[0]["id"]]
    assert (report["pool_size"], report["embedded_pool"]) == (2, 1)
    hydrate.assert_not_called()
    assert index_rows("SELECT opening_id FROM rolewatch_index.read_demand") == []
    assert report["eligible_openings"] == [postings[0]["id"], postings[2]["id"]]
    score = match_target.score_audits([(str(LOCAL_WORKSPACE_ID), report)], {})
    assert score["strong_positives"] == score["positives_with_ranking"] == 2
    assert score["cuts"]["1000"]["recall"]["hits"] == 1
    assert [drop["opening_id"] for drop in score["positive_check_drops"]] == [postings[1]["id"]]

    brief = store.criteria_from(profile)
    settings = Settings(residence="BR")
    expected = [(postings[i]["id"], postings[i]["version"]) for i in (0, 2)]
    demand = Mock(wraps=index_store.demand_reads)
    monkeypatch.setattr(index_store, "demand_reads", demand)
    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        for workspace, refs in ((LOCAL_WORKSPACE_ID, expected[1:]), (None, expected)):
            hydrate.reset_mock()
            demand.reset_mock()
            rows = index_match.match(workspace, brief, settings, limit=2)
            assert [(row["id"], row["version"]) for row in rows] == refs
            hydrate.assert_called_once_with(ANY, refs)
            demand.assert_called_once_with(ANY, refs)
    assert index_rows("SELECT opening_id,version FROM rolewatch_index.read_demand ORDER BY opening_id") == [
        {"opening_id": opening, "version": version} for opening, version in expected
    ]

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

    limit = paid_usage.PaidUsageLimit("Daily model limit", SLOT.date(), reason=paid_usage.INFERENCE_CEILING)
    with monkeypatch.context() as capped:
        capped.setattr(screening_runs, "check_screening_call", Mock(side_effect=limit))
        run_id = run()
    assert index_rows("SELECT state FROM runs WHERE id=%s", run_id) == [{"state": "partial"}]
    assert index_rows("SELECT state,category FROM run_steps WHERE run_id=%s AND step_id='index_match'", run_id) == [
        {"state": "partial", "category": paid_usage.INFERENCE_CEILING},
    ]
    reply.assert_not_called()

    run()
    run()
    assert reply.call_count == 1
    assert index_rows("SELECT count(*) AS n FROM jobs") == [{"n": 0}]

    profile["criteria"]["skills"] = ["Build streaming pipelines"]
    run()
    assert reply.call_count == 2
