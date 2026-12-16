import json
from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace

import pytest

from rolewatch import collector, exa_client, index_store, source_discovery, source_http


def _post_capturing(monkeypatch, results=()):
    sent = []

    def post(endpoint, payload, *, step):
        sent.append((endpoint, payload, step))
        return {"results": list(results)}

    monkeypatch.setattr(exa_client, "post", post)
    return sent


def test_company_lookup_searches_public_careers_pages(monkeypatch):
    sent = _post_capturing(monkeypatch)
    source_discovery.search("Initech careers", source_discovery.EMPLOYER_RESULTS)
    assert sent == [("search", {"query": "Initech careers", "numResults": 10, "type": "auto",
                                "excludeDomains": list(source_discovery.EXCLUDED_DOMAINS),
                                "contents": {"extras": {"links": 100}}}, "source_discovery_search")]


def test_discovery_without_employers_or_saved_demand_makes_no_paid_calls(monkeypatch):
    sent = _post_capturing(monkeypatch)
    monkeypatch.setattr(source_discovery, "due_employers", lambda: [])
    monkeypatch.setattr(source_discovery, "model_configured", lambda: True)
    monkeypatch.setattr(source_discovery, "db", lambda **_: nullcontext(None))
    monkeypatch.setattr(source_discovery, "active_discovery_criteria", lambda _: [])
    monkeypatch.setattr(index_store, "pending_discovery_searches", lambda _: [])
    monkeypatch.setattr(source_discovery, "invoke_openai", lambda *_a, **_k: pytest.fail("unexpected planner call"))
    assert not source_discovery.discover("discovery-2026-12-08")
    assert sent == []


def test_demand_is_weighted_by_workspace_and_preserves_hiring_preferences():
    brazil = {"residence": "BR", "work_arrangements": ["remote"], "target_levels": ["senior"]}
    demand = source_discovery.discovery_demand([
        brazil | {"titles": ["Data Engineer", "  DATA engineer", "Analytics Engineer", "Data Engineer Ask Sample Person For Referral"]},
        brazil | {"titles": ["Data Engineer"]},
        brazil | {"titles": ["Data Engineer"], "residence": "CA", "work_arrangements": ["hybrid"]},
    ], date(2026, 12, 16), {"data engineer": "data engineer", "analytics engineer": "analytics engineer"})
    assert [(g["title"], g["residence"], g["weight"]) for g in demand] == [
        ("data engineer", "BR", 1.5), ("data engineer", "CA", 1.0), ("analytics engineer", "BR", 0.5)]
    assert demand[0]["work_arrangements"] == ("remote",)
    assert demand[0]["target_levels"] == ("senior",)


def test_plan_accepts_only_fresh_queries_for_current_demand(monkeypatch):
    monkeypatch.setattr(source_discovery, "db", lambda **_: nullcontext(None))
    monkeypatch.setattr(index_store, "recent_discovery_searches", lambda *_: [{"query": "Already searched"}])
    monkeypatch.setattr(source_discovery, "structured_model", lambda *_: None)
    plan = source_discovery.SourcePlan(queries=[
        {"demand_id": 0, "query": "Already  searched"},
        {"demand_id": 8, "query": "Unrelated role abroad"},
        {"demand_id": 0, "query": "Email me@example.test"},
        {"demand_id": 0, "query": "Senior data engineer remote Latin America"},
        {"demand_id": 0, "query": "SENIOR DATA ENGINEER remote Latin America"},
    ])
    monkeypatch.setattr(source_discovery, "invoke_openai", lambda *_a, **_k: plan)
    assert source_discovery.plan_queries([{"id": 0}]) == ["Senior data engineer remote Latin America"]


def test_greenhouse_pay_is_read_from_the_posting_the_search_selected(monkeypatch):
    urls = []

    def fetch_json(url, **_options):
        urls.append(url)
        return {"id": 42, "pay_input_ranges": []}

    monkeypatch.setattr(source_http, "fetch_json", fetch_json)
    source = {"url": "https://boards-api.greenhouse.io/v1/boards/acme/jobs"}
    collector.enrich_greenhouse_pay(source, {"raw": {"id": 42}})
    assert urls == ["https://boards-api.greenhouse.io/v1/boards/acme/jobs/42?pay_transparency=true"]
    with pytest.raises(ValueError, match="Invalid Greenhouse posting ID"):
        collector.enrich_greenhouse_pay(source, {"raw": {"id": "x"}})
    monkeypatch.setattr(source_http, "fetch_json", lambda *_a, **_k: {"id": 7})
    with pytest.raises(ValueError, match="Invalid Greenhouse posting detail"):
        collector.enrich_greenhouse_pay(source, {"raw": {"id": 42}})


def test_discovery_scorecard_accepts_historical_rows_without_demand_metrics():
    from rolewatch.evals import scorecard
    from rolewatch.evals.targets import source_discovery as evaluation

    historical = {"input_digest": "same snapshot", "budget_usd": 1, "openings": 4, "spent_usd": 0.5}
    current = historical | {"strategy": "demand", "demand_openings": 2, "demand_briefs_reached": 1}
    comparison = scorecard.compare_replays({"arm": historical}, {"arm": current}, summarize=evaluation.summary)
    assert comparison["summary"]["baseline"]["arms"][0]["demand_openings_per_usd"] is None
    assert comparison["summary"]["candidate"]["arms"][0]["demand_openings_per_usd"] == 4


def test_discovery_benchmark_uses_one_snapshot_for_both_strategies(monkeypatch, tmp_path):
    from rolewatch.evals.targets import source_discovery as evaluation

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("EXA_API_KEY", "test")
    monkeypatch.setenv("ROLEWATCH_EVAL_DB_URL", "postgresql://localhost/postgres")
    dataset = tmp_path / "snapshot.json"
    snapshot = {"budgets": [1], "references": [], "public_titles": ["Planner"],
                "search_briefs": {"logistics": {"titles": ["Planner"]}}}
    dataset.write_text(json.dumps(snapshot))
    cases = list(evaluation.cases(SimpleNamespace(mode="live", max_usd=2, dataset=dataset)))
    assert [case["input"]["strategy"] for case in cases] == ["employers", "demand"]
    assert [case["input"]["snapshot"] for case in cases] == [snapshot, snapshot]
