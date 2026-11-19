from copy import deepcopy

import pytest

from rolewatch.demo import DEMO_PROFILE, DEMO_SOURCES, demo_postings
from rolewatch.graph import facts_gate, validated
from rolewatch.retrieval import local_embedding


@pytest.fixture
def postings():
    return {posting["key"]: posting for posting in demo_postings(DEMO_SOURCES[0])}


def test_confirmed_foreign_location_and_low_annual_pay_are_excluded(postings):
    assert facts_gate(postings["german"], DEMO_PROFILE)["outcome"] == "excluded"
    assert facts_gate(postings["lowpay"], DEMO_PROFILE)["outcome"] == "excluded"


def test_missing_eligibility_and_pay_preserve_candidate(postings):
    assert facts_gate(postings["ambiguous"], DEMO_PROFILE) is None
    assert facts_gate(postings["data"], DEMO_PROFILE) is None
    assert facts_gate(postings["modest"], DEMO_PROFILE) is None


def test_language_only_fails_with_literal_requirement_and_verified_profile(postings):
    posting = deepcopy(postings["german"])
    posting["location_scope"] = "unknown"
    assert facts_gate(posting, DEMO_PROFILE)["outcome"] == "excluded"
    assert facts_gate(posting, {**DEMO_PROFILE, "languages": []})["outcome"] == "needs_review"
    assert facts_gate(posting, {**DEMO_PROFILE, "languages": ["german"]}) is None


def test_fabricated_quote_and_profile_anchor_are_rejected():
    good = dict(outcome="strong", reason="Central production retrieval ownership.",
                evidence=[{"quote": "Own production retrieval", "fact_ids": ["context"]}], uncertainties=[])
    assert validated(good, "Own production retrieval", DEMO_PROFILE["facts"])["outcome"] == "strong"
    with pytest.raises(ValueError, match="outside"):
        validated(good, "Own marketing campaigns", DEMO_PROFILE["facts"])
    with pytest.raises(ValueError, match="outside"):
        validated(good, "Own production retrieval", [{"id": "other"}])


def test_key_free_embeddings_are_reproducible_and_distinct():
    assert local_embedding("RAG and evaluation") == local_embedding("rag and evaluation")
    assert local_embedding("finance") != local_embedding("agent evaluation")
    assert len(local_embedding("RAG")) == 256
