import json
from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace

import pytest

from rolewatch import collector, index_store, source_discovery, source_http


def test_demand_is_weighted_by_workspace_and_preserves_hiring_preferences():
    brazil = {"residence": "BR", "work_arrangements": ["remote"], "target_levels": ["senior"]}
    demand = source_discovery.discovery_demand([
        brazil | {"titles": ["Data Engineer", "  DATA engineer", "Analytics Engineer", "Data Engineer Ask Sample Person For Referral"]},
        brazil | {"titles": ["Data Engineer"]},
        brazil | {"titles": ["Data Engineer"], "residence": "CA", "work_arrangements": ["hybrid"]},
    ], {"data engineer", "analytics engineer"})
    assert [(g["title"], g["residence"], g["weight"]) for g in demand] == [
        ("data engineer", "BR", 1.5), ("data engineer", "CA", 1.0), ("analytics engineer", "BR", 0.5)]
    assert demand[0]["work_arrangements"] == ("remote",)
    assert demand[0]["target_levels"] == ("senior",)


def test_only_the_planner_rotates_active_demand():
    demand = list(range(61))
    selected = source_discovery._planner_groups(demand, date(2026, 12, 16))
    assert len(selected) == 60 and selected[:48] == demand[:48]
    assert selected != source_discovery._planner_groups(demand, date(2026, 12, 17))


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
        {"demand_id": 0, "query": "Data engineering careers remote Brazil"},
    ])
    monkeypatch.setattr(source_discovery, "invoke_openai", lambda *_a, **_k: plan)
    group = {"id": 0}
    assert source_discovery.plan_queries([group], 2) == {"Senior data engineer remote Latin America": group}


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


def test_discovery_benchmark_compares_strategies_and_reads_historical_reports(monkeypatch, tmp_path):
    from rolewatch.evals import scorecard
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
    historical = {"input_digest": "same snapshot", "budget_usd": 1, "openings": 4, "spent_usd": 0.5}
    current = historical | {"strategy": "demand", "demand_openings": 2, "demand_briefs_reached": 1}
    comparison = scorecard.compare_replays({"arm": historical}, {"arm": current}, summarize=evaluation.summary)
    assert comparison["summary"]["baseline"]["arms"][0]["demand_openings_per_usd"] is None
    assert comparison["summary"]["candidate"]["arms"][0]["demand_openings_per_usd"] == 4
