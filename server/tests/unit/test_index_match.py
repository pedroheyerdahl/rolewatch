import json
from pathlib import Path

import pytest

from rolewatch import index_match


@pytest.mark.parametrize(("engine", "expected"), [
    ("dense", [1, 2, 11]),
    ("dense_per_title", [2, 11, 1]),
    ("fused", [2, 1, 10, 11]),
])
def test_rank_orders_both_dense_strategies_and_keeps_lexical_only_hits(engine, expected):
    panel = json.loads((Path(__file__).parents[1] / "fixtures" / "index_match_eval.json").read_text())
    positives = panel["cases"][0]["positives"]
    platform, analytics, archive, streaming = positives

    def dense(vectors, limit):
        scores = [(platform, .9), (analytics, .8), (streaming, .7)] if len(vectors) == 1 else [
            (analytics, .9), (streaming, .8), (platform, .7)]
        return scores[:limit]

    result = index_match.rank_legs(engine, 10, [[1, 0]], [[0, 1], [1, 0]], dense, lambda: [analytics, archive])
    assert [opening_id for opening_id, _ in result] == expected
