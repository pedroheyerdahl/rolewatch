from decimal import Decimal

from rolewatch.evals.index_budget_evidence import batch_usage
from rolewatch.paid_usage import openai_batch_cost


def test_batch_usage_prices_paid_errors_and_cache_hits_and_reports_missing_usage():
    rows = [
        {"custom_id": "one", "response": {"body": {"model": "gpt-6-luna", "status": "completed", "usage": {
            "input_tokens": 2000, "output_tokens": 100,
            "input_tokens_details": {"cached_tokens": 1000, "cache_write_tokens": 0},
        }}}},
        {"custom_id": "two", "response": {"body": {"model": "gpt-6-luna", "status": "incomplete", "usage": {
            "input_tokens": 2100, "output_tokens": 1280,
        }}}},
        {"custom_id": "three", "error": {"code": "batch_expired"}},
        {"custom_id": "four", "error": {"code": "other"}},
    ]
    evidence = batch_usage(rows)
    cost = (openai_batch_cost("gpt-6-luna", 2000, 100, cached=1000)
            + openai_batch_cost("gpt-6-luna", 2100, 1280, written=2100))
    assert evidence["paid_reads"] == 2
    assert evidence["cache_hit_reads"] == 1
    assert evidence["accounted_requests"] == 3
    assert Decimal(evidence["usage_dollars"]) == cost
