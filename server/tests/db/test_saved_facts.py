import pytest
from psycopg.errors import InsufficientPrivilege
from psycopg.types.json import Jsonb

from rolewatch import store
from rolewatch.config import LOCAL_WORKSPACE_ID
from rolewatch.posting_facts import Claim, Fact, PostingFacts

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
