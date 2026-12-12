import pytest
from psycopg.errors import InsufficientPrivilege
from psycopg.types.json import Jsonb

from rolewatch import description_facts, read_reuse, store
from rolewatch.ai_steps import digests, facts_digest, reading_digests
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


@pytest.mark.parametrize("with_reading", [True, False])
def test_slim_detail_carries_retained_evidence_from_full_detail_reads(disposable_database, with_reading):
    step = description_facts.STEP
    quote = "You must be authorized to work in Brazil."
    description = f"Maintain data pipelines.\n{quote}"
    posting = {"title": "Data Engineer", "description": description}
    key = description_facts.read_key(posting)
    requirement = {"kind": "work_authorization", "country": "Brazil", "cadence": None, "quote": quote}
    reading = description_facts.DetailReading(
        application_requirements=[requirement], employment={"employment_types": [], "local_payroll_only": None},
        pay=[], employer_hq_country=None, role_level=None)
    expected, _ = description_facts.ground(reading, description)
    spans = description_facts.kept_reading(reading, description)
    retired_quote = {"quote": "Maintain data pipelines."}
    old_facts = expected.model_dump(mode="json") | {
        "primary_work": {"claims": [retired_quote | {"value": {"text": retired_quote["quote"]},
                                                    "ref": "description", "source": "description"}]}}
    old_reading = spans | {"required_languages": [], "primary_work": [retired_quote],
                           "duties_and_skills": {"statements": []}}
    with store.db(control=True) as conn:
        conn.execute(
            """INSERT INTO rolewatch_index.saved_facts (step_digest, read_digest, facts, reading_digest, reading)
               VALUES (%s, %s, %s, %s, %s)""",
            (read_reuse.KEPT[step][-1].step_digest, key, Jsonb(old_facts),
             "b" * 64 if with_reading else None, Jsonb(old_reading) if with_reading else None))
    assert read_reuse.SAVED_FACTS.carry(step, key, posting) == expected
    with store.db(control=True) as conn:
        row = conn.execute(
            "SELECT facts, reading_digest, reading FROM rolewatch_index.saved_facts WHERE step_digest=%s AND read_digest=%s",
            (facts_digest(step), key)).fetchone()
    assert row["facts"] == expected.model_dump(mode="json")
    assert row["reading"] == (spans if with_reading else None)
    assert row["reading_digest"] == (reading_digests([step])[step] if with_reading else None)
