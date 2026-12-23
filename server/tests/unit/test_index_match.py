import pytest

from rolewatch.eligibility import (INDEX_LOCATION_CRITERIA, MODE_SETS, Settings, check, location_keys,
                                  search_keys)
from rolewatch.evals import scorecard
from rolewatch.posting_facts import Claim, Fact, PostingFacts, WorkOption
from rolewatch.evals.targets import index_match as match_target


def test_rank_fusion_keeps_lexical_only_hits_and_breaks_ties_by_id():
    assert match_target.fuse_ranks([1, 2, 11], [2, 10], 4) == [2, 1, 10, 11]
    assert match_target.fuse_ranks([11], [10], 1) == [10]


@pytest.mark.parametrize(("ranking", "misses", "negatives", "fails"), [
    pytest.param(range(1, 21), 0, 0, False, id="best-first"),
    pytest.param(range(20, 0, -1), 5, 2, True, id="same-pool-reversed"),
    pytest.param([1, 2], 3, 0, False, id="short-result-at-floor"),
    pytest.param([1], 4, 0, True, id="short-result-below-floor"),
])
def test_synthetic_replay_checks_each_briefs_per_title_recall(ranking, misses, negatives, fails):
    case = {"id": "brief", "split": "synthetic", "board_eligibility": None, "postings": range(1, 21),
            "expected": {"positives": [1, 2, 3, 4, 5], "applied": [1], "negatives": [19, 20]}}
    rankings = dict.fromkeys(match_target.ENGINES, case["postings"])
    latency = dict.fromkeys(rankings, [])
    good = match_target.score(case, (rankings, latency))
    row = match_target.score(case, (rankings | {"dense_per_title": ranking}, latency))
    # Include a good brief so a passing average cannot hide an individual failure.
    quality = match_target.summary([{**case, **good, "id": "other"}, {**case, **row}])
    assert (quality["primary_errors"], quality["primary_denominator"]) == (misses, 10)
    assert (quality["secondary_errors"], quality["secondary_denominator"]) == (negatives, 4)
    assert bool(scorecard.miss_changes({"quality": quality}, {})) is fails


def test_audit_scores_the_same_strong_labels_at_each_cut(monkeypatch):
    monkeypatch.setattr(match_target, "RECALL_CUTS", (1, 2, 4))
    report = {
        "positive": [1, 3], "dismissed": [4],
        "eligible_openings": [1, 2, 5], "ranked_openings": [1, 2, 3, 4, 5],
        "ranked_labels": [1, 3, 4], "embedded_pool": 5, "latency_ms": 12,
        "check_drops": {"3": {"criterion": "employment_types", "evidence": "Part-time per board"}},
    }
    score = match_target.score_audits([("profile", report)], {"profile": {5, 6}})
    assert score["strong_positives"] == 4
    assert score["positives_without_ranking"] == 1
    assert [score["cuts"][str(cut)]["recall"]["hits"] for cut in (1, 2, 4)] == [1, 1, 2]
    assert all(cut["recall"]["total"] == 3 for cut in score["cuts"].values())
    assert score["cuts"]["4"]["dismissed_excluded"]["hits"] == 1
    assert [drop["opening_id"] for drop in score["positive_check_drops"]] == [3]
    assert not score["sample_gate"]
    # A ranking the location keys emptied still counts its dropped positive as a miss.
    emptied = {**report, "eligible_openings": [], "ranked_openings": [], "ranked_labels": [], "embedded_pool": 0,
               "ranked": True}
    score = match_target.score_audits([("profile", emptied)], {})
    assert score["positives_with_ranking"] == 1 and score["cuts"]["4"]["recall"]["hits"] == 0


def option(**value):
    return Claim(value=WorkOption(**value), source="description", ref="description", quote="Location")


@pytest.mark.parametrize("options", [
    [option(mode="remote", hiring_area=["US"])],
    [option(mode="onsite", worksites=["Munich"], worksite_countries=["DE"], hiring_area=["DE"])],
    [option(worksites=["Bengaluru"], worksite_countries=["IN"], hiring_area=["IN"])],
    [option(mode="remote", located_utc_range=(-3, 1))],
    [option(mode="remote", hiring_area=["BR", "MX"]), option(mode="hybrid", worksites=["Austin"],
                                                              worksite_countries=["US"], hiring_area=["US"])],
    [option(mode="remote", hiring_area="anywhere")],
    [option(mode="hybrid", hiring_area=["BR"], uncertain=True)],
    [option(mode="remote")],
    [option(mode=None, worksites=["Berlin"])],
    [option(mode="hybrid", worksites=["Wrocław, Poland"])],
    [option(worksites=["Wrocław, Poland"]), option(mode="onsite", worksites=["Berlin, Germany"], worksite_countries=["DE"])],
    [option(mode="remote", hiring_area=["US"]), option(mode="hybrid")],
    [],
])
def test_location_keys_keep_exactly_the_searches_the_check_keeps(options):
    facts = PostingFacts(work_options=Fact(claims=options),
                         application_requirements=Fact(unread_cause="deferred"))
    keys, confirmed = location_keys(facts)
    # Confirmed keys judge the facts as if the form were read: the index never reads forms.
    form_read = facts.model_copy(update={"application_requirements": Fact()})
    for modes in MODE_SETS:
        for residence in (None, "BR", "US", "DE", "IN", "MX", "PL", "PT", "JP", "NZ"):
            settings = Settings(work_arrangements=list(modes), residence=residence)
            result = check(facts, settings)
            excluded = result.outcome == "excluded" and result.criterion in INDEX_LOCATION_CRITERIA
            matched = keys is None or bool(set(keys) & set(search_keys(settings)))
            assert matched != excluded, (modes, residence)
            result = check(form_read, settings)
            certain = result.outcome == "continue" and not {unknown.criterion for unknown in result.unknowns}.intersection(
                INDEX_LOCATION_CRITERIA)
            assert bool(set(confirmed) & set(search_keys(settings))) == certain, (modes, residence)
