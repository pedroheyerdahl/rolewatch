"""Score research on saved first-party sources, or on a capped live sample."""
from ... import graph
from ..scorecard import completed, total
from .profile_panel import read_panel

DEFAULT_DATASET = "tests/fixtures/screening_research_eval.json"


def cases(args):
    data, panel = read_panel(args, DEFAULT_DATASET)
    if args.mode != "replay" and args.max_usd is None:
        raise ValueError("Pass --max-usd for a screening research run.")
    for row in data["cases"]:
        sources = row.get("saved_sources")
        steps = ("eligibility_followup", "remote_option_confirmation")
        if sources is None:
            steps = ("eligibility_research", *steps)
        yield {**row, "input": {**row["input"], "saved_sources": sources}, "panel": panel, "steps": steps,
               "providers": ("openai", "exa") if sources is None else ("openai",)}


def run(case):
    state = case["input"]
    return graph.research(state, saved_sources=state["saved_sources"])


def score(case, output):
    if issues := output.get("screening_issues"):
        return {"status": "incomplete", "screening_issues": issues}
    state = case["input"]
    final = graph.finish({**state, **output})["result"]
    expected = case["expected"]
    actual = {field: final.get(field) for field in expected}
    failed = {field: value for field, value in actual.items() if value != expected[field]}
    changed = any(value is not None and value != state["decision"].get(field) for field, value in actual.items())
    return {"result": actual, "resolved": changed and not failed, "wrong_resolution": changed and bool(failed),
            "failed_checks": failed}


def summary(rows):
    usable = [row for row in rows if completed(row)]
    resolved = sum(row["resolved"] for row in usable)
    wrong = sum(row["wrong_resolution"] for row in usable)
    return {"resolved": resolved, "resolution_rate": resolved / len(usable) if usable else None,
            "wrong_confident_resolutions": wrong, "added_cost_usd": total(row["cost_usd"] for row in usable),
            "added_latency_ms": total(row["latency_ms"] for row in usable),
            "primary_errors": wrong, "primary_denominator": len(usable),
            "secondary_errors": sum(bool(row["failed_checks"]) and not row["wrong_resolution"] for row in usable),
            "secondary_denominator": len(usable)}
