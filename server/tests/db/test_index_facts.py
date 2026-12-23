from concurrent.futures import CancelledError
from unittest.mock import Mock

import pytest

from rolewatch import description_facts, index_match, index_store, index_version, index_work, read_reuse, stops, store
from rolewatch import index_facts
from rolewatch.index_facts import _check_apart as check_apart
from rolewatch.ai_steps import digests, reading_digests
from rolewatch.eligibility import Settings
from rolewatch.posting_facts import ApplicationRequirement, Claim, Fact, PostingFacts
from tests.index_fixtures import BOARD, crawl, index_posting, index_rows, list_posting, listing


@pytest.fixture(autouse=True)
def background_ceiling(monkeypatch):
    monkeypatch.setenv("INFERENCE_DAILY_USD", "4")  # Index work may hold $3 a day.


@pytest.fixture
def model_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")


def current_versions():
    return index_rows("""SELECT o.id,encode(v.location_digest,'hex') AS location_digest
                         FROM rolewatch_index.openings o
                         JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
                         ORDER BY o.id""")


def test_code_checks_every_unread_location_without_a_budget_or_a_model(boards, monkeypatch):
    """A clear location settles, an earlier read the reader still holds carries, and a version that needs the model
    is left for the first screening that reaches it."""
    monkeypatch.setenv("INFERENCE_DAILY_USD", "0")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(description_facts, "extract", lambda *_: pytest.fail("Bought an index read"))
    step = description_facts.LOCATION_STEP
    location = digests([step])[step]
    boards.rows[BOARD] = [
        listing(1, content="Remote position building data pipelines."),
        listing(2, location={"name": "Remote - Brazil"}, content="Build and maintain our search platform."),
        listing(3, content="This position is remote within the United States only."),
    ]
    crawl()
    paid, clear, carried = current_versions()
    with store.db(control=True) as conn:
        store.save_posting_facts("0" * 64, carried["location_digest"], PostingFacts(),
                                 (reading_digests([step])[step], {"work_options": []}), conn=conn)
    assert not index_facts.poll_index_facts(select=True)
    settled = {clear["location_digest"], carried["location_digest"]}
    assert {row["read_digest"] for row in index_rows(
        "SELECT encode(read_digest,'hex') AS read_digest FROM rolewatch_index.saved_facts WHERE step_digest=%s",
        bytes.fromhex(location))} == settled
    assert {row["opening_id"] for row in index_rows("SELECT opening_id FROM rolewatch_index.location_keys")} == {
        clear["id"], carried["id"]}
    report, = index_rows("SELECT summary->'description_facts' AS facts FROM rolewatch_index.crawl_runs")
    assert report["facts"] == {"open": 3}

    # The next check loads nothing: every version was checked and none changed.
    with monkeypatch.context() as checked:
        checked.setattr(index_work, "postings_for_facts", lambda *_, **__: pytest.fail("Checked a version again"))
        assert not index_facts.poll_index_facts(select=True)

    # A board reader change saves only the facts that differ, under a new read key, so code checks that version again.
    saved = "SELECT opening_id,facts,xmin::text FROM rolewatch_index.posting_versions ORDER BY 1"
    before = index_rows(saved)
    text, = index_rows("SELECT title FROM rolewatch_index.openings WHERE id=%s", clear["id"])
    revised = PostingFacts(employer=Fact(claims=[Claim(value="Acme Inc.", source="board_field", ref="company", quote="Acme")]))
    read_facts = index_version.read_board_facts
    monkeypatch.setattr(index_version, "BOARD_FACTS_REVISION", "updated-reader")
    monkeypatch.setattr(index_version, "read_board_facts", lambda kind, posting: (
        revised.model_dump(mode="json") if posting["title"] == text["title"] else read_facts(kind, posting)))
    monkeypatch.setattr(index_store, "BOARD_FACTS_PAGE", 1)
    index_store.activate_board_facts_reader()
    # A pass a deploy cuts short resumes at the version it reached.
    with monkeypatch.context() as stopping:
        stopping.setattr(index_store, "check_worker_stopping", Mock(side_effect=[None, CancelledError]))
        with pytest.raises(CancelledError):
            index_store.refresh_board_facts()
    assert index_store.refresh_board_facts()[0] == 2
    assert [new["opening_id"] for old, new in zip(before, index_rows(saved)) if old != new] == [clear["id"]]
    assert index_rows("SELECT DISTINCT opening_id FROM rolewatch_index.opening_work WHERE job='locations'") == [{"opening_id": clear["id"]}]
    # Its old location keys, which could hide it from a search, go before that check reads it again.
    index_facts.catch_up_location_keys()
    assert index_rows("SELECT opening_id FROM rolewatch_index.location_keys") == [{"opening_id": carried["id"]}]


