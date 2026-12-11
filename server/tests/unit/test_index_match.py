import json
from pathlib import Path

import pytest

from rolewatch import index_match, index_store
from rolewatch.eligibility import (LOCATION_RULES, MODE_SETS, Settings, check, confirmed_keys, location_keys,
                                  search_keys)
from rolewatch.posting_facts import Claim, Fact, PostingFacts, WorkOption
from rolewatch.evals.targets import index_match as match_target


@pytest.mark.parametrize(("engine", "expected"), [
    ("dense", [1, 2, 11]),
    ("dense_per_title", [2, 11, 1]),
    ("fused", [2, 1, 10, 11]),
])
def test_rank_orders_both_dense_strategies_and_keeps_lexical_only_hits(engine, expected):
    panel = json.loads((Path(__file__).parents[1] / "fixtures" / "index_match_eval.json").read_text())
    positives = panel["cases"][0]["positives"]
    platform, analytics, archive, streaming = positives[:4]

    def dense(limit):
        scores = [(analytics, .9), (streaming, .8), (platform, .7)] if engine == "dense_per_title" else [
            (platform, .9), (analytics, .8), (streaming, .7)]
        return scores[:limit]

    result = index_match.rank_legs(engine, 10, dense, lambda: [analytics, archive])
    assert [opening_id for opening_id, _ in result] == expected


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


def test_summary_reads_a_saved_report_that_predates_the_small_depths():
    report = json.loads((Path(__file__).parents[1] / "fixtures/recordings/index_match/report.json").read_text())
    for row in report["items"]:
        for engine in row["engines"].values():
            for depth in ("5", "10", "50"):
                del engine["depths"][depth]

    quality = match_target.summary(report["items"])

    assert set(quality["engines"]["dense"]["depths"]) == {"300", "600", "1000", "2000", "5000"}
    assert quality["recall_floor_passed"]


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
    keys, confirmed = location_keys(facts), confirmed_keys(facts)
    # Confirmed keys judge the facts as if the form were read: the index never reads forms.
    form_read = facts.model_copy(update={"application_requirements": Fact()})
    for modes in MODE_SETS:
        for residence in (None, "BR", "US", "DE", "IN", "MX", "PL", "PT", "JP", "NZ"):
            settings = Settings(work_arrangements=list(modes), residence=residence)
            result = check(facts, settings)
            excluded = result.outcome == "excluded" and result.criterion in LOCATION_RULES
            matched = keys is None or bool(set(keys) & set(search_keys(settings)))
            assert matched != excluded, (modes, residence)
            result = check(form_read, settings)
            certain = result.outcome == "continue" and not {unknown.criterion for unknown in result.unknowns}.intersection(
                LOCATION_RULES)
            assert bool(set(confirmed) & set(search_keys(settings))) == certain, (modes, residence)


@pytest.mark.parametrize(("options", "needs_read"), [
    ([], True),
    ([option(mode=None, worksites=["Berlin"])], True),
    ([option(mode="remote")], True),
    ([option(mode="hybrid", hiring_area=["DE"])], False),
    ([option(mode="remote", hiring_area=["US"]), option(mode="hybrid")], True),
    ([option(mode="remote", hiring_area=["US"]), option(mode="onsite")], False),
])
def test_a_description_read_is_bought_only_when_the_board_leaves_the_mode_or_hiring_area_open(options, needs_read):
    assert index_store.needs_description_facts(PostingFacts(work_options=Fact(claims=options))) is needs_read
