from tests.search_fixtures import ingest_fixture, new_workspace

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import ANY, Mock
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from openai import APIStatusError, RateLimitError
from psycopg.types.json import Jsonb

from rolewatch.criteria import criteria_from
from rolewatch import (ai_route, api, api_jobs, api_matching, description_facts, graph, index_cascade, index_match, index_openings,
                       index_sources, index_store, index_version, index_work, job_store, migrations, paid_usage,
                       screening_runs, stops, store, worker, workspace_store)
from rolewatch.ai_steps import digests, reading_digests
from rolewatch.boards.application import Form
from rolewatch.boards.facts import board_facts
from rolewatch.config import INDEX_WORKSPACE_ID, LOCAL_SUBJECT, LOCAL_WORKSPACE_ID
from rolewatch.eligibility import Settings, check
from rolewatch.evals.targets import index_match as match_target
from rolewatch.evals.targets.index_match import backtest
from rolewatch.posting_facts import Claim, Fact, PostingFacts, WorkOption
from rolewatch.queues import ON_BOARD
from rolewatch import index_facts, read_reuse, title_triage
from tests.index_fixtures import (
    ACME_JOB, BOARD, SLOT, crawl, index_posting, index_postings, index_rows, list_posting, listing,
)


def scan_keys(conn, opening_ids=None):
    with store.db(control=True) as registry:
        scan_id = index_work.start_location_keys_scan(registry)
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
    previous = "f" * 64, reading_digests([step])[step] if compatible_reading else "0" * 64
    if not compatible_reading:
        monkeypatch.setitem(read_reuse.KEPT, step, (read_reuse.Kept("f" * 64),))
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    with store.db(control=True) as conn:
        list_posting(conn, BOARD, posting)
        store.save_posting_facts(previous[0], key, PostingFacts(), (previous[1], reply), conn=conn)
        store.save_posting_facts(location, index_store.location_digest(posting, index_version.read_board_facts("greenhouse", posting)), PostingFacts(), conn=conn)
    settings = Settings(residence="BR", work_arrangements=["remote"])
    assert len(index_match.match(None, {}, settings).postings) == 1

    # The index carries it to the current digest without a model read, so the requirement excludes the opening.
    with store.db(control=True) as conn:
        uncarried = read_reuse.uncarried(conn, step)
    assert index_facts.carry_reads(step, uncarried) == 1
    with store.db(control=True) as conn:
        assert read_reuse.uncarried(conn, step) == {}
        row = conn.execute("SELECT reading FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                           (bytes.fromhex(detail), bytes.fromhex(key))).fetchone()
    assert row["reading"] == {name: value for name, value in reply.items() if name != "primary_work"}
    assert index_match.match(None, {}, settings).postings == []


def test_matching_drops_a_level_below_the_targets_unless_the_title_states_a_wanted_one(boards, monkeypatch):
    _, detail = index_match.fact_steps()
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    entry = Claim(value="entry", source="description", ref="description", quote="An entry-level role.")
    with store.db(control=True) as conn:
        for number, title in enumerate(("Data Engineer", "Senior Data Engineer")):
            posting = index_posting(number, title=title, description=entry.quote)
            list_posting(conn, BOARD, posting)
            store.save_posting_facts(detail, description_facts.read_key(posting), PostingFacts(role_level=Fact(claims=[entry])),
                                     conn=conn)
    found = index_match.match(None, {}, Settings(target_levels=["senior"])).postings
    assert [match["posting"]["title"] for match in found] == ["Senior Data Engineer"]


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
        index_sources.register_source(conn, "ashby", ashby, "Acme", "workspace")
        excluded_id = list_posting(conn, BOARD, excluded)
        tagged_id = list_posting(conn, ashby, tagged)
        unknown_id = list_posting(conn, BOARD, index_posting(3, title="Engineer 3"))
        conn.execute("INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts) "
                     "VALUES (decode(%s,'hex'),decode(%s,'hex'),%s)",
                     (digests([step])[step], index_store.location_digest(excluded, index_version.read_board_facts("greenhouse", excluded)),
                      Jsonb(PostingFacts(work_options=Fact(claims=[quoted])).model_dump(mode="json"))))

    def without_embeddings(conn):
        order = index_match.ordered_candidates(conn, (), settings)
        return [opening for opening, _ in order]

    monkeypatch.setattr(index_match, "MATCH_PAGE", 1)
    monkeypatch.setattr(index_match, "MATCH_CANDIDATES", 2, raising=False)
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        assert [row["id"] for row in index_match.match(LOCAL_WORKSPACE_ID, {}, settings).postings] == [tagged_id, unknown_id]
    # The openings the match kept without a location read wait for a screening, so it asks the index for no read.
    location = digests([step])[step]
    assert not index_rows("SELECT 1 FROM rolewatch_index.read_demand")
    with store.db(control=True) as conn:
        store.save_posting_facts(location, index_store.location_digest(tagged, index_version.read_board_facts("ashby", tagged)), PostingFacts(), conn=conn)
    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        assert [row["id"] for row in index_match.match(LOCAL_WORKSPACE_ID, {}, settings).postings] == [unknown_id]
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.location_keys WHERE opening_id=%s", (tagged_id,))
        conn.execute("DELETE FROM rolewatch_index.saved_facts "
                     "WHERE step_digest=decode(%s,'hex') AND read_digest=decode(%s,'hex')",
                     (location, index_store.location_digest(tagged, index_version.read_board_facts("ashby", tagged))))
    # Once the facts scan saves location keys, the read opening is left out before ranking. Keys from
    # before a newer saved read are ignored until a scan recomputes them.
    with store.db(control=True) as conn:
        assert index_work.save_location_keys(conn, settled_scan(conn, [excluded_id]))
        assert conn.execute("SELECT snapshot_xmin = '0'::xid8 AS partial FROM rolewatch_index.location_keys_scan"
                            ).fetchone()["partial"]
        assert without_embeddings(conn) == [tagged_id, unknown_id]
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
            assert (excluded_id in [row["id"] for row in index_match.match(LOCAL_WORKSPACE_ID, {}, settings).postings]) == kept
        with store.db(control=True) as conn:
            index_work.save_location_keys(conn, settled_scan(conn))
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
            index_work.save_location_keys(scan, stale)
    with store.db(control=True) as conn:
        assert without_embeddings(conn) == sorted([excluded_id, tagged_id, unknown_id])
        # The next scan sees the read and keeps the opening for Brazil.
        keys = scan_keys(conn)
        index_work.save_location_keys(conn, keys)
        assert without_embeddings(conn) == sorted([excluded_id, tagged_id, unknown_id])
    # A slow scan reads the US-only facts. Newer scans start, see the Brazil read, and publish, so the slow scan's
    # keys are discarded instead of hiding the opening.
    detail = index_match.fact_steps()[1]
    with store.db(control=True) as conn:
        conn.execute("DELETE FROM rolewatch_index.location_keys")
        conn.execute("DELETE FROM rolewatch_index.saved_facts WHERE step_digest=%s", (bytes.fromhex(detail),))
    with store.db(control=True) as conn:
        slow = scan_keys(conn, [excluded_id])
    assert [row[0] for row in slow.rows] == [excluded_id]
    with store.db(control=True) as conn:
        store.save_posting_facts(detail, description_facts.read_key(excluded),
                                 PostingFacts(work_options=Fact(claims=[brazil])), conn=conn)
    for _ in range(2):
        with store.db(control=True) as conn:
            assert index_work.save_location_keys(conn, scan_keys(conn))
    with store.db(control=True) as conn:
        assert not index_work.save_location_keys(conn, slow)
        assert without_embeddings(conn) == sorted([excluded_id, tagged_id, unknown_id])


@pytest.fixture
def match_search(boards, monkeypatch):
    migrations.migrate(provision_local=True)
    boards.rows[BOARD] = [listing(1), listing(2), listing(3)]
    crawl()

    def query(*_):
        call = paid_usage.reserve_call("embedding", Decimal("0.002"))
        paid_usage.record_usage(call, input_tokens=10, estimated_dollars=Decimal("0.001"))
        return []

    monkeypatch.setattr(index_match, "query_vectors", query)
    monkeypatch.setattr(worker, "SCREENING_GRAPH",
                        SimpleNamespace(invoke=lambda *_args, **_kw: {"result": {"outcome": "strong"}}))
    profile = {"facts": [], "criteria": {"titles": ["Engineer"], "skills": ["Build pipelines"], "residence": "BR"}}

    def run(scheduled_for=None):
        with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
            conn.execute("UPDATE profile SET data=%s", (Jsonb(profile),))
            run_id = (workspace_store.enqueue_run(conn, "search") if scheduled_for is None else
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
    refresh = run(SLOT)
    screen_inline.assert_not_called()
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        assert conn.execute("SELECT state,worker_id FROM runs WHERE id=%s", (refresh,)).fetchone() == {
            "state": "screening", "worker_id": None,
        }
        assert conn.execute("UPDATE assessments SET attempts=1 WHERE run_id=%s", (refresh,)).rowcount == 3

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
        assert (first["run_id"], first["attempt"], first["priority_requested"]) == (refresh, 2, True)
        assert first["background"] is True
        (second,) = screening_runs.claim_assessments(conn, uuid4(), slots=1)
        assert second["background"] is True
    ranked = SimpleNamespace(invoke=Mock(return_value={"result": {"outcome": "strong", "preference_score": 84}}))
    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        worker.assess(first, ranked)
    ranked.invoke.assert_called_once()
    assert first["job_id"] in {job["id"] for job in client.get("/api/jobs/browse?queue=review").json()["jobs"]}


def test_a_billing_refusal_holds_the_accounts_queued_checks(match_search, monkeypatch):
    run, profile, screen = match_search
    monkeypatch.setattr(index_cascade, "title_triage_enabled", lambda: False)
    run()
    assert len(screen()) == 3
    profile["criteria"]["skills"] = ["Design event pipelines"]
    refresh = run(SLOT)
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
    assert client.get("/api/matching").json()["checking"] == {"count": 3, "delay": "billing", "resumes_at": None}
    with store.db(control=True) as conn:
        assert not screening_runs.claim_assessments(conn, uuid4())
        conn.execute("UPDATE assessments SET retry_at=now() WHERE retry_at IS NOT NULL")
    resumed = screen()
    assert len(resumed) == 3 and all(task["recheck"] and task["run_id"] == refresh for task in resumed)
    assert {task["attempt"] for task in resumed} == {paid["attempt"]}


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
    index_facts.settle_locations()
    assert len(index_rows("SELECT 1 FROM rolewatch_index.saved_facts WHERE step_digest=%s",
                          bytes.fromhex(index_match.fact_steps()[0]))) == 2
    assert index_facts.refresh_location_keys()
    monkeypatch.setattr(title_triage, "read_titles", lambda *_: (set(), {}))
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
    # "Applicants only" invites applicants from there, so the area stands.
    monkeypatch.setattr(description_facts, "invitations", lambda _posting, facts: facts)
    run()
    assert len(screen()) == 5
    jobs = TestClient(api.app).get("/api/jobs/browse?queue=review").json()["jobs"]
    assert sorted((job["title"], job["fit"]["location"]) for job in jobs) == [
        ("Data Engineer", "eligible"), ("Engineer 2", "eligible"), ("Engineer 3", "unknown")]
    assert next(job["work_location"] for job in jobs if job["title"] == "Engineer 2") == {
        "arrangement": "remote", "places": ["Brazil"], "posted": False}
    # A new search reuses those reads before ranking, including keys computed before either read existed.
    assert index_facts.refresh_location_keys()
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    kept = index_match.match(None, {}, Settings(residence="BR", work_arrangements=["remote"])).postings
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
    monkeypatch.setattr(title_triage, "read_titles", unexpected)
    monkeypatch.setattr(worker, "SCREENING_GRAPH", SimpleNamespace(invoke=unexpected))
    with store.db(control=True) as conn:
        conn.execute("""INSERT INTO rolewatch_index.embeddings (text_digest,model,embedding)
            SELECT DISTINCT embedding_key,%s,%s::halfvec FROM rolewatch_index.posting_versions""",
            (index_match.embedding_model(), index_match.vector_text(vector)))
    postings = index_rows("""SELECT o.id,v.id AS version_id,v.posting,encode(v.location_digest,'hex') AS location_digest FROM rolewatch_index.openings o
                              JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id ORDER BY o.id""")
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("UPDATE profile SET data=%s", (Jsonb(profile),))
        found = workspace_store.enqueue_run(conn, "search")
        with store.db(control=True) as index:
            matched = index_work.match_postings(index, [(row["id"], row["version_id"]) for row in postings])
        applied, restored, weak = [job_store.ingest_posting(conn, row, profile, found)[0] for row in matched]
        job_store.record_status(conn, applied, "Submitted")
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
        index_work.save_location_keys(conn, settled_scan(conn))
        conn.execute("""DELETE FROM rolewatch_index.embeddings WHERE text_digest IN (
                        SELECT embedding_key FROM rolewatch_index.posting_versions WHERE opening_id=%s)""",
                     (postings[2]["id"],))

    hydrate = Mock(wraps=index_work.match_postings)
    monkeypatch.setattr(index_work, "match_postings", hydrate)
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

    brief = criteria_from(profile)
    settings = Settings(residence="BR")
    expected = [(postings[i]["id"], postings[i]["version_id"]) for i in (0, 2)]
    with store.bind_workspace(LOCAL_WORKSPACE_ID):
        for workspace, refs in ((LOCAL_WORKSPACE_ID, expected[1:]), (None, expected)):
            hydrate.reset_mock()
            rows = index_match.match(workspace, brief, settings, limit=2).postings
            assert [(row["id"], row["version_id"]) for row in rows] == refs
            hydrate.assert_called_once_with(ANY, refs)
    assert index_rows("SELECT opening_id FROM rolewatch_index.read_demand") == []

    monkeypatch.setattr(index_match, "query_vectors", unexpected)
    panel = {"version": match_target.DECISIONS_VERSION, "workspace": str(LOCAL_WORKSPACE_ID),
             # An imported application is found by its job, and a case whose job is gone by its posting.
             "cases": [{"id": applied, "posting": {**postings[0]["posting"], "key": "tracker:1"}, "label": "consider"},
                       {"id": "gone", "posting": postings[2]["posting"], "label": "skip"}]}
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
    assert index_store.refresh_board_facts() == (3, 3)
    assert len(screen()) == 3
    assert index_rows("SELECT state,count(*) AS n FROM assessments GROUP BY state ORDER BY state") == [
        {"state": "queued", "n": 3}, {"state": "superseded", "n": 3},
    ]
    assert len(screen()) == 3
    assert index_rows("SELECT count(*) AS n FROM assessments WHERE state='complete'") == [{"n": 3}]


def test_live_match_screens_index_only_jobs_and_reuses_assessments(boards, match_search, monkeypatch):
    run, profile, screen = match_search
    title_batches = []

    def unavailable(batch, _brief):
        title_batches.append(batch)
        raise TimeoutError

    monkeypatch.setattr(title_triage, "read_titles", unavailable)
    posting, = index_postings("""SELECT v.posting,v.description_digest FROM rolewatch_index.posting_versions v
                                  JOIN rolewatch_index.openings o ON o.id=v.opening_id WHERE o.title='Engineer 1'""")
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        board_run = workspace_store.enqueue_run(conn, "search")
        job_id, queued = ingest_fixture(conn, posting["posting"], profile, board_run)
        assert queued
        screening_runs.settle_run(conn, board_run, collected=True)
    run()
    assert index_rows("SELECT count(*) AS n FROM jobs") == [{"n": 3}]
    assert index_rows("""SELECT count(*) AS n FROM assessments WHERE input->'posting' ? 'index_board_version'
                         AND NOT input->'posting' ? 'board_facts'""") == [{"n": 3}]
    assert index_rows("SELECT id FROM jobs WHERE title='Engineer 1'") == [{"id": job_id}]
    assert len(screen()) == 3
    assert index_rows("SELECT DISTINCT state,result->>'outcome' AS outcome FROM assessments") == [
        {"state": "complete", "outcome": "strong"},
    ]
    # A covered-only job becomes ranked on a repeat match. Only the other job with a new card needs ingestion.
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("UPDATE jobs SET ranked=false WHERE id=%s", (job_id,))
    other, = index_rows("SELECT id,current_version FROM jobs WHERE title='Engineer 2'")
    published = "2026-12-03T00:00:00+00:00"
    # The metadata gives the posting a new board version without adding screening facts.
    boards.rows[BOARD][1] = listing(2, first_published=published,
                                    metadata=[{"name": "Job category", "value": "Engineering"}])
    crawl(hours=12)
    with monkeypatch.context() as reuse:
        reuse.setattr(job_store, "ingest_posting", ingest := Mock(wraps=job_store.ingest_posting))
        run()
        ingest.assert_called_once()
        with store.bind_workspace(LOCAL_WORKSPACE_ID):
            assert api_jobs.detail(other["id"])["posted_at"].isoformat() == published
        assert index_rows("SELECT current_version FROM jobs WHERE id=%s", other["id"]) == [
            {"current_version": other["current_version"]},
        ]
        ingest.reset_mock()
        # Make old board snapshots unavailable before changing a display-only preference.
        with store.db(control=True) as conn:
            conn.execute("""UPDATE assessments SET input=jsonb_set(input,'{posting,index_board_version}',%s)
                            WHERE input->'posting' ? 'index_board_version'""", (Jsonb("0" * 64),))
        profile["criteria"]["pay_period"] = "monthly"
        run()
        ingest.assert_not_called()
    assert index_rows("SELECT ranked FROM jobs WHERE id=%s", job_id) == [{"ranked": True}]
    assert index_rows("SELECT count(*) AS n FROM assessments") == [{"n": 3}]
    assert title_batches == [["Engineer 2", "Engineer 3"]]

    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        job_store.record_status(conn, job_id, "Decided not to apply")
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
        assert index_openings.merge_openings(conn, second["id"], first["id"], "model", {})
    assert index_rows(f"SELECT title FROM jobs j WHERE {ON_BOARD} ORDER BY title") == [
        {"title": "Engineer 1"}, {"title": "Engineer 3"},
    ]


def test_live_match_refreshes_a_registry_name_without_replacing_the_assessment(match_search, monkeypatch):
    run, _, screen = match_search
    monkeypatch.setenv("INDEX_TITLE_TRIAGE", "0")
    with store.db(control=True) as conn:
        conn.execute("INSERT INTO rolewatch_index.employers(key,name,quality) VALUES ('acme','Acme',1)")
        conn.execute("""UPDATE rolewatch_index.openings SET employer_key='acme',signed_version_id=current_version_id
                        WHERE title='Engineer 1'""")
    run()
    assert len(screen()) == 3

    client = TestClient(api.app)
    job = next(j for j in client.get("/api/jobs/browse?queue=review").json()["jobs"] if j["title"] == "Engineer 1")
    assert job["company"] == "Acme"
    for name in ("Acme Engineering", "Acme"):
        with store.db(control=True) as conn:
            conn.execute("UPDATE rolewatch_index.employers SET name=%s WHERE key='acme'", (name,))
        run()
        changed = next(j for j in client.get("/api/jobs/browse?queue=review").json()["jobs"] if j["id"] == job["id"])
        assert (changed["company"], changed["version"]) == (name, job["version"])
        assert client.get(f"/api/jobs/{job['id']}").json()["company"] == name
    assert index_rows("SELECT count(*) AS n FROM assessments") == [{"n": 3}]


def test_a_search_holds_only_the_openings_of_the_batch_it_saves(match_search, monkeypatch):
    run, _, _ = match_search
    monkeypatch.setattr(index_cascade, "SAVE_BATCH_SIZE", 1)
    original, locked = job_store.ingest_posting, []

    def ingest(conn, opening, *args, **kwargs):
        # A crawl write to every other matched opening goes through while this batch saves.
        with psycopg.connect(store.database_url(), autocommit=True) as other:
            locked.append(len(other.execute("""SELECT id FROM rolewatch_index.openings WHERE id<>%s
                                               FOR UPDATE NOWAIT""", (opening["id"],)).fetchall()))
        return original(conn, opening, *args, **kwargs)

    monkeypatch.setattr(job_store, "ingest_posting", ingest)
    run()
    assert locked == [2, 2, 2]


def test_a_save_batch_locks_openings_in_crawl_order_and_preserves_rank(match_search, monkeypatch):
    run, _, _ = match_search
    ingest = Mock(wraps=job_store.ingest_posting)
    monkeypatch.setattr(job_store, "ingest_posting", ingest)
    monkeypatch.setenv("INDEX_TITLE_TRIAGE", "0")
    with ThreadPoolExecutor(max_workers=1) as pool, store.db(control=True) as writer:
        first, second = [row["id"] for row in writer.execute(
            "SELECT id FROM rolewatch_index.openings ORDER BY id LIMIT 2")]
        monkeypatch.setattr(index_match, "ordered_candidates", lambda *_: iter(((second, None), (first, None))))
        writer.execute("SELECT id FROM rolewatch_index.openings WHERE id=%s FOR UPDATE", (first,))
        saved = pool.submit(run)
        with psycopg.connect(store.database_url(), autocommit=True) as observer:
            deadline = monotonic() + 5
            while not observer.execute("""SELECT EXISTS (SELECT FROM pg_stat_activity
                WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid)))""",
                (writer.info.backend_pid,)).fetchone()[0]:
                assert not saved.done() and monotonic() < deadline, "Matching did not reach the held opening"
                sleep(0.02)
        # The matching batch must be waiting on the first opening without holding the second.
        writer.execute("SELECT id FROM rolewatch_index.openings WHERE id=%s FOR UPDATE NOWAIT", (second,))
    assert index_rows("SELECT state,seen FROM run_steps WHERE run_id=%s AND step_id='index_match'", saved.result()) == [
        {"state": "ok", "seen": 2}]
    assert [call.args[1]["id"] for call in ingest.call_args_list] == [second, first]


@pytest.mark.parametrize("covered_by", ["key", "board"])
def test_covering_a_company_brings_its_openings_below_the_ranking_cut(match_search, monkeypatch, covered_by):
    run, _, _ = match_search
    monkeypatch.setenv("MATCH_CANDIDATES", "2")
    monkeypatch.setenv("INDEX_TITLE_TRIAGE", "0")
    run()
    assert index_rows("SELECT ranked,count(*) AS n FROM jobs GROUP BY ranked") == [{"ranked": True, "n": 2}]
    with store.db(control=True) as conn:
        list_posting(conn, BOARD, index_posting(9, title="Don’t see what you’re looking for?"))  # Never a match.
        other = new_workspace("user_other")
        conn.execute("UPDATE rolewatch_index.openings SET employer_key='acme'")
        conn.execute("""INSERT INTO covered_companies(workspace_id,key,name,source_id)
                        SELECT %s,%s,'Acme',CASE WHEN %s THEN id END FROM rolewatch_index.sources WHERE url=%s""",
                     (LOCAL_WORKSPACE_ID, "acme" if covered_by == "key" else "elsewhere", covered_by == "board", BOARD))
    run()

    def on_board():
        return index_rows(f"SELECT j.ranked,{ON_BOARD} AS shown FROM jobs j ORDER BY j.ranked")
    assert on_board() == [{"ranked": False, "shown": True}, *[{"ranked": True, "shown": True}] * 2]
    with store.db(control=True) as conn:
        conn.execute("UPDATE covered_companies SET workspace_id=%s", (other,))
    assert [row["shown"] for row in on_board()] == [False, True, True]


@pytest.mark.parametrize(("outcome", "step_state", "seen", "scheduled"), [
    ("empty", "ok", 0, 0),
    ("cut", "error", 0, 0),
    ("partial", "partial", 1, 1),
    ("after_success", "error", 0, 0),
    ("blocked", "error", 1, 0),
])
def test_search_status_reflects_ranking_deadline(match_search, monkeypatch, outcome, step_state, seen, scheduled):
    run, _, screen = match_search
    monkeypatch.setenv("INDEX_TITLE_TRIAGE", "0")
    client = TestClient(api.app)
    previous = None

    def status():
        response = client.get("/api/matching")
        assert response.status_code == 200
        return response.json()

    if outcome == "after_success":
        run()
        assert len(screen()) == 3
        previous = status()["updated_at"]
        assert previous is not None

    original = index_match.ordered_candidates

    def rank(*args):
        if outcome == "empty":
            return
        if outcome in ("partial", "blocked"):
            yield next(original(*args))
        raise index_match.RankingCut

    monkeypatch.setattr(index_match, "ordered_candidates", rank)
    if outcome == "blocked":
        match = index_match.match

        def match_then_block(*args, **kwargs):
            result = match(*args, **kwargs)
            candidate, = result.postings
            response = client.put("/api/companies/block", json={"name": candidate["posting"]["company"], "blocked": True})
            assert response.status_code == 200
            return result

        monkeypatch.setattr(index_match, "match", match_then_block)

    run_id = run()
    assert len(screen()) == scheduled
    reason = None if outcome == "empty" else "timeout"
    assert index_rows(
        "SELECT state,seen,error,category FROM run_steps WHERE run_id=%s AND step_id='index_match'", run_id,
    ) == [{"state": step_state, "seen": seen, "error": reason, "category": reason}]
    finished, = index_rows("SELECT state,finished_at FROM runs WHERE id=%s", run_id)
    assert finished["state"] == ("complete" if outcome == "empty" else "partial")
    current = status()
    assert current["onboarding"]["search_completed"] is (step_state != "error" or previous is not None)
    if step_state == "error":
        assert current["updated_at"] == previous
    else:
        assert datetime.fromisoformat(current["updated_at"]) == finished["finished_at"]
    if outcome == "blocked":
        assert not index_rows("SELECT id FROM jobs")


@pytest.mark.parametrize("rank_error", ["timeout", "rate_limited", "openai_billing"])
def test_live_index_failure_settles_partial_and_records_the_stop(match_search, monkeypatch, rank_error):
    run, _, _ = match_search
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
                    pool.submit(run).result(timeout=4)
                    run_id = pool.submit(run).result(timeout=4)
                    with pytest.raises(psycopg.errors.QueryCanceled):
                        stops.publish_ranking_failures()
                assert index_rows("SELECT count(*) AS n FROM runs WHERE pending_ranking_stops<>'{}'") == [{"n": 2}]
                assert not sender.called
        else:
            run_id = run()
    assert index_rows("SELECT state FROM runs WHERE id=%s", run_id) == [{"state": "partial"}]
    assert index_rows("SELECT state,seen,error FROM run_steps WHERE run_id=%s AND step_id='index_match'", run_id) == [
        {"state": "error", "seen": 0, "error": rank_error},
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
            conn.execute("""UPDATE rolewatch_index.openings o SET current_version_id=p.version_id
                            FROM rolewatch_index.posting_presence p
                            WHERE o.id=%s AND p.opening_id=o.id AND p.posting_key LIKE '%%:2'""", (older,))
    run()
    prior, = index_rows("SELECT id FROM jobs WHERE opening_id=%s", older)
    with store.db(control=True) as conn:
        assert index_openings.unmerge_opening(conn, newer)
    run()
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        links = {row["opening_id"]: row["id"] for row in conn.execute(
            "SELECT opening_id,id FROM jobs WHERE opening_id=ANY(%s)", ([older, newer],))}
        assert links[older] != links[newer]
        owned = newer if newer_representative else older
        assert links[owned] == prior["id"]
        job_store.record_status(conn, links[owned], "Submitted")
        assert index_work.decided_openings(conn) == [owned]
        assert conn.execute("""SELECT bool_and(j.live=(o.state='open')) AS agree
                               FROM jobs j JOIN rolewatch_index.openings o ON o.id=j.opening_id""").fetchone()["agree"]


def test_a_crawl_refreshes_review_and_applications_when_openings_close_or_reopen(match_search, boards, monkeypatch):
    run, _, screen = match_search
    monkeypatch.setenv("INDEX_TITLE_TRIAGE", "0")
    run()
    assert len(screen()) == 3
    unrelated = new_workspace("user_unrelated")
    job, = index_rows("SELECT id FROM jobs WHERE title='Engineer 1'")
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        job_store.record_status(conn, job["id"], "Submitted")

    def browse(queue, workspace=LOCAL_WORKSPACE_ID):
        with store.bind_workspace(workspace):
            jobs = api_jobs.browse_jobs(10, 0, "recommended",
                                        api_jobs.job_filters(status=[], title=[], place=[], queue=queue))
            status = api_matching.matching_status()
        assert jobs["inbox_revision"] == status["inbox_revision"]
        return int(status["inbox_revision"]), {job["title"]: job["posting_status"] for job in jobs["jobs"]}

    initial, _ = browse("review")
    assert browse("applications") == (initial, {"Engineer 1": None})
    unrelated_before = browse("review", unrelated)
    boards.rows[BOARD] = [listing(2), listing(3)]
    crawl(12)
    assert browse("applications") == (initial + 1, {"Engineer 1": "Closed"})
    boards.rows[BOARD] = OSError("Board unavailable")
    crawl(24)
    assert browse("applications") == (initial + 1, {"Engineer 1": "Closed"})
    # One transaction reopens the saved application and removes a different job from review.
    boards.rows[BOARD] = [listing(1), listing(3)]
    crawl(36)
    assert browse("applications") == (initial + 2, {"Engineer 1": None})
    assert browse("review") == (initial + 2, {"Engineer 3": None})
    assert browse("review", unrelated) == unrelated_before


def test_a_resumed_run_keeps_its_committed_index_match(match_search, monkeypatch):
    _, profile, _ = match_search
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn:
        conn.execute("UPDATE profile SET data=%s", (Jsonb(profile),))
        run_id = workspace_store.enqueue_run(conn, "search")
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