def test_index_jobs_read_only_the_openings_that_changed(boards, monkeypatch):
    """Each change queues its opening, and working the queue leaves what a pass over the whole index would."""
    location, detail = index_match.fact_steps()
    queued = "SELECT DISTINCT opening_id FROM rolewatch_index.opening_work WHERE job='location_keys' ORDER BY 1"
    first, second, third = (listing(number, location={"name": "Remote - Brazil"}) for number in (1, 2, 3))

    def settle():
        assert not index_facts.poll_index_facts(select=True)
        assert not index_rows(queued)
        assert index_rows("SELECT opening_id,version_id FROM rolewatch_index.location_keys ORDER BY 1") == index_rows(
            "SELECT id AS opening_id,current_version_id AS version_id FROM rolewatch_index.openings WHERE state='open' ORDER BY 1")
        assert index_rows("SELECT opening_id,version_id,embedding_key FROM rolewatch_index.open_postings ORDER BY 1") == index_rows(
            """SELECT v.opening_id,v.id AS version_id,v.embedding_key FROM rolewatch_index.openings o
               JOIN rolewatch_index.posting_versions v ON v.id=o.current_version_id
               WHERE o.state='open' ORDER BY 1""")

    boards.rows[BOARD] = [first, second, third]
    crawl()
    one, two, three = (row["id"] for row in current_versions())
    settle()

    # One closes and one gets a new version. The unchanged one is left alone.
    boards.rows[BOARD] = [second, third | {"content": "Own the search platform."}]
    crawl(12)
    assert index_rows(queued) == [{"opening_id": one}, {"opening_id": three}]
    settle()

    # One reopens, and a detail read bought meanwhile reaches the unchanged one.
    boards.rows[BOARD].append(first)
    crawl(24)
    text, = index_rows("SELECT encode(read_digest,'hex') AS read_digest FROM rolewatch_index.posting_versions WHERE opening_id=%s", two)
    store.save_posting_facts(detail, text["read_digest"], PostingFacts())
    settle()

    # New rules recompute every opening's keys and write only those that differ. A change made while the scan reads
    # stays queued.
    saved_keys = "SELECT k.*,k.xmin::text AS written FROM rolewatch_index.location_keys k ORDER BY opening_id"
    before = index_rows(saved_keys)
    monkeypatch.setattr(index_match, "location_keys_revision", lambda: "new rules")
    key_rows = index_match.location_key_rows

    def change_meanwhile(conn, opening_ids):
        assert opening_ids == [one, two, three]
        with store.db(control=True) as other:
            other.execute("UPDATE rolewatch_index.openings SET state='closed' WHERE id=%s", (two,))
        return key_rows(conn, opening_ids)

    with monkeypatch.context() as changing:
        changing.setattr(index_match, "location_key_rows", change_meanwhile)
        index_facts.catch_up_location_keys()
    assert index_rows(queued) == [{"opening_id": two}]
    assert index_rows(saved_keys) == before
    # Rules that change twice before a pass queue each opening once, the closed one still waiting included.
    with store.db(control=True) as conn:
        for revision in ("newer rules", "newest rules"):
            assert index_work.queue_all_on_change(conn, "location_keys", revision)
    assert index_rows(queued.replace("DISTINCT ", "")) == [{"opening_id": one}, {"opening_id": two}, {"opening_id": three}]
    settle()


@pytest.mark.parametrize("cut", ["worker_stopping", "selection_limit"])
def test_a_check_cut_short_resumes_where_it_stopped(boards, monkeypatch, cut):
    monkeypatch.setattr(index_facts, "CHECK_PAGE", 1)
    index_facts.settle_locations()  # The first pass ever queues every opening. This one finds none.
    boards.rows[BOARD] = [listing(number, content="Remote position building data pipelines.") for number in (1, 2)]
    crawl()
    entries = "SELECT id FROM rolewatch_index.opening_work WHERE job='locations' ORDER BY id"
    queued = index_rows(entries)
    with monkeypatch.context() as stopping:
        if cut == "worker_stopping":
            stopping.setattr(index_work, "unchecked_versions", Mock(side_effect=[[], CancelledError]))
        else:
            stopping.setattr(index_facts, "CHECK_PAGES", 1)
        assert index_facts.poll_index_facts(select=True)  # The next poll selects again.
    assert index_rows(entries) == queued[:-1]
    if cut == "selection_limit":
        # The rest of the selection still ran: the first crawl is marked settled.
        assert index_rows("SELECT 1 FROM rolewatch_index.crawl_runs WHERE summary ? 'description_facts'")
    assert not index_facts.poll_index_facts(select=True)
    assert not index_rows(entries)


