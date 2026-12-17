from tests.search_fixtures import ingest_fixture, record_presence, record_absences

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from decimal import Decimal
from threading import Event
from types import SimpleNamespace
from unittest.mock import ANY, Mock
from urllib.error import HTTPError
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from openai import APIStatusError, RateLimitError
from psycopg.types.json import Jsonb

from rolewatch import (
    ai_route, api, description_facts, graph, index_cascade, index_crawl, index_match, index_store, index_version, paid_usage,
    screening_runs, stops, store, worker,
)
from rolewatch.ai_steps import digests, reading_digests
from rolewatch.boards.application import Form
from rolewatch.boards.facts import board_facts
from rolewatch.boards import ats_identity_key, ats_lead, posting_key, with_greenhouse_pay, workday
from rolewatch.config import INDEX_WORKSPACE_ID, LOCAL_SUBJECT, LOCAL_WORKSPACE_ID
from rolewatch.eligibility import Settings, check
from rolewatch.evals.targets import index_match as match_target
from rolewatch.evals.targets.index_match import backtest
from rolewatch.posting_facts import Claim, Fact, PostingFacts, WorkOption
from rolewatch.queues import ON_BOARD
from rolewatch import index_facts, read_reuse, title_triage
from tests.index_fixtures import (
    ACME_JOB, BOARD, OTHER_BOARD, SLOT, crawl, index_posting, index_postings, index_rows, list_posting, listing,
)


def scan_keys(conn, opening_ids=None):
    with store.db(control=True) as registry:
        scan_id = index_store.start_location_keys_scan(registry)
    return index_facts.location_keys_scan(conn, scan_id, opening_ids)


def settled_scan(conn, opening_ids=None):
    """A facts scan whose horizon is past every read saved so far. Another test's open transaction can hold the real
    horizon back, which keeps keys stale and the opening in the pool."""
    keys = scan_keys(conn, opening_ids)
    return keys._replace(horizon=conn.execute("SELECT pg_current_xact_id() AS xid").fetchone()["xid"])


