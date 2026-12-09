import json

import pytest

from rolewatch import jev


@pytest.mark.parametrize(("input_tokens", "expected_tokens", "dollars"), [
    (17, 17, 0.000000714),
    (0, 0, 0.0),
    (-1, None, None),
    (True, None, None),
    (17.0, None, None),
    ("17", None, None),
])
def test_jev_estimates_missing_cost_from_valid_input_tokens(
    monkeypatch, record_provider_replies, input_tokens, expected_tokens, dollars,
):
    response = {"answers": {"match": {"probability": 0.8}}, "usage": {"inputTokens": input_tokens}}
    monkeypatch.setattr(jev, "read_response", lambda *_: json.dumps(response))
    with record_provider_replies() as (records, _):
        jev.evaluate({}, {"match": {"type": "boolean"}}, "fixture", step="eval_judge")
    _, reply = next(iter(records.values()))
    assert (reply["input_tokens"], reply["dollars"]) == (expected_tokens, dollars)


def test_observed_jev_blocks_unpriced_models(monkeypatch, record_provider_replies):
    monkeypatch.setattr(jev, "MODEL", "typesafe-ai/unpriced")
    monkeypatch.setattr(jev, "read_response", lambda *_: pytest.fail("Dispatched an unpriced request"))
    with record_provider_replies(), pytest.raises(ValueError, match="reservation pricing"):
        jev.evaluate({}, {"match": {"type": "boolean"}}, "fixture", step="eval_judge")