def test_the_check_and_the_board_refresh_run_in_processes_of_their_own(boards, monkeypatch):
    boards.rows[BOARD] = [listing(1, location={"name": "Remote - Brazil"}, content="Build our search platform.")]
    crawl()
    assert not check_apart()
    assert len(index_rows("SELECT 1 FROM rolewatch_index.location_keys")) == 1
    index_store.activate_board_facts_reader()
    index_facts.refresh_board_facts()
    assert index_rows("SELECT read_through FROM rolewatch_index.board_facts_reader") == [{"read_through": None}]
    # Its failures reach the admin as the worker's own do.
    with monkeypatch.context() as failing:
        failing.setattr(stops, "_seen", set())
        failing.setattr(index_facts, "refresh_location_keys", Mock(side_effect=RuntimeError))
        with pytest.raises(SystemExit):
            index_facts.main()
    assert index_rows("SELECT kind,urgent FROM rolewatch_control.stops") == [
        {"kind": "index_location_keys_failed", "urgent": True}]
    monkeypatch.setattr(store, "run_apart", lambda _: index_facts.UNCHECKED)
    assert check_apart()


@pytest.mark.parametrize("superseded", [1, 2])
def test_selection_retries_superseded_key_publication(boards, monkeypatch, superseded):
    publish = index_work.save_location_keys
    scans = []

    def publish_after_another_scan(conn, keys):
        if len(scans) < superseded:
            with store.db(control=True) as registry:
                index_work.start_location_keys_scan(registry)
        scans.append(publish(conn, keys))
        return scans[-1]

    monkeypatch.setattr(index_work, "save_location_keys", publish_after_another_scan)
    index_facts.catch_up_location_keys()
    assert scans == [False] * superseded + [True]


def test_detail_demand_retries_unsaved_keys_without_replacing_the_saved_read(boards, monkeypatch):
    monkeypatch.setenv("INFERENCE_DAILY_USD", "0")
    crawl()
    monkeypatch.setattr(index_facts, "KEYS_PER_SCAN", 1)
    location, detail = index_match.fact_steps()
    target = index_posting(1, raw={"location": {"name": "Remote - Brazil"}})
    newer = index_posting(2, description="Another posting.")
    with store.db(control=True) as conn:
        opening = list_posting(conn, BOARD, target)
        other = list_posting(conn, BOARD, newer)
        store.save_posting_facts(location, index_store.location_digest(newer, index_version.read_board_facts("greenhouse", newer)), PostingFacts(), conn=conn)
        store.save_posting_facts(detail, description_facts.read_key(target), PostingFacts(), conn=conn)
        version = conn.execute("SELECT current_version_id FROM rolewatch_index.openings WHERE id=%s",
                               (opening,)).fetchone()["current_version_id"]
        index_work.demand_detail_reads(conn, [(opening, version)])

    save_keys = index_work.save_location_keys

    def fail_targeted_publish(conn, keys):
        if keys.rows[0][0] == opening:
            raise RuntimeError("fixture publication failure")
        return save_keys(conn, keys)

    with monkeypatch.context() as fail_publication:
        fail_publication.setattr(index_work, "save_location_keys", fail_targeted_publish)
        assert not index_facts.poll_index_facts(select=True)
    before = index_rows("SELECT saved_xid FROM rolewatch_index.saved_facts WHERE step_digest=%s ORDER BY read_digest",
                        bytes.fromhex(location))
    assert len(before) == 2
    assert index_rows("SELECT free_checked_at FROM rolewatch_index.read_demand") == [{"free_checked_at": None}]
    assert index_rows("SELECT opening_id FROM rolewatch_index.location_keys") == [{"opening_id": other}]
    refresh = index_facts.refresh_location_keys

    def save_new_detail_after_publish(ids):
        published = refresh(ids)
        with store.db(control=True) as conn:
            store.save_posting_facts(detail, description_facts.read_key(target), PostingFacts(), conn=conn)
        return published

    with monkeypatch.context() as concurrent_read:
        concurrent_read.setattr(index_facts, "refresh_location_keys", save_new_detail_after_publish)
        assert not index_facts.poll_index_facts(select=False)
    assert index_rows("SELECT free_checked_at FROM rolewatch_index.read_demand") == [{"free_checked_at": None}]
    assert not index_facts.poll_index_facts(select=False)
    assert index_rows("SELECT saved_xid FROM rolewatch_index.saved_facts WHERE step_digest=%s ORDER BY read_digest",
                      bytes.fromhex(location)) == before
    assert index_rows("SELECT opening_id FROM rolewatch_index.location_keys ORDER BY opening_id") == [
        {"opening_id": opening}, {"opening_id": other},
    ]
    assert not index_rows("SELECT 1 FROM rolewatch_index.read_demand")