@pytest.mark.parametrize("compatible_reading", [False, True])
def test_index_carries_an_old_detail_reply_so_matching_keeps_its_authorization(boards, monkeypatch, compatible_reading):
    step = description_facts.STEP
    description = "You must be authorized to work in the United States."
    posting = index_posting(1, description=description, raw={"location": {"name": "Remote"}})
    # A reply saved before the detail reader changed, with a group the current reply no longer asks for.
    reply = {
        "application_requirements": [{"kind": "work_authorization", "country": "United States", "cadence": None,
                                      "quote": {"$at": [0, len(description)]}}],
        "employment": {"employment_types": [], "local_payroll_only": None},
        "pay": [], "employer_hq_country": None, "role_level": None, "primary_work": [],
    }
    location, detail = index_match.fact_steps()
    key = description_facts.read_key(posting)
    previous = ("f" * 64, reading_digests([step])[step]) if compatible_reading else (
        read_reuse.KEPT[step][-1].step_digest, "old"
    )
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    with store.db(control=True) as conn:
        list_posting(conn, BOARD, posting)
        store.save_posting_facts(previous[0], key, PostingFacts(), (previous[1], reply), conn=conn)
        store.save_posting_facts(location, index_store.location_digest(posting, index_version.read_board_facts("greenhouse", posting)), PostingFacts(), conn=conn)
    settings = Settings(residence="BR", work_arrangements=["remote"])
    assert len(index_match.match(None, {}, settings)) == 1

    # The index carries it to the current digest without a model read, so the requirement excludes the opening.
    with store.db(control=True) as conn:
        uncarried = read_reuse.uncarried(conn, step)
    assert index_facts.carry_reads(step, [uncarried]) == 1
    with store.db(control=True) as conn:
        assert read_reuse.uncarried(conn, step) == {}
        row = conn.execute("SELECT reading FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                           (detail, key)).fetchone()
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
                     (digests([step])[step], index_store.location_digest(excluded, index_version.read_board_facts("greenhouse", excluded)),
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
        store.save_posting_facts(location, index_store.location_digest(tagged, index_version.read_board_facts("ashby", tagged)), PostingFacts(), conn=conn)
    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        assert [row["id"] for row in index_match.match(LOCAL_WORKSPACE_ID, {}, settings)] == [unknown_id]
    with monkeypatch.context() as one_demand:
        one_demand.setattr(index_facts, "DEMAND_PER_POLL", 1)
        one_demand.setattr(index_facts, "model_configured", lambda: False)
        assert not index_facts.poll_index_facts(select=False)
    assert index_rows("SELECT opening_id FROM rolewatch_index.read_demand") == [{"opening_id": unknown_id}]
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.location_keys WHERE opening_id=%s", (tagged_id,))
        conn.execute("DELETE FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                     (location, index_store.location_digest(tagged, index_version.read_board_facts("ashby", tagged))))
    # Once the facts scan saves location keys, the read opening is left out before ranking. Keys from older rules,
    # or from before a newer saved read, are ignored until a scan recomputes them.
    revision = index_match.location_keys_revision()
    with store.db(control=True) as conn:
        assert index_store.save_location_keys(conn, settled_scan(conn, [excluded_id]), revision)
        assert conn.execute("SELECT snapshot_xmin = '0'::xid8 AS partial FROM rolewatch_index.location_keys_scan"
                            ).fetchone()["partial"]
        assert without_embeddings(conn) == [tagged_id, unknown_id]
        # A detail-only revision also invalidates the prefilter keys.
        with monkeypatch.context() as new_step:
            new_step.setattr(description_facts, "DETAIL_PROMPT", "new details prompt")
            new_step.setattr(index_match, "location_keys_revision", index_match.location_keys_revision.__wrapped__)
            assert index_match.fact_steps()[0] == location
            assert without_embeddings(conn) == sorted([excluded_id, tagged_id, unknown_id])
    brazil = Claim(value=WorkOption(mode="remote", hiring_area=["BR"]), source="description", ref="description",
                   quote=text)
    # Replacing the location read itself keeps the opening, in ranking and in the unranked tail, until a scan reads the
    # new facts. That scan keeps it for Brazil, and restoring the US-only read hides it again after the next scan.
    monkeypatch.setattr(index_match, "MATCH_CANDIDATES", 3, raising=False)
    for claim_, kept in ((brazil, True), (quoted, False)):
        with store.db(control=True) as conn:
            store.save_posting_facts(digests([step])[step], index_store.location_digest(excluded, index_version.read_board_facts("greenhouse", excluded)),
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
            stale = scan_keys(scan, [excluded_id])
            assert [row[0] for row in stale.rows] == [excluded_id]
            index_store.save_location_keys(scan, stale, revision)
    with store.db(control=True) as conn:
        assert without_embeddings(conn) == sorted([excluded_id, tagged_id, unknown_id])
        # The next scan sees the read and keeps the opening for Brazil.
        keys = scan_keys(conn)
        index_store.save_location_keys(conn, keys, revision)
        assert without_embeddings(conn) == sorted([excluded_id, tagged_id, unknown_id])
    # A slow scan reads the US-only facts. Newer scans start, see the Brazil read, and publish, so the slow scan's
    # keys are discarded instead of hiding the opening.
    detail = index_match.fact_steps()[1]
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.location_keys")
        conn.execute("DELETE FROM rolewatch_index.saved_facts WHERE step_digest=%s", (detail,))
    with store.db(control=True) as conn:
        slow = scan_keys(conn, [excluded_id])
    assert [row[0] for row in slow.rows] == [excluded_id]
    with store.db(control=True) as conn:
        store.save_posting_facts(detail, description_facts.read_key(excluded),
                                 PostingFacts(work_options=Fact(claims=[brazil])), conn=conn)
    for _ in range(2):
        with store.db(control=True) as conn:
            assert index_store.save_location_keys(conn, scan_keys(conn), revision)
    with store.db(control=True) as conn:
        assert not index_store.save_location_keys(conn, slow, revision)
        assert without_embeddings(conn) == sorted([excluded_id, tagged_id, unknown_id])


@pytest.fixture
def match_search(boards, monkeypatch):
    store.migrate(provision_local=True)
    boards.rows[BOARD] = [listing(1), listing(2), listing(3)]
    crawl()
    monkeypatch.setattr(index_crawl, "refresh_watched", lambda *_args, **_kwargs: None)

    def query(*_):
        call = paid_usage.reserve_call("embedding", Decimal("0.002"))
        paid_usage.record_usage(call, input_tokens=10, estimated_dollars=Decimal("0.001"))
        return []

    monkeypatch.setattr(index_match, "query_vectors", query)
    monkeypatch.setattr(worker, "SCREENING_GRAPH",
                        SimpleNamespace(invoke=lambda *_args, **_kw: {"result": {"outcome": "strong"}}))
    profile = {"facts": [], "criteria": {"titles": ["Engineer"], "skills": ["Build pipelines"], "residence": "BR"}}

    def run(kind="live", *, scheduled_for=None):
        with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
            conn.execute("UPDATE profile SET data=%s", (Jsonb(profile),))
            run_id = (store.enqueue_run(conn, kind) if scheduled_for is None else
                      screening_runs.queue_match(conn, refreshed_at=scheduled_for))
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


def test_saving_preferences_prioritizes_queued_rechecks_without_replaying_them(match_search, monkeypatch):
    run, profile, screen = match_search
    run()
    assert len(screen()) == 3
    profile["criteria"]["skills"] = ["Design event pipelines", "Build dashboards"]
    screen_inline = Mock(side_effect=AssertionError("Matching must hand rechecks to the assessment queue"))
    monkeypatch.setattr(worker, "SCREENING_GRAPH", SimpleNamespace(invoke=screen_inline))
    refresh = run("search", scheduled_for=SLOT)
    screen_inline.assert_not_called()
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        assert conn.execute("SELECT state,worker_id FROM runs WHERE id=%s", (refresh,)).fetchone() == {
            "state": "screening", "worker_id": None,
        }
        assert conn.execute("UPDATE assessments SET attempts=1 WHERE run_id=%s", (refresh,)).rowcount == 3
        conn.execute("UPDATE runs SET state='paused' WHERE id=%s", (refresh,))

    monkeypatch.setattr(index_cascade, "candidate_limit", lambda: 1)
    # Reordering preferences requests a match while keeping the saved screening versions.
    criteria = profile["criteria"] | {"skills": list(reversed(profile["criteria"]["skills"]))}
    client = TestClient(api.app)
    assert client.put("/api/criteria", json=criteria).status_code == 200
    with store.db(control=True) as conn:
        requested = screening_runs.claim_run(conn, uuid4())
        assert requested["requested"]
    worker.run_claimed(requested)
    screen_inline.assert_not_called()
    with store.db(control=True) as conn:
        (first,) = screening_runs.claim_assessments(conn, uuid4(), slots=1)
        assert (first["run_id"], first["attempt"], first["requested"]) == (refresh, 2, True)
        assert first["background"] is True
        (second,) = screening_runs.claim_assessments(conn, uuid4(), slots=1)
        assert second["background"] is True
    ranked = SimpleNamespace(invoke=Mock(return_value={"result": {"outcome": "strong", "preference_score": 84}}))
    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        worker.assess(first, ranked)
    ranked.invoke.assert_called_once()
    assert first["job_id"] in {job["id"] for job in client.get("/api/jobs/browse?queue=review").json()["jobs"]}


def test_billing_defers_only_the_check_that_needs_a_provider(match_search, monkeypatch):
    run, profile, screen = match_search
    monkeypatch.setattr(index_cascade, "title_triage_enabled", lambda: False)
    run()
    assert len(screen()) == 3
    profile["criteria"]["skills"] = ["Design event pipelines"]
    refresh = run("search", scheduled_for=SLOT)
    with store.db(control=True) as conn:
        (paid,) = screening_runs.claim_assessments(conn, uuid4(), slots=1)

    monkeypatch.setenv("AI_GATEWAY_API_KEY", "test-gateway")
    monkeypatch.setenv("ROLEWATCH_AI_FALLBACK", "on")
    monkeypatch.setattr(ai_route, "_gateway_until", 0)
    monkeypatch.setattr(ai_route, "_paused_until", 0)
    routes = []

    def refuse():
        route = ai_route.current_provider()
        routes.append(route)
        if route == ai_route.OPENAI:
            request = httpx.Request("POST", "https://api.openai.com/v1/responses")
            raise RateLimitError("Quota exhausted", response=httpx.Response(429, request=request),
                                 body={"code": "insufficient_quota"})
        request = httpx.Request("POST", ai_route.GATEWAY_URL + "/responses")
        raise APIStatusError("Credit exhausted", response=httpx.Response(402, request=request), body=None)

    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        worker.assess(paid, SimpleNamespace(invoke=lambda *_args, **_kwargs: ai_route.run(refuse)))
    assert routes == [ai_route.OPENAI, ai_route.GATEWAY]

    client = TestClient(api.app)
    assert client.get("/api/matching").json()["checking"]["delay"] is None
    saved = screen()
    assert len(saved) == 2 and all(task["recheck"] and task["run_id"] == refresh for task in saved)
    assert client.get("/api/matching").json()["checking"] == {"count": 1, "delay": "billing", "resumes_at": None}
    with store.db(control=True) as conn:
        assert not screening_runs.claim_assessments(conn, uuid4())
        conn.execute("UPDATE assessments SET retry_at=now() WHERE version=%s", (paid["version"],))
        (retry,) = screening_runs.claim_assessments(conn, uuid4())
    assert (retry["version"], retry["attempt"]) == (paid["version"], paid["attempt"])


def test_location_filter_and_screening_preserve_the_remote_brazil_twin_in_the_inbox(match_search, boards, monkeypatch):
    run, profile, screen = match_search
    profile["criteria"]["work_arrangements"] = ["remote"]
    boards.rows[BOARD] = [listing(i, location={"name": f"{country} (Remote-First)"})
                          for i, country in enumerate(("Poland", "Brazil"), 1)]
    # An office address cannot override applicant geography supplied by the reader.
    boards.rows[BOARD].append(listing(3, location={"name": "Multiple Locations"}, offices=[{"location": "Boston, MA"}],
                                      content="Build data pipelines. São Paulo-based applicants only."))
    # Identical text and different board labels must never share the same geography.
    boards.rows[BOARD].extend(listing(i, title="Data Engineer", location={"name": f"Telecommuter {where}"})
                              for i, where in enumerate(("FL", "Brazil"), 4))
    # Finding a city in an address prompts a read. It does not promise remote work.
    address = "Rua das Flores, 10, São Paulo"
    boards.rows[BOARD].append(listing(6, location={"name": address}))
    crawl(hours=24)
    with store.db(control=True) as conn:
        backlogs = index_facts.unread_backlogs(conn, index_match.fact_steps()[0], 10)
    assert index_facts.settle_silent(backlogs) == 2
    assert index_facts.refresh_location_keys()
    monkeypatch.setattr(title_triage, "read_batch", lambda *_: (set(), {}))
    monkeypatch.setattr(worker, "SCREENING_GRAPH", graph.build_graph())
    monkeypatch.setattr(worker, "ScreeningAttempt", lambda **kw: graph.ScreeningAttempt(
        **kw, read_form=lambda _: Form(state="no_reader"), research=lambda *a, **k: (None, None)))
    monkeypatch.setattr(graph, "assess_fit", lambda *_: (graph.result("strong", "Builds pipelines."), None, 0))
    monkeypatch.setattr(graph, "assess_preference", lambda _envelope: (50, 0))

    def extract(posting, step):
        if step == description_facts.STEP:
            return PostingFacts(), {}
        label, = description_facts.labels(posting)
        mode, code, quote = {
            "Boston, MA": (None, "BR", "São Paulo-based applicants only."),
            address: (None, "BR", label),
            "Telecommuter FL": ("remote", "US", label),
            "Telecommuter Brazil": ("remote", "BR", label),
        }[label]
        reading = description_facts.LocationReading(work_options=[dict(
            mode=mode, quote=quote, countries=[code], hiring_area=[code], area_quote=None, area_basis="hiring", zone_quote=None,
            worksites=[], attendance=None, zone_words=None)])
        return description_facts.facts_to_save(posting, reading, step)

    monkeypatch.setattr(description_facts, "extract", extract)
    run()
    assert len(screen()) == 5
    jobs = TestClient(api.app).get("/api/jobs/browse?queue=review").json()["jobs"]
    assert sorted((job["title"], job["fit"]["location"]) for job in jobs) == [
        ("Data Engineer", "eligible"), ("Engineer 2", "eligible"), ("Engineer 3", "unknown")]
    assert next(job["location"] for job in jobs if job["title"] == "Engineer 2") == "Remote · Brazil"
    # A new search reuses those reads before ranking, including keys computed before either read existed.
    assert index_facts.refresh_location_keys()
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    kept = index_match.match(None, {}, Settings(residence="BR", work_arrangements=["remote"]))
    assert {row["posting"]["url"] for row in kept} == {f"{ACME_JOB}{i}" for i in (2, 3, 5)}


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
    postings = index_rows("""SELECT o.id,v.version,v.posting,b.location_digest FROM rolewatch_index.openings o
                              JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
                              JOIN rolewatch_index.version_board_facts b USING (opening_id,version) ORDER BY o.id""")
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("UPDATE profile SET data=%s", (Jsonb(profile),))
        found = store.enqueue_run(conn, "live")
        applied, restored, weak = [ingest_fixture(conn, row["posting"], profile, found)[0] for row in postings]
        store.record_status(conn, applied, "Submitted")
        conn.execute("""UPDATE jobs SET restore_override='{"restored_from":"screened"}' WHERE id=%s""", (restored,))
        conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"strong"}'
                        WHERE job_id=%s""", (weak,))
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (found,))
        labels, _ = match_target.matching_labels(conn)
    assert labels["positive"] == {row["id"] for row in postings[:2]}

    # A read limits the restored positive to the US, and the location keys leave it out before ranking. It still
    # counts against recall, through the audit's check.
    us_only = Claim(value=WorkOption(mode="remote", hiring_area=["US"]), source="description", ref="description",
                    quote="US only")
    with store.db(control=True) as conn:
        store.save_posting_facts(index_match.fact_steps()[0], postings[1]["location_digest"],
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
            demand.assert_called_once_with(ANY, refs, detail=[])
    assert index_rows("SELECT opening_id,version FROM rolewatch_index.read_demand ORDER BY opening_id") == [
        {"opening_id": opening, "version": version} for opening, version in expected
    ]

    monkeypatch.setattr(index_match, "query_vectors", unexpected)
    panel = {"version": match_target.DECISIONS_VERSION, "workspace": str(LOCAL_WORKSPACE_ID),
             "cases": [{"id": applied, "posting": postings[0]["posting"], "label": "consider"},
                       {"id": weak, "posting": postings[2]["posting"], "label": "skip"}]}
    result = backtest({}, decision_set=panel, query_replies=None)
    assert result["decisions"]["labeled_cases"] == 2
    assert result["decisions"]["strong_positives"] == result["decisions"]["dismissed_labels"] == 1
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
    posting, = index_postings("""SELECT posting,description_digest FROM rolewatch_index.posting_versions
                                  WHERE posting->>'title'='Engineer 1'""")
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        board_run = store.enqueue_run(conn, "live")
        job_id, queued = ingest_fixture(conn, posting["posting"], profile, board_run)
        assert queued
        board = store.add_source(conn, "Acme", "greenhouse", BOARD)
        record_presence(conn, board["id"], [job_id])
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
    # A previously watch-only link becomes ranked even when the assessment is reused.
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("UPDATE index_job_openings SET ranked=false WHERE job_id=%s", (job_id,))
    with monkeypatch.context() as reuse:
        reuse.setattr(store, "ingest_posting", ingest := Mock(wraps=store.ingest_posting))
        run()
        ingest.assert_not_called()
    assert index_rows("SELECT ranked FROM index_job_openings WHERE job_id=%s", job_id) == [{"ranked": True}]
    with store.db(control=True) as conn:  # An old assessment naming a version the index dropped is never reused.
        conn.execute("""UPDATE assessments SET input=jsonb_set(input,'{posting,index_board_version}','"gone"')
                        WHERE input->'posting' ? 'index_board_version'""")
    profile["criteria"]["pay_period"] = "monthly"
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

    def ingest(conn, opening, *args, **kwargs):
        # A crawl write to every other matched opening goes through while this batch saves.
        with psycopg.connect(store.database_url(), autocommit=True) as other:
            locked.append(len(other.execute("""SELECT id FROM rolewatch_index.openings WHERE id<>%s
                                               FOR UPDATE NOWAIT""", (opening["id"],)).fetchall()))
        return original(conn, opening, *args, **kwargs)

    monkeypatch.setattr(store, "ingest_posting", ingest)
    run()
    assert locked == [2, 2, 2]


def read_in_run(conn, posting, profile, run_id, watched=True):
    """Save a posting in a run as a watched board's read would, or as an earlier index batch of the run would."""
    job_id = ingest_fixture(conn, posting, profile, run_id)[0]
    if watched:
        record_presence(conn, store.add_source(conn, "Acme", "greenhouse", BOARD)["id"], [job_id])
    return job_id


def test_a_watched_refresh_keeps_no_opening_a_split_took_from_it(match_search, monkeypatch):
    run, profile, _ = match_search
    monkeypatch.setenv("INDEX_TITLE_TRIAGE", "0")
    posting, = index_postings("""SELECT posting,description_digest FROM rolewatch_index.posting_versions
                                  WHERE posting->>'title'='Engineer 1'""")
    split, = index_rows("SELECT id, identity_keys FROM rolewatch_index.openings WHERE title='Engineer 2'")

    def refresh(claimed, **_):  # The board's job still holds an alias of the opening a reversed merge split off.
        with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
            store.remember_identities(conn, read_in_run(conn, posting["posting"], profile, claimed["id"]),
                                      split["identity_keys"])

    monkeypatch.setattr(index_crawl, "refresh_watched", refresh)
    run()
    assert index_rows("""SELECT j.title FROM index_job_openings x JOIN jobs j ON j.id=x.job_id
                         WHERE x.opening_id=%s""", split["id"]) == [{"title": "Engineer 2"}]


@pytest.mark.parametrize(("watched", "rank_error"), [
    (False, "timeout"), (True, "timeout"), (False, "rate_limited"), (True, "openai_billing"),
])
def test_live_index_failure_settles_partial_and_records_the_stop(match_search, monkeypatch, watched, rank_error):
    run, _, screen = match_search
    billing = rank_error == "openai_billing"
    if billing:
        request = httpx.Request("POST", "https://api.openai.com/v1/embeddings")
        refusal = RateLimitError("Quota exhausted", response=httpx.Response(429, request=request),
                                 body={"code": "insufficient_quota"})
        monkeypatch.setattr(index_match, "query_vectors", Mock(side_effect=refusal))
        expected_stop = dict(kind="provider_billing", reason=rank_error, workspace_id=None, urgent=True)
    elif rank_error == "timeout":
        monkeypatch.setattr(index_match, "query_vectors", Mock(side_effect=TimeoutError))
        expected_stop = dict(kind="provider_failed", reason="openai timeout", workspace_id=LOCAL_WORKSPACE_ID, urgent=False)
    else:
        monkeypatch.setattr(paid_usage, "daily_ceilings", lambda _: (Decimal(0), Decimal(0)))
        expected_stop = dict(kind="paid_limit_reached", reason=paid_usage.INFERENCE_CEILING, workspace_id=None, urgent=True)

    monkeypatch.setenv("INDEX_TITLE_TRIAGE", "0")
    if watched:
        with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
            store.add_source(conn, "Acme", "greenhouse", BOARD)
    if billing:
        with store.db(control=True) as conn:
            conn.execute("UPDATE rolewatch_control.workspaces SET email='admin@example.test' WHERE id=%s",
                         (LOCAL_WORKSPACE_ID,))
    monkeypatch.setattr(stops, "_seen", set())
    monkeypatch.setattr(stops, "watch", Mock())
    sender = Mock(return_value=True)
    monkeypatch.setattr(stops, "send_stop_alert_email", sender)
    with stops.recording():
        if billing:
            with ThreadPoolExecutor(max_workers=1) as pool:
                with store.db(control=True) as conn:
                    conn.execute("LOCK TABLE rolewatch_control.stops IN ACCESS EXCLUSIVE MODE")
                    def change_profile(*_):
                        with store.db() as workspace:
                            workspace.execute("""UPDATE profile SET data=jsonb_set(
                                data, '{criteria,skills}', '["A different brief"]')""")

                    with monkeypatch.context() as on_fallback:
                        on_fallback.setattr(index_cascade, "_triage", change_profile)
                        interrupted = pool.submit(run).result(timeout=4)
                    assert index_rows("SELECT state,error FROM run_steps WHERE run_id=%s", interrupted) == [
                        {"state": "error", "error": "operation_failed"},
                    ]
                    assert index_rows("SELECT count(*) AS n FROM runs WHERE pending_ranking_stops<>'{}'") == [{"n": 1}]
                    run_id = pool.submit(run).result(timeout=4)
                    with pytest.raises(psycopg.errors.QueryCanceled):
                        stops.publish_ranking_failures()
                assert index_rows("SELECT count(*) AS n FROM runs WHERE pending_ranking_stops<>'{}'") == [{"n": 2}]
                assert not sender.called
        else:
            run_id = run()
    if watched:
        assert len(screen()) == 3
    assert index_rows("SELECT state FROM runs WHERE id=%s", run_id) == [{"state": "partial"}]
    assert index_rows("SELECT state,seen,error FROM run_steps WHERE run_id=%s AND step_id='index_match'", run_id) == [
        {"state": "partial" if watched else "error", "seen": 3 if watched else 0, "error": rank_error},
    ]
    worker.maintenance_tick()
    stops.deliver_alerts(LOCAL_SUBJECT)
    assert index_rows("SELECT kind,reason,workspace_id,urgent FROM rolewatch_control.stops") == [expected_stop]
    assert not index_rows("SELECT 1 FROM runs WHERE pending_ranking_stops<>'{}'")
    if billing:
        stops.deliver_alerts(LOCAL_SUBJECT)
        sender.assert_called_once()
        assert index_rows("SELECT alerted_at IS NOT NULL AS sent FROM rolewatch_control.stops") == [{"sent": True}]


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


def test_watched_index_links_existing_jobs_once_without_guessing(boards, monkeypatch):
    from rolewatch.migrations.watched_index import LINK_EXISTING_POSTINGS

    store.migrate(provision_local=True)
    boards.rows[BOARD] = [listing(1), listing(2), listing(3), listing(4)]
    crawl()
    posts = index_postings("""SELECT opening_id,posting,description_digest FROM rolewatch_index.posting_versions
                              ORDER BY posting->>'url'""")
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        run_id = store.enqueue_run(conn, "live")
        present, gone, split, unverified = [read_in_run(conn, row["posting"], {}, run_id) for row in posts]
        other = store.add_source(conn, "Other", "greenhouse", OTHER_BOARD)
        record_presence(conn, other["id"], [unverified])
        unknown = read_in_run(conn, index_posting(99), {}, run_id)
        store.record_status(conn, gone, "Submitted")
    boards.rows[BOARD] = [listing(1), listing(3), listing(4)]
    crawl(12)
    assert posting_status(gone) == {"status": None, "open": True}
    events = index_rows("SELECT * FROM application_events ORDER BY id")
    with store.db(control=True) as conn:
        separate = list_posting(conn, OTHER_BOARD, index_posting(90))
        conn.execute("UPDATE rolewatch_index.posting_presence SET posting_key=%s WHERE opening_id=%s",
                     (posts[2]["posting"]["key"], separate))
        conn.execute("ALTER TABLE index_job_openings DROP COLUMN ranked")
        # Migration 38 can move an existing link before migration 60 introduces ranking provenance.
        conn.execute("INSERT INTO index_job_openings(workspace_id,job_id,opening_id) VALUES (%s,%s,%s)",
                     (LOCAL_WORKSPACE_ID, present, posts[2]["opening_id"]))
        assert index_store.repair_split_links(conn, [posts[2]["opening_id"]], [], ranked_column=False) == {present}
        assert conn.execute("DELETE FROM index_job_openings RETURNING opening_id").fetchone() == {
            "opening_id": posts[0]["opening_id"],
        }
        conn.execute("UPDATE sources SET url=%s WHERE url=%s", (BOARD.replace("/acme/", "/Acme/"), BOARD))
        conn.execute("""UPDATE jobs SET posting=jsonb_set(posting,'{key}',
                       to_jsonb(replace(posting->>'key',':acme:',':Acme:'))) WHERE id=%s""", (gone,))
        conn.execute("ALTER TABLE rolewatch_index.sources DROP COLUMN pending_closure")
        conn.execute("ALTER TABLE rolewatch_index.sources DROP COLUMN last_watched_read")
        conn.execute("ALTER TABLE rolewatch_index.sources DROP COLUMN last_read_complete")
        conn.execute("ALTER TABLE rolewatch_control.guest_previews DROP COLUMN match_lease_expires_at")
        conn.execute("ALTER TABLE runs DROP COLUMN pending_ranking_stops")
        conn.execute("ALTER TABLE rolewatch_index.version_board_facts DROP COLUMN location_digest")
        conn.execute("ALTER TABLE rolewatch_index.posting_versions DROP COLUMN description_digest")
        conn.execute("ALTER TABLE rolewatch_index.posting_presence DROP COLUMN exact_checked_at")
        conn.execute("ALTER TABLE jobs DROP COLUMN description_digest, DROP CONSTRAINT jobs_description_is_a_text")
        conn.execute("""ALTER TABLE assessments DROP COLUMN description_digest, DROP COLUMN priority_requested,
                            DROP CONSTRAINT assessments_description_is_a_text""")
        conn.execute("DROP TABLE rolewatch_index.texts, rolewatch_index.text_dictionaries")
        conn.execute("DELETE FROM rolewatch_control.schema_migrations WHERE version>=60")
    assert store.migrate(provision_local=True) == len([step for step in store.MIGRATIONS if step[0] >= 60])
    assert store.migrate(provision_local=True) == 0
    with store.db(control=True) as conn:
        conn.execute(LINK_EXISTING_POSTINGS)
    assert {(row["job_id"], row["ranked"]) for row in index_rows("SELECT job_id,ranked FROM index_job_openings")} == {
        (present, False), (gone, False),
    }
    assert index_rows("SELECT * FROM application_events ORDER BY id") == events
    assert posting_status(gone) == {"status": "Closed", "open": False}
    assert posting_status(unknown)["open"]
    assert index_rows("SELECT on_board FROM job_sources WHERE job_id=%s", unverified) == [
        {"on_board": True}, {"on_board": True},
    ]
    assert posting_status(split)["open"]
    assert posting_status(present)["open"]
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.posting_presence WHERE opening_id=%s", (separate,))
    boards.rows[BOARD] = [listing(1), listing(4)]
    crawl(24)
    monkeypatch.setattr(index_match, "match", lambda *_args, **_kw: [])
    with store.db(control=True) as conn:
        claimed = screening_runs.claim_run(conn, uuid4())
    worker.run_claimed(claimed)
    assert not posting_status(split)["open"]


def test_watch_api_queues_shared_refresh_and_matches_outside_ranking(boards, monkeypatch, pilot_client, token):
    description = ("Own the production pipelines that ingest varied source feeds and serve analytical models. "
                   "Experience administering databases, diagnosing failures, and communicating tradeoffs is required. "
                   "Maintain reliable reporting and help teams understand changes to the data they use.")
    boards.rows[BOARD] = [listing(n, title="Data Engineer", content=description) for n in (1, 2)] + [listing(3)]
    monkeypatch.setattr(index_match, "match", lambda *_args, **_kw: [])
    monkeypatch.setenv("INDEX_TITLE_TRIAGE", "0")
    ranges = [{"min_cents": 13000000, "max_cents": 13000000, "currency_type": "USD"}]
    pay = Mock(side_effect=lambda _source, posting: with_greenhouse_pay(posting, ranges))
    monkeypatch.setattr(index_crawl, "enrich_greenhouse_pay", pay)
    crawl()
    assert not pay.called
    boards.reads.clear()
    claims, subscriptions = [], []
    for name, url in (("alice", BOARD), ("bob", BOARD.replace("/acme/", "/Acme/"))):
        email, subject = f"{name}@example.test", f"user_{name}"
        store.allow_workspace_email(email)
        workspace, _ = store.provision_workspace(subject, email)
        with store.bind_workspace(workspace), store.db() as conn:
            conn.execute("UPDATE profile SET data=%s", (Jsonb({
                "criteria": {"residence": "BR", "titles": ["Data Engineer"], "skills": ["Build pipelines"]},
            }),))
        headers = token(subject, email)
        label = f"Private {name}"
        watched = pilot_client.put("/api/companies/cover", headers=headers, json={"name": label, "url": url, "covered": True})
        assert watched.status_code == 200, watched.text
        subscriptions.append((workspace, headers, label))
        with store.db(control=True) as conn:
            claimed = screening_runs.claim_run(conn, uuid4())
        assert (claimed["workspace_id"], claimed["kind"]) == (workspace, "search")
        claims.append(claimed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(worker.run_claimed, claims))
    assert boards.reads.count(BOARD) == 1
    assert index_rows("SELECT employer FROM rolewatch_index.sources WHERE url=%s", BOARD) == [{"employer": "Acme"}]
    assert pay.call_count == 3
    assert index_rows("SELECT DISTINCT ranked FROM index_job_openings") == [{"ranked": False}]
    for workspace, headers, _ in subscriptions:
        with store.bind_workspace(workspace), store.db() as conn:
            assert conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 3
            assert {row["salary"] for row in conn.execute("SELECT posting->>'salary' AS salary FROM jobs")} == {"USD 130,000"}
            conn.execute("""UPDATE assessments SET state='complete',result=
                '{"outcome":"strong","work_location":{"arrangement":"remote","places":["Latin America"]}}'""")
            ads = conn.execute("SELECT id FROM jobs WHERE title='Data Engineer' ORDER BY id").fetchall()
        detail = pilot_client.get(f"/api/jobs/{ads[0]['id']}", headers=headers).json()
        assert [ad["id"] for ad in detail["alternate_postings"]] == [ads[1]["id"]]
    (alice_id, alice, acme), (bob_id, bob, _) = subscriptions
    assert pilot_client.put("/api/companies/cover", headers=alice, json={"name": acme, "covered": False}).status_code == 200
    for headers, expected in ((alice, 0), (bob, 2)):
        totals = pilot_client.get("/api/jobs/metadata?scope=queues", headers=headers).json()["totals"]
        assert totals["review"] == expected
    revisions = {row["workspace_id"]: row["revision"] for row in index_rows("SELECT * FROM inbox_revision")}
    boards.rows[BOARD].pop(0)
    crawl(12)
    for row in index_rows("SELECT * FROM inbox_revision WHERE workspace_id=ANY(%s)", [alice_id, bob_id]):
        assert row["revision"] == revisions[row["workspace_id"]] + (row["workspace_id"] == bob_id)

    # A result already selected from the shared crawl cannot enter Alice's workspace after unwatch.
    boards.rows[OTHER_BOARD] = [listing(4, absolute_url="https://job-boards.greenhouse.io/globex/jobs/4")]
    read_matches = index_store.match_postings

    def uncover_before_batch(conn, refs, *, lock=False):
        if lock:
            response = pilot_client.put("/api/companies/cover", headers=alice, json={"name": "Globex", "covered": False})
            assert response.status_code == 200
        return read_matches(conn, refs, lock=lock)

    monkeypatch.setattr(index_store, "match_postings", uncover_before_batch)
    assert pilot_client.put("/api/companies/cover", headers=alice, json={
        "name": "Globex", "url": OTHER_BOARD, "covered": True,
    }).status_code == 200
    with store.db(control=True) as conn:
        claimed = screening_runs.claim_run(conn, uuid4())
    worker.run_claimed(claimed)
    assert index_rows("SELECT count(*) AS n FROM rolewatch_index.openings WHERE title='Engineer 4'") == [{"n": 1}]
    assert index_rows("SELECT id FROM jobs WHERE title='Engineer 4'") == []


def test_cancelled_search_leaves_the_shared_refresh_wait(boards, monkeypatch):
    store.migrate(provision_local=True)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        index_store.watch_board(conn, "Acme", "greenhouse", BOARD, BOARD)
        store.enqueue_run(conn, "live")
    waiting, resume = Event(), Event()

    def wait(_seconds):
        waiting.set()
        assert resume.wait(5)

    monkeypatch.setattr(index_crawl, "sleep", wait)
    with store.db(control=True) as conn:
        run = screening_runs.claim_run(conn, uuid4())
    with ThreadPoolExecutor(max_workers=1) as pool, store.db(control=True) as locked:
        locked.execute("""SELECT pg_advisory_xact_lock(hashtextextended('watch:' || id, 0))
                          FROM rolewatch_index.sources WHERE url=%s""", (BOARD,))
        future = pool.submit(worker.run_claimed, run)
        try:
            assert waiting.wait(5)
            with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
                conn.execute("UPDATE runs SET state='cancelled' WHERE id=%s", (run["id"],))
        finally:
            resume.set()
        future.result(timeout=5)
        assert BOARD not in boards.reads


@pytest.mark.parametrize(("case", "saved_company"), [
    ("relist", "Acme"), ("relist", "Globex"), ("owned", "Acme"),
    ("listed", "Acme"), ("superseded", "Acme"),
])
def test_watched_repost_uses_current_board_evidence_and_respects_distinct_openings(boards, monkeypatch, case, saved_company):
    store.migrate(provision_local=True)
    monkeypatch.setenv("INDEX_TITLE_TRIAGE", "0")
    monkeypatch.setattr(index_match, "match", lambda *_args, **_kw: [])
    title = "Data Engineer"
    description = ("Build production data pipelines, investigate data quality incidents, and maintain reliable reporting for customers. "
                   "Design warehouse models and collaborate with finance, operations, and product teams to improve daily decisions.")
    boards.rows[BOARD] = [listing(2, title=title, content=description)]
    twice = case == "listed" or (case == "relist" and saved_company == "Acme")
    if twice:
        boards.rows[BOARD].append(listing(4, title=title, content=description))
    crawl()
    indexed, = index_postings("""SELECT opening_id,posting,description_digest FROM rolewatch_index.posting_versions
                                 WHERE posting->>'url'=%s""", ACME_JOB + "2")
    previous = indexed["posting"] | {"key": posting_key("greenhouse", BOARD, "1"), "url": ACME_JOB + "1", "company": saved_company}
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        run_id = store.enqueue_run(conn, "live")
        job, _ = ingest_fixture(conn, previous, {}, run_id)
        store.record_status(conn, job, "Submitted")
        store.add_source(conn, "Acme", "greenhouse", BOARD)
        if case == "listed":
            listed = indexed["posting"] | {"key": posting_key("greenhouse", BOARD, "4"), "url": ACME_JOB + "4"}
            ingest_fixture(conn, listed, {}, run_id)
    with store.db(control=True) as conn:
        group = indexed["opening_id"]
        alternate = list_posting(conn, OTHER_BOARD, index_posting(3, title=title, company="Globex"))
        assert index_store.merge_openings(conn, alternate, group, "model", {})
        conn.execute("""UPDATE rolewatch_index.openings SET current_version=(
            SELECT version FROM rolewatch_index.posting_versions WHERE opening_id=%s AND posting->>'company'='Globex')
            WHERE id=%s""", (group, group))
        conn.execute("UPDATE rolewatch_index.sources SET last_watched_read=now() WHERE url=%s", (BOARD,))
        if case == "owned":
            distinct = list_posting(conn, OTHER_BOARD, index_posting(4))
            conn.execute("INSERT INTO index_job_openings(workspace_id,job_id,opening_id) VALUES (%s,%s,%s)",
                         (LOCAL_WORKSPACE_ID, job, distinct))
        claimed = screening_runs.claim_run(conn, uuid4())
    if case == "superseded":
        triage = index_cascade._triage

        def newer_partial(*args):
            with store.db(control=True) as conn:
                conn.execute("""UPDATE rolewatch_index.sources SET
                             read_started_at=last_complete_read-interval '1 microsecond',last_read_complete=false
                             WHERE url=%s""", (BOARD,))
            return triage(*args)

        monkeypatch.setattr(index_cascade, "_triage", newer_partial)
    worker.run_claimed(claimed)
    link, = index_rows("SELECT job_id FROM index_job_openings WHERE opening_id=%s", group)
    assert (link["job_id"] == job) == (case == "relist")
    if twice:
        assert len(index_rows("SELECT DISTINCT job_id FROM index_job_openings")) == 2
    assert index_rows("SELECT url,status FROM jobs WHERE id=%s", job) == [{"url": previous["url"], "status": "Submitted"}]


def test_cancelling_a_search_does_not_hold_its_slot_or_stop_an_admitted_crawl(boards, monkeypatch):
    store.migrate(provision_local=True)
    started, release = Event(), Event()

    def collect(_source):
        started.set()
        assert release.wait(10)
        return []

    monkeypatch.setattr(index_crawl, "collect", collect)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        index_store.watch_board(conn, "Acme", "greenhouse", BOARD, BOARD)
        store.enqueue_run(conn, "live")
    with store.db(control=True) as conn:
        run = screening_runs.claim_run(conn, uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(worker.run_claimed, run, lambda claimed: pool.submit(
            copy_context().run, index_crawl.refresh_watched, claimed))
        try:
            assert started.wait(5)
            assert index_rows("""SELECT s.xact_start FROM pg_locks l JOIN pg_stat_activity s USING (pid)
                                 WHERE l.locktype='advisory' AND l.granted AND s.state='idle'
                                   AND s.datname=current_database()""") == [{"xact_start": None}]
            with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
                conn.execute("UPDATE runs SET state='cancelled' WHERE id=%s", (run["id"],))
            future.result(timeout=4)
        finally:
            release.set()
    assert index_rows("SELECT url FROM rolewatch_index.sources WHERE url=%s AND last_watched_read IS NOT NULL", BOARD)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("UPDATE sources SET watched=false")
        store.enqueue_run(conn, "live")
    with store.db(control=True) as conn:
        without_watches = screening_runs.claim_run(conn, uuid4())
    worker.run_claimed(without_watches, lambda _: pytest.fail("Search without watches joined the refresh pool"))


@pytest.mark.parametrize("kind", ["greenhouse", "workday"])
@pytest.mark.parametrize("legacy_open", [False, True])
def test_an_unlinked_watched_application_relists_under_its_saved_job(boards, monkeypatch, kind, legacy_open):
    store.migrate(provision_local=True)
    monkeypatch.setenv("INDEX_TITLE_TRIAGE", "0")
    monkeypatch.setattr(index_match, "match", lambda *_args, **_kw: [])
    board_url, job_url, key = BOARD, ACME_JOB + "2", "2"
    state = {"result": None, "partial": False}
    if kind == "workday":
        job_url = "https://acme.wd1.myworkdayjobs.com/en-US/Careers/job/Remote/Engineer_JR2-1"
        board, key = ats_lead(job_url)
        board_url = board["url"]

        def fetch(url, payload=None):
            result = state["result"]
            if isinstance(result, Exception):
                raise result
            listed = {row["id"] for row in result}
            if payload is not None:
                # The saved requisition is listed by ID only, so only its saved public route can recover it.
                rows = [{"bulletFields": ["JR2"]}] if 2 in listed else []
                rows += [{"externalPath": f"/job/Remote/Engineer_JR{n}"} for n in sorted(listed - {2})]
                return {"jobPostings": rows, "total": len(rows)}
            req = url.rsplit("_JR", 1)[-1].split("-", 1)[0]
            if state["partial"] and req == "3":
                raise HTTPError(url, 503, "Another detail is temporarily unavailable", None, None)
            if int(req) not in listed:
                raise HTTPError(url, 404, "Posting gone", None, None)
            return {"jobPostingInfo": {"jobReqId": f"JR{req}", "title": f"Engineer {req}", "canApply": True,
                                       "jobDescription": "Build pipelines.", "location": "Remote"}}

        monkeypatch.setattr(workday, "fetch_json", fetch)
    posting = index_posting(2, key=posting_key(kind, board_url, key), url=job_url)
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        index_store.watch_board(conn, "Private label", kind, board_url, board_url)
        board = conn.execute("SELECT id FROM sources WHERE url=%s", (board_url,)).fetchone()
        run_id = store.enqueue_run(conn, "live")
        job, _ = ingest_fixture(conn, posting, {}, run_id)
        record_presence(conn, board["id"], [job])
        if not legacy_open:
            record_absences(conn, board["id"])
        store.record_status(conn, job, "Submitted")
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (run_id,))
    before = index_rows("SELECT * FROM application_events ORDER BY id")
    listed = [listing(n) for n in (1, 2, 3)]
    still_open = {"status": None, "open": True}
    closed = {"status": "Closed", "open": False}
    assert posting_status(job) == (still_open if legacy_open else closed)
    remaining = [listed[0], listed[2]]
    reads = [(listed, still_open, False), (TimeoutError("temporarily unavailable"), still_open, False)]
    alternate = None
    if kind == "workday":
        if legacy_open:
            reads.insert(0, (remaining, closed, True))
            reads.insert(0, (remaining, still_open, True))
            alternate = ats_identity_key(posting_key(kind, board_url, "jr3"))
            with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
                store.remember_identities(conn, job, [alternate])
        reads.append((remaining, closed, True))
    reads.append((remaining, closed, False))
    for attempt, (result, expected, partial) in enumerate(reads):
        boards.rows[BOARD] = result
        state.update(result=result, partial=partial)
        with store.db(control=True) as conn:
            conn.execute("UPDATE rolewatch_index.sources SET last_watched_read=NULL WHERE url=%s", (board_url,))
            if partial:
                conn.execute("""UPDATE rolewatch_index.posting_presence SET detail_read_at=now()-interval '6 days'
                                WHERE posting_key LIKE '%%:jr3'""")
        with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
            if attempt == 1 and alternate:
                conn.execute("UPDATE jobs SET identity_keys=array_remove(identity_keys,%s) WHERE id=%s", (alternate, job))
            store.enqueue_run(conn, "live")
        with store.db(control=True) as conn:
            claimed = screening_runs.claim_run(conn, uuid4())
        worker.run_claimed(claimed)
        assert posting_status(job) == expected
        failed = partial or isinstance(result, Exception)
        assert index_rows("SELECT state,category FROM run_steps WHERE run_id=%s AND step_id='index_match'",
                          claimed["id"]) == [
            {"state": "partial", "category": "watched_board_unread"} if failed else {"state": "ok", "category": None},
        ]
        if partial:
            assert index_rows("""SELECT c.state FROM rolewatch_index.crawl_steps c
                                 JOIN rolewatch_index.sources s ON s.id=c.source_id WHERE s.url=%s
                                 ORDER BY c.run_id DESC LIMIT 1""", board_url) == [{"state": "partial"}]
        assert index_rows("SELECT * FROM application_events ORDER BY id") == before
        assert index_rows("SELECT id,url FROM jobs WHERE status='Submitted'") == [{"id": job, "url": posting["url"]}]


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
        capped.setattr(graph, "invoke_openai", Mock(side_effect=limit))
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
