import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rolewatch import index_match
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


def shadow_observation(run_id, stage, *, check_drop=None, dollars=0.1):
    candidates = [] if check_drop else [
        {"opening_id": 1, "stage": stage, "outcome": "strong" if stage == "screened" else None},
    ]
    return {"workspace_id": "workspace", "run_id": run_id, "created_at": datetime(2026, 12, 9, tzinfo=UTC), "ranks": {1: 1},
            "report": {"candidates": candidates, "eligible_openings": [] if check_drop else [1],
                       "checked_beyond_cut": [], "checked_through": 1,
                       "check_drops": {"1": check_drop} if check_drop else {}, "positives": [1],
                       "paths": {"discovery_only": {}, "both": [], "index_only": [], "discovery_jobs": []},
                       "discovery": {"visible": 1, "latency_ms": 1, "screening": [], "spend_usd": {"openai": dollars}},
                       "matching": {"latency_ms": 1, "spend_usd": {"embedding": dollars}},
                       "title_triage": {"latency_ms": 1, "spend_usd": {"openai": .03}}, "screening_ms": 1, "repeat": False}}


def test_partial_shadow_runs_do_not_count_towards_screening_or_cost():
    partial = shadow_observation("partial", "screening_deferred", dollars=0.01)
    labels = {"workspace": {1: None}}
    score = match_target.score_shadow([partial], labels, {}, {})
    assert score["after_cut"]["hits"] == 1
    assert score["end_to_end_independent"]["recall"] is None
    assert score["spend_usd_per_run"]["first"] is None

    done = shadow_observation("done", "screened", dollars=0.2)
    score = match_target.score_shadow([partial, done], labels, {}, {})
    assert score["screening_complete_runs"] == score["screening_incomplete_runs"] == 1
    assert score["end_to_end_independent"]["hits"] == 1
    assert score["spend_usd_per_run"]["first"] == 0.23
    assert score["spend_usd_per_run"]["title_triage"] == 0.03
    assert score["spend_usd_per_run"]["discovery"] == 0.2
    assert score["visible_per_run"] == {"index": 1, "discovery": 1}
    assert score["independently_labeled_visible_per_run"] == {"index": 1, "discovery": 1}


def test_shadow_audits_positive_drops_after_the_first_observation():
    records = [shadow_observation("first", "screened"),
               shadow_observation("title", "title_dropped"),
               shadow_observation("check", None, check_drop={"criterion": "employment_types"})]
    score = match_target.score_shadow(records, {}, {}, {})
    assert score["after_cut"]["hits"] == 1
    assert [row["run_id"] for row in score["title_triage_positive_drops"]] == ["title"]
    assert [row["run_id"] for row in score["check_drops"]] == ["check"]
    assert not score["gates"]["no_title_triage_positive_drops"]
    assert score["gates"]["review_check_drops"]


def test_summary_reads_a_saved_report_that_predates_the_small_depths():
    report = json.loads((Path(__file__).parents[1] / "fixtures/recordings/index_match/report.json").read_text())
    for row in report["items"]:
        for engine in row["engines"].values():
            for depth in ("5", "10", "50"):
                del engine["depths"][depth]

    quality = match_target.summary(report["items"])

    assert set(quality["engines"]["dense"]["depths"]) == {"300", "600", "1000", "2000", "5000"}
    assert quality["recall_floor_passed"]