def test_remote_detail_demand_waits_for_funding(boards, model_key, monkeypatch):
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    text = "Applicants must reside in the United States."
    remote = index_posting(2, description=text, raw={"location": {"name": "Remote"}})
    location, detail = index_match.fact_steps()
    with store.db(control=True) as conn:
        opening = list_posting(conn, BOARD, remote)
        # The reader confirmed the mode but the authorization question is still open.
        store.save_posting_facts(location, index_store.location_digest(remote, index_version.read_board_facts("greenhouse", remote)),
                                 index_version.validate_facts(index_version.read_board_facts("greenhouse", remote)), conn=conn)
    settings = Settings(residence="BR", work_arrangements=["remote"])
    assert opening in {row["id"] for row in index_match.match(None, {}, settings).postings}

    calls = []
    claim = Claim(value=ApplicationRequirement(kind="residency", country="US"), source="description",
                  ref="description", quote=text)

    def read(posting, step):
        assert step == description_facts.STEP
        calls.append(posting["description"])
        return PostingFacts(application_requirements=Fact(claims=[claim])), {}

    monkeypatch.setattr(description_facts, "extract", read)
    with monkeypatch.context() as unfunded:
        unfunded.setenv("INFERENCE_DAILY_USD", "0")
        assert not index_facts.poll_index_facts(select=True)
    assert not calls
    assert index_rows("SELECT opening_id FROM rolewatch_index.read_demand") == [
        {"opening_id": opening},
    ]
    assert not index_facts.poll_index_facts(select=True)
    assert calls == [text]
    assert {row["step_digest"].hex() for row in index_rows("SELECT step_digest FROM rolewatch_index.saved_facts")} == {
        location, detail,
    }
    assert opening not in {row["id"] for row in index_match.match(None, {}, settings).postings}


def test_funded_detail_queue_rotates_failed_and_duplicate_reads(boards, model_key, monkeypatch):
    monkeypatch.setattr(index_facts, "DETAIL_READS_PER_SELECTION", 2)
    location, detail = index_match.fact_steps()
    refs, keys = [], []
    with store.db(control=True) as conn:
        for number, text in enumerate(("First requirement.", "First requirement.", "Later requirement."), 1):
            posting = index_posting(number, title="Remote Engineer", description=text)
            opening = list_posting(conn, BOARD, posting)
            version = conn.execute("SELECT current_version_id FROM rolewatch_index.openings WHERE id=%s",
                                   (opening,)).fetchone()["current_version_id"]
            refs.append((opening, version))
            keys.append(description_facts.read_key(posting))
        index_work.demand_detail_reads(conn, refs)

    attempts = []

    def read(posting, step):
        assert step == description_facts.STEP
        attempts.append(posting["description"])
        if posting["description"] == "First requirement.":
            raise RuntimeError("fixture detail read failure")
        return PostingFacts(), {}

    monkeypatch.setattr(description_facts, "extract", read)
    assert not index_facts.poll_index_facts(select=True)
    assert attempts == ["First requirement."]
    assert not index_facts.poll_index_facts(select=True)
    assert "Later requirement." in attempts[1:]
    assert index_rows("SELECT read_digest FROM rolewatch_index.saved_facts WHERE step_digest=%s", bytes.fromhex(detail)) == [
        {"read_digest": bytes.fromhex(keys[-1])},
    ]
    assert len(index_rows("SELECT 1 FROM rolewatch_index.read_demand")) == 3


def test_a_selection_carries_old_detail_replies(boards, monkeypatch):
    quote = "Candidates must be authorized to work in the United States."
    restricted = "Build data pipelines. " + quote
    boards.rows[BOARD] = [listing(1, title="Platform Engineer", content=restricted)]
    step = description_facts.STEP
    detail = digests([step])[step]
    monkeypatch.setitem(read_reuse.KEPT, step, (read_reuse.Kept("f" * 64),))
    # Older replies kept long evidence as spans and included a primary-work group.
    old_reading = {"application_requirements": [{"kind": "work_authorization", "country": "United States",
                                                "cadence": None,
                                                "quote": {"$at": [restricted.index(quote), len(restricted)]}}],
                   "employment": {"employment_types": [], "local_payroll_only": None},
                   "pay": [], "employer_hq_country": None, "role_level": None,
                   "primary_work": [{"quote": "Build data pipelines."}]}
    monkeypatch.setattr(description_facts, "extract", lambda *_: pytest.fail("Bought a read an earlier one holds"))
    crawl()
    key = description_facts.read_key({"title": "Platform Engineer", "description": restricted})
    with store.db(control=True) as conn:
        store.save_posting_facts("f" * 64, key, PostingFacts(), ("0" * 64, old_reading),
                                 conn=conn)
    assert not index_facts.poll_index_facts(select=True)
    evidence, = store.saved_posting_facts(detail, key).application_requirements.claims
    assert (evidence.value.country, evidence.quote) == ("US", quote)
    assert index_rows("SELECT reading FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                      bytes.fromhex(detail), bytes.fromhex(key)) == [{"reading": {k: v for k, v in old_reading.items() if k != "primary_work"}}]
