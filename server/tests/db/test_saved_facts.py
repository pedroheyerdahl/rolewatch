from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from psycopg.errors import InsufficientPrivilege
from psycopg.types.json import Jsonb

from rolewatch import description_facts, employer, graph, read_reuse, store
from rolewatch.ai_steps import digests, reading_digests
from rolewatch.config import LOCAL_WORKSPACE_ID
from rolewatch.posting_facts import Claim, Fact, PostingFacts, unread_facts

STEP = "a" * 64
READ = "b" * 64


def facts(employer="Acme"):
    claim = Claim[str](value=employer, source="description", ref="description", quote=employer)
    return PostingFacts(employer=Fact[str](claims=[claim]))


def test_a_saved_result_is_read_back_by_the_same_digests_and_missed_when_either_changes(disposable_database):
    unread = unread_facts(["work_options"], "read_failed")
    assert store.saved_posting_facts(STEP, READ) is None
    store.save_posting_facts(STEP, READ, unread)
    saved = store.saved_posting_facts(STEP, READ)
    assert saved == unread
    saved.employer.claims.extend(facts().employer.claims)
    assert store.saved_posting_facts(STEP, READ) == unread
    assert store.saved_posting_facts("c" * 64, READ) is None
    assert store.saved_posting_facts(STEP, "c" * 64) is None
    with store.db(control=True) as conn:
        row = conn.execute("SELECT facts FROM rolewatch_index.saved_facts").fetchone()
    assert row["facts"] == {"work_options": {"unread_cause": "read_failed"}}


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
    since = datetime.now(UTC) - timedelta(days=30)
    pages = ({"url": "https://acme.com/contact", "text": "Headquarters"},)
    assert store.saved_employer_pages("key", since) is None
    store.save_employer_pages("key", pages)
    assert store.saved_employer_pages("key", since) == pages
    assert store.saved_employer_pages("other", since) is None
    with store.db(control=True) as conn:
        conn.execute("UPDATE rolewatch_index.employer_pages SET saved_at=now() - interval '31 days'")
    assert store.saved_employer_pages("key", since) is None
    store.save_employer_pages("fresh", ())
    employer.expire_pages()
    with store.db(control=True) as conn:
        assert conn.execute("SELECT page_key FROM rolewatch_index.employer_pages").fetchall() == [{"page_key": "fresh"}]
    assert store.saved_employer_pages("fresh", since) == ()


def test_earlier_reads_carry_to_the_current_digest_once_and_a_newer_save_stays(disposable_database, monkeypatch):
    step = description_facts.STEP
    monkeypatch.setitem(read_reuse.KEPT, step, (read_reuse.Kept("f" * 64),))
    current = digests([step])[step]
    store.save_posting_facts("f" * 64, "d" * 64, facts())
    store.save_posting_facts("9" * 64, "e" * 64, facts())
    posting = {"title": "A", "description": "Remote role, candidates in Brazil."}
    postings = {"d" * 64: posting, "e" * 64: posting}
    # A digest that KEPT doesn't name never carries.
    with store.db(control=True) as conn:
        assert read_reuse.carry(conn, step, postings) == {"d" * 64: facts()}
    assert store.saved_posting_facts(current, "d" * 64) == facts()
    # A newer save is kept over a later carry.
    with store.db(control=True) as conn:
        store.save_posting_facts(current, "d" * 64, facts("Globex"), conn=conn)
    assert read_reuse.carry_posting(step, "d" * 64, posting) == facts()
    assert store.saved_posting_facts(current, "d" * 64) == facts("Globex")


@pytest.mark.parametrize("legacy_row", [False, True])
def test_concurrent_screening_shares_an_empty_read(disposable_database, monkeypatch, legacy_row):
    step = description_facts.STEP if legacy_row else description_facts.LOCATION_STEP
    empty = PostingFacts()
    posting = {"title": "Engineer", "description": "Build data pipelines."}
    if legacy_row:
        earlier = "f" * 64
        monkeypatch.setitem(read_reuse.KEPT, step, (read_reuse.Kept(earlier),))
        with store.db(control=True) as conn:
            conn.execute("INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts) VALUES (%s,%s,%s)",
                         (bytes.fromhex(earlier), bytes.fromhex(READ), Jsonb(empty.model_dump(mode="json"))))

    # Both screeners miss the current key before one acquires the real claim.
    both_missed = Barrier(2, timeout=10)

    def claim(*key):
        both_missed.wait()
        return store.claim_posting_facts(*key)

    fact_store = read_reuse.SAVED_FACTS._replace(claim=claim)
    runtime = SimpleNamespace(context=graph.ScreeningAttempt(saved_facts=fact_store))
    read = Mock(return_value=(empty, None))

    def screen():
        return graph.saved_read(runtime, step, READ, read, posting)

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(screen) for _ in range(2)]
        results = [attempt.result() for attempt in attempts]
    assert all(saved == empty for saved, _ in results)
    assert sum(calls for _, calls in results) == read.call_count == (0 if legacy_row else 1)


def test_carry_regrounds_a_legacy_reading_and_keeps_its_quote_span(disposable_database):
    step = description_facts.LOCATION_STEP
    current = digests([step])[step]
    earlier = "0" * 64
    reading_digest = reading_digests([step])[step]
    quote = "This is a fully remote role open to candidates in Brazil."
    posting = {"title": "Data Engineer", "description": f"Intro.\n{quote}"}
    kept = {"work_options": [{"quote": {"$at": [7, 7 + len(quote)]}, "mode": "remote", "hiring_area": ["BR"],
                              "worksites": [], "area_basis": "hiring", "area_quote": None, "zone_quote": None, "countries": [], "zone_words": None, "attendance": None}]}
    with store.db(control=True) as conn:
        conn.execute("""INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts,reading_digest,reading)
                        VALUES (%s,%s,%s,%s,%s)""",
                     (bytes.fromhex(earlier), bytes.fromhex(READ), Jsonb(PostingFacts().model_dump(mode="json")),
                      bytes.fromhex(reading_digest), Jsonb(kept)))
    carried = read_reuse.carry_posting(step, READ, posting)
    claim, = carried.work_options.claims
    assert (claim.quote, claim.value.hiring_area) == (quote, ["BR"])
    assert store.saved_posting_facts(current, READ) == carried
    with store.db(control=True) as conn:
        row = conn.execute("""SELECT reading,reading_digest FROM rolewatch_index.saved_facts
                              WHERE step_digest=%s AND read_digest=%s""", (bytes.fromhex(current), bytes.fromhex(READ))).fetchone()
    assert row == {"reading": kept, "reading_digest": bytes.fromhex(reading_digest)}
