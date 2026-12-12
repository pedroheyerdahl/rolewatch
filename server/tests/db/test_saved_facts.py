from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from psycopg.errors import InsufficientPrivilege
from psycopg.types.json import Jsonb

from rolewatch import description_facts, graph, read_reuse, store
from rolewatch.ai_steps import digests, reading_digests
from rolewatch.config import LOCAL_WORKSPACE_ID
from rolewatch.posting_facts import Claim, Fact, PostingFacts, unread_facts

STEP = "a" * 64
READ = "b" * 64


def facts(employer="Acme"):
    claim = Claim[str](value=employer, source="description", ref="description", quote=employer)
    return PostingFacts(employer=Fact[str](claims=[claim]))


def test_a_saved_result_is_read_back_by_the_same_digests_and_missed_when_either_changes(disposable_database):
    assert store.saved_posting_facts(STEP, READ) is None
    store.save_posting_facts(STEP, READ, facts())
    assert store.saved_posting_facts(STEP, READ) == facts()
    assert store.saved_posting_facts("c" * 64, READ) is None
    assert store.saved_posting_facts(STEP, "c" * 64) is None


def test_compact_facts_keep_unread_causes_without_saving_computed_state(disposable_database):
    unread = unread_facts(["work_options"], "read_failed")
    store.save_posting_facts(STEP, READ, unread)
    with store.db(control=True) as conn:
        row = conn.execute("SELECT facts FROM rolewatch_index.saved_facts").fetchone()
    assert row["facts"] == {"work_options": {"unread_cause": "read_failed"}}
    assert store.saved_posting_facts(STEP, READ) == unread


def test_a_second_save_replaces_the_first_and_a_stale_shape_is_a_miss(disposable_database):
    store.save_posting_facts(STEP, READ, facts())
    store.save_posting_facts(STEP, READ, facts("Globex"))
    assert store.saved_posting_facts(STEP, READ) == facts("Globex")
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.saved_facts SET facts=%s", (Jsonb({"pay": {"claims": "none"}}),))
    assert store.saved_posting_facts(STEP, READ) is None


def test_workspaces_cannot_reach_the_global_table(disposable_database):
    store.save_posting_facts(STEP, READ, facts())
    with store.bind_workspace(LOCAL_WORKSPACE_ID), store.db() as conn, pytest.raises(InsufficientPrivilege):
        conn.execute("SELECT 1 FROM rolewatch_index.saved_facts")


def test_saved_employer_pages_are_shared_until_they_are_older_than_the_limit(disposable_database):
    pages = ({"url": "https://acme.com/contact", "text": "Headquarters"},)
    assert store.saved_employer_pages("key", 30) is None
    store.save_employer_pages("key", pages)
    assert store.saved_employer_pages("key", 30) == pages
    assert store.saved_employer_pages("other", 30) is None
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.employer_pages SET saved_at=now() - interval '31 days'")
    assert store.saved_employer_pages("key", 30) is None
    store.save_employer_pages("key", ())
    assert store.saved_employer_pages("key", 30) == ()


def test_earlier_reads_carry_to_the_current_digest_once_and_a_newer_save_stays(disposable_database):
    step = description_facts.LOCATION_STEP
    current = digests([step])[step]
    store.save_posting_facts(read_reuse.KEPT[step][0].step_digest, "k" * 64, facts())
    store.save_posting_facts("9" * 64, "n" * 64, facts())
    posting = {"title": "A", "description": "Remote role, candidates in Brazil."}
    postings = {"k" * 64: posting, "n" * 64: posting}
    # A digest that KEPT doesn't name never carries, and a count saves nothing.
    with store.db(control=True) as conn:
        assert read_reuse.carry(conn, step, postings, save=False) == {"k" * 64: facts()}
    assert store.saved_posting_facts(current, "k" * 64) is None
    # A read saved after the carry was decided is kept.
    store.save_posting_facts(current, "k" * 64, facts("Globex"))
    assert read_reuse.carry_posting(step, "k" * 64, posting) == facts()
    assert store.saved_posting_facts(current, "k" * 64) == facts("Globex")


@pytest.mark.parametrize("legacy_row", [False, True])
def test_concurrent_screening_shares_an_empty_read(disposable_database, monkeypatch, legacy_row):
    step = description_facts.LOCATION_STEP
    current = digests([step])[step]
    empty = PostingFacts()
    posting = {"title": "Engineer", "description": "Build data pipelines."}
    if legacy_row:
        earlier = read_reuse.KEPT[step][0].step_digest
        with store.db(control=True) as conn:
            conn.execute("INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts) VALUES (%s,%s,%s)",
                         (earlier, READ, Jsonb(empty.model_dump(mode="json"))))

    # Both screeners miss the current key before one acquires the real claim.
    both_missed = Barrier(2, timeout=10)

    def claim(*key):
        both_missed.wait()
        return store.claim_posting_facts(*key)

    fact_store = read_reuse.SAVED_FACTS._replace(claim=claim)
    runtime = SimpleNamespace(context=graph.ScreeningAttempt(saved_facts=fact_store))
    read = Mock(return_value=(empty, None))
    reserve = Mock()
    monkeypatch.setattr(graph, "reserve_screening_call", reserve)

    def screen():
        return graph.saved_read(runtime, step, READ, read, posting)

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(screen) for _ in range(2)]
        results = [attempt.result() for attempt in attempts]
    assert all(saved == empty for saved, _ in results)
    assert sorted(calls for _, calls in results) == ([0, 0] if legacy_row else [0, 1])
    assert read.call_count == reserve.call_count == (0 if legacy_row else 1)
    with store.db(control=True) as conn:
        row = conn.execute("SELECT facts FROM rolewatch_index.saved_facts WHERE step_digest=%s", (current,)).fetchone()
    assert row["facts"] == {}


def test_carry_regrounds_a_legacy_reading_and_keeps_its_quote_span(disposable_database):
    step = description_facts.LOCATION_STEP
    current = digests([step])[step]
    earlier = read_reuse.KEPT[step][0].step_digest
    reading_digest = reading_digests([step])[step]
    quote = "This is a fully remote role open to candidates in Brazil."
    description = f"Intro.\n{quote}"
    posting = {"title": "Data Engineer", "description": description}
    reading = description_facts.LocationReading.model_validate(
        {"work_options": [{"quote": quote, "mode": "remote", "hiring_area": ["Brazil"], "worksites": [],
                           "area_quote": None, "zone_words": None, "attendance": None}]})
    kept = description_facts.kept_reading(reading, description)
    assert kept["work_options"][0]["quote"] == {"$at": [7, len(description)]}
    with store.db(control=True) as conn:
        conn.execute("""INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts,reading_digest,reading)
                        VALUES (%s,%s,%s,%s,%s)""",
                     (earlier, READ, Jsonb(PostingFacts().model_dump(mode="json")), reading_digest, Jsonb(kept)))
    carried = read_reuse.carry_posting(step, READ, posting)
    assert len(carried.work_options.claims) == 1
    claim = carried.work_options.claims[0]
    assert (claim.quote, claim.value.hiring_area) == (quote, ["BR"])
    assert store.saved_posting_facts(current, READ) == carried
    with store.db(control=True) as conn:
        row = conn.execute("""SELECT facts,reading,reading_digest FROM rolewatch_index.saved_facts
                              WHERE step_digest=%s AND read_digest=%s""", (current, READ)).fetchone()
    assert row["facts"].keys() == {"work_options"}
    assert row["reading"] == kept
    assert row["reading_digest"] == reading_digest
