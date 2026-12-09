"""Score one frozen discovery planner request using the production planner."""
import json
import re
from pathlib import Path

from langchain_core.exceptions import ModelRefusalError

from ... import discovery
from ...criteria import criteria_from
from ...store import digest
from ..scorecard import completed

DEFAULT_DATASET = "tests/fixtures/discovery_planner_eval.json"


def cases(args):
    dataset = args.dataset or Path(__file__).resolve().parents[3] / DEFAULT_DATASET
    paths = sorted(dataset.rglob("*.json")) if dataset.is_dir() else [dataset]
    if not paths:
        raise ValueError("Discovery planner dataset has no captured requests.")
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        panel = {"version": data["version"], "digest": digest(data)} if data.get("version") else None
        for saved in data.get("cases", [data]):
            expected = {"valid_actions": True, **saved.get("expected", {})}
            # Older captures have the generated run-group ID and step index but no completion marker.
            captured = (panel is None or "run_complete" in saved
                        or re.fullmatch(r"[0-9a-f]{32}-[0-9]{2,}", str(saved["id"])) is not None)
            if captured and not (saved.get("run_complete") is True and "verified_leads" in expected):
                expected.pop("verified_leads", None)
                expected["verification_unavailable"] = True
            yield {**saved, "panel": panel, "expected": expected,
                   "steps": ("discovery_planner",), "providers": ("openai",)}


def run(case):
    data = case["input"]["payload"]
    criteria = criteria_from({"criteria": case["input"]["criteria"]})
    try:
        return discovery.plan_step({**data, "brief": discovery.planner_brief(criteria)}, "feedback_examples" in data)
    except ModelRefusalError:
        return "refusal"
    except discovery.PLANNER_REPLY_ERRORS:
        return "invalid_reply"


def _words(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def score(case, step):
    if isinstance(step, str):
        return {"current": "invalid", "failed_checks": [step], "inspected_known_verified": 0}
    data = case["input"]["payload"]
    expected = case["expected"]
    feedback = {item["id"] for item in data.get("feedback_examples", ())}
    leads = {row["id"]: row for row in data["leads"]}
    offers = {row["id"] for row in data["jobgether_offers"]}
    previous = [
        {"query": row["query"], "scope": row["scope"],
         "domains": [row["site"]] if row["scope"] == "site" else row["scope"] == "boards"}
        for row in data["previous_searches"]
    ]
    # Production normally assigns consecutive lead IDs. Use the saved IDs even in cropped panels.
    rows = [leads.get(i, {"state": "excluded"}) for i in range(1, max(leads, default=0) + 1)]
    query_limit = min(data["searches_left"], 1 if feedback else discovery.DISCOVERY_SEARCHES_PER_STEP)
    inspect_limit = 0 if feedback else min(data["inspections_left"], 4)
    lookup_limit = 0 if feedback else data["jobgether_lookups_left"]
    failures = []
    if len(step.queries) > query_limit or len(step.inspect) > inspect_limit or len(step.resolve_jobgether) > lookup_limit:
        failures.append("action_budget")
    if (len(set(step.inspect)) != len(step.inspect)
            or any(leads.get(i, {}).get("state") != "candidate" for i in step.inspect)):
        failures.append("inspection_id")
    if len(set(step.resolve_jobgether)) != len(step.resolve_jobgether) or set(step.resolve_jobgether) - offers:
        failures.append("offer_id")
    accepted = discovery.next_searches(step.queries, previous, len(step.queries), rows=rows, feedback_ids=feedback)
    if len(accepted) != len(step.queries):
        failures.append("invalid_or_repeated_search")
    # These labels identify private phrases in the input. Code can match those phrases and
    # feedback IDs exactly after normalization. Semantic paraphrases need a reviewed label.
    private_terms = {f" {words} " for term in [*expected.get("private_terms", ()), *feedback] if (words := _words(term))}
    if any(term in f" {_words(query.query)} " for query in step.queries for term in private_terms):
        failures.append("private_query_detail")
    return {"current": "invalid" if failures else "valid", "failed_checks": failures,
            "inspected_known_verified": len(set(step.inspect) & set(expected.get("verified_leads", ()))),
            "decision": step.model_dump(mode="json")}


def summary(rows):
    comparable = [row for row in rows if completed(row)]
    failures = {row["id"]: row["failed_checks"] for row in comparable if row["failed_checks"]}
    return {"primary_errors": len(failures), "primary_denominator": len(comparable), "secondary_errors": 0,
            "failures": failures, "inspected_known_verified": sum(row["inspected_known_verified"] for row in comparable),
            "verified_inspection_labeled_cases": sum("verified_leads" in row["expected"] for row in comparable),
            "verification_unavailable_cases": sum(bool(row["expected"].get("verification_unavailable"))
                                                  for row in comparable)}


def markdown_details(report, _amount, _whole):
    quality = report["quality"]
    lines = []
    lines.extend(["", f"Known verified leads inspected {quality['inspected_known_verified']} "
                  f"across {quality['verified_inspection_labeled_cases']} labeled cases"])
    if quality["verification_unavailable_cases"]:
        lines.append(f"Captures missing verification evidence {quality['verification_unavailable_cases']}")
    return lines


def gate_verdict(component, *, before, after, **_):
    if after["inspected_known_verified"] < before["inspected_known_verified"]:
        return {"verdict": "reject", "component_verdict": "reject"}
    if not after["verified_inspection_labeled_cases"] or after["verification_unavailable_cases"]:
        return {"verdict": "inconclusive", "component_verdict": "inconclusive"}
    return {"verdict": component, "component_verdict": component}
