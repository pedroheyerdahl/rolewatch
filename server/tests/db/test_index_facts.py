from concurrent.futures import CancelledError

import pytest

from rolewatch import description_facts, index_match, index_store, index_version, read_reuse, store
from rolewatch import index_facts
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
    return index_rows("""SELECT o.id,v.version,b.location_digest,b.location_checked
                         FROM rolewatch_index.openings o
                         JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(o.id,o.current_version)
                         JOIN rolewatch_index.version_board_facts b USING (opening_id,version)
                         ORDER BY o.id""")


def test_code_checks_every_unread_location_without_a_budget_or_a_model(boards, monkeypatch):
    """A clear location settles, an earlier read the reader still holds carries, and a version that needs the model
    is marked checked and left for the first screening that reaches it."""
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
        "SELECT read_digest FROM rolewatch_index.saved_facts WHERE step_digest=%s", location)} == settled
    assert {row["opening_id"] for row in index_rows("SELECT opening_id FROM rolewatch_index.location_keys")} == {
        clear["id"], carried["id"]}
    assert [row["location_checked"] for row in current_versions()] == [location, None, None]
    report, = index_rows("SELECT summary->'description_facts' AS facts FROM rolewatch_index.crawl_runs")
    assert (report["facts"]["open"], report["facts"]["unread"]) == (3, 1)

    # The next check loads nothing: every version is settled or already checked at this step.
    with monkeypatch.context() as checked:
        checked.setattr(index_store, "postings_for_facts", lambda *_, **__: pytest.fail("Checked a version again"))
        assert not index_facts.poll_index_facts(select=True)

    # A board reader change gives the version a new read key, so code checks it again.
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.version_board_facts SET revision='stale' WHERE opening_id=%s",
                     (paid["id"],))
    index_store.activate_board_facts_reader()
    assert index_store.refresh_board_facts() == 1
    assert current_versions()[0]["location_checked"] is None


def test_a_check_cut_short_resumes_where_it_stopped(boards, monkeypatch):
    monkeypatch.setattr(index_facts, "CHECK_PAGE", 1)
    boards.rows[BOARD] = [listing(number, content="Remote position building data pipelines.") for number in (1, 2)]
    crawl()
    page = index_store.unchecked_versions

    def stop_after_first(conn, step, after, limit):
        if after:
            raise CancelledError
        return page(conn, step, after, limit)

    with monkeypatch.context() as stopping:
        stopping.setattr(index_store, "unchecked_versions", stop_after_first)
        assert index_facts.poll_index_facts(select=True)  # The next poll selects again.
    assert [bool(row["location_checked"]) for row in current_versions()] == [True, False]
    assert not index_facts.poll_index_facts(select=True)
    assert all(row["location_checked"] for row in current_versions())


@pytest.mark.parametrize("superseded", [1, 2])
def test_selection_retries_superseded_key_publication(boards, monkeypatch, superseded):
    publish = index_store.save_location_keys
    scans = []

    def publish_after_another_scan(conn, keys, revision):
        if len(scans) < superseded:
            with store.db(control=True) as registry:
                index_store.start_location_keys_scan(registry)
        scans.append(publish(conn, keys, revision))
        return scans[-1]

    monkeypatch.setattr(index_store, "save_location_keys", publish_after_another_scan)
    assert not index_facts.poll_index_facts(select=True)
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
        version = conn.execute("SELECT current_version FROM rolewatch_index.openings WHERE id=%s",
                               (opening,)).fetchone()["current_version"]
        index_store.demand_detail_reads(conn, [(opening, version)])

    save_keys = index_store.save_location_keys

    def fail_targeted_publish(conn, keys, revision):
        if keys.rows[0][0] == opening:
            raise RuntimeError("fixture publication failure")
        return save_keys(conn, keys, revision)

    with monkeypatch.context() as fail_publication:
        fail_publication.setattr(index_store, "save_location_keys", fail_targeted_publish)
        assert not index_facts.poll_index_facts(select=True)
    before = index_rows("SELECT saved_xid FROM rolewatch_index.saved_facts WHERE step_digest=%s ORDER BY read_digest",
                        location)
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
                      location) == before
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
    assert opening in {row["id"] for row in index_match.match(None, {}, settings)}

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
    assert index_rows("SELECT opening_id,detail_due FROM rolewatch_index.read_demand") == [
        {"opening_id": opening, "detail_due": True},
    ]
    assert not index_facts.poll_index_facts(select=True)
    assert calls == [text]
    assert {row["step_digest"] for row in index_rows("SELECT step_digest FROM rolewatch_index.saved_facts")} == {
        location, detail,
    }
    assert opening not in {row["id"] for row in index_match.match(None, {}, settings)}


def test_matching_queues_no_read_for_an_unread_location(boards, monkeypatch):
    """A location only the model can read waits for a screening, so ranking it asks the index for nothing."""
    monkeypatch.setattr(index_match, "query_vectors", lambda *_: [])
    with store.db(control=True) as conn:
        opening = list_posting(conn, BOARD, index_posting(1, description="Remote position building data pipelines."))
    assert opening in {row["id"] for row in index_match.match(None, {}, Settings(work_arrangements=["remote"]))}
    assert not index_rows("SELECT 1 FROM rolewatch_index.read_demand")


def test_funded_detail_queue_rotates_failed_and_duplicate_reads(boards, model_key, monkeypatch):
    monkeypatch.setattr(index_facts, "DETAIL_READS_PER_SELECTION", 2)
    location, detail = index_match.fact_steps()
    refs, keys = [], []
    with store.db(control=True) as conn:
        for number, text in enumerate(("First requirement.", "First requirement.", "Later requirement."), 1):
            posting = index_posting(number, title="Remote Engineer", description=text)
            opening = list_posting(conn, BOARD, posting)
            version = conn.execute("SELECT current_version FROM rolewatch_index.openings WHERE id=%s",
                                   (opening,)).fetchone()["current_version"]
            refs.append((opening, version))
            keys.append(description_facts.read_key(posting))
        index_store.demand_detail_reads(conn, refs)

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
    assert index_rows("SELECT read_digest FROM rolewatch_index.saved_facts WHERE step_digest=%s", detail) == [
        {"read_digest": keys[-1]},
    ]
    assert len(index_rows("SELECT 1 FROM rolewatch_index.read_demand WHERE detail_due")) == 3


def test_a_selection_carries_old_detail_replies(boards, monkeypatch):
    quote = "Candidates must be authorized to work in the United States."
    restricted = "Build data pipelines. " + quote
    boards.rows[BOARD] = [listing(1, title="Platform Engineer", content=restricted)]
    step = description_facts.STEP
    detail = digests([step])[step]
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
        store.save_posting_facts(read_reuse.KEPT[step][-1].step_digest, key, PostingFacts(), ("old", old_reading),
                                 conn=conn)
    assert not index_facts.poll_index_facts(select=True)
    evidence, = store.saved_posting_facts(detail, key).application_requirements.claims
    assert (evidence.value.country, evidence.quote) == ("US", quote)
    assert index_rows("SELECT reading FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
                      detail, key) == [{"reading": {k: v for k, v in old_reading.items() if k != "primary_work"}}]
