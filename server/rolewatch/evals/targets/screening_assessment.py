"""Score the Luna assessment before confirmation or research."""
import json
from pathlib import Path

from ... import graph
from ..scorecard import completed
from . import screening


def cases(args):
    fixtures = Path(__file__).resolve().parents[3] / "tests" / "fixtures"
    path = args.dataset or fixtures / "screening_eval.json"
    panel = json.loads(path.read_text(encoding="utf-8"))
    labels = panel.get("assessment_labels", {})
    if path.resolve() == (fixtures / "screening_eval.json").resolve():
        labels = json.loads((fixtures / "screening_assessment_labels.json").read_text(encoding="utf-8"))
    for case in screening.node_cases(args, "screening_eval.json", ("screening_assessment",), ("openai",), after_gate=True):
        yield {**case, "expected": {**case["expected"], **labels.get(case["id"], {})}}


def run(case):
    return graph.assess({"input": case["input"]})["draft"]


def score(case, draft):
    card = screening.proposed_card(case["input"], draft)
    recommended = (card["outcome"] in ("strong", "plausible") and card.get("location_scope") != "excluded"
                   and card.get("primary_work") == "target" and card.get("requirements_fit") in ("met", "gaps"))
    checks = {field: actual for field, actual in {"recommended": recommended,
              "profile_question_warranted": bool(card.get("profile_question"))}.items()
              if field in case["expected"] and actual != case["expected"][field]}
    policy_case = {**case, "expected": {key: value for key, value in case["expected"].items()
                                       if key in screening.EXPECTED_FIELDS}}
    scored = screening.score_node(policy_case, card, recommended=recommended)
    posting = case["input"]["posting"]
    fact_ids = {fact["id"] for fact in draft.facts}
    evidence = draft.findings.evidence if isinstance(draft.findings, graph.ModelAssessment) else ()
    invalid = [item.quote for item in evidence if not graph.matching_posting_quote(item.quote, posting["description"])
               or not fact_ids.issuperset(item.fact_ids)]
    scored.update(citations=len(evidence), invalid_citations=len(invalid))
    if invalid:
        scored["failed_checks"]["ungrounded_citations"] = invalid
    scored["failed_checks"].update(checks)
    return scored


def summary(rows):
    base = screening.summary(rows)
    usable = [row for row in rows if row["current"] != "unavailable"]
    dimensions, criteria = {}, {}
    for row in usable:
        for field in row["expected"].keys() - {"outcome", "criterion"}:
            counts = dimensions.setdefault(field, {"labeled": 0, "failed": 0})
            counts["labeled"] += 1
            counts["failed"] += field in row["failed_checks"]
        if criterion := row["expected"].get("criterion"):
            counts = criteria.setdefault(criterion, {"labeled": 0, "false_drops": 0, "missed_conflicts": 0})
            counts["labeled"] += 1
            counts["false_drops"] += row["id"] in base["false_drops"]
            counts["missed_conflicts"] += row["id"] in base["missed_conflicts"]
    citations = sum(row["citations"] for row in usable)
    invalid = sum(row["invalid_citations"] for row in usable)
    return {**base, "dimensions": dimensions, "by_criterion": criteria, "citations": citations,
            "invalid_citations": invalid, "citation_correctness": (citations - invalid) / citations if citations else None}


def gate_verdict(component, *, report, baseline, **_):
    lost = {}
    for item in report["items"]:
        previous = baseline.get(item["id"], {})
        if not previous or not completed(previous) or not completed(item):
            continue
        for feature in ("recommended", "profile_question_warranted"):
            if (item["expected"].get(feature) is True and feature not in previous.get("failed_checks", {})
                    and item["failed_checks"].get(feature) is False):
                lost.setdefault(item["id"], []).append(feature)
    return {"verdict": "reject" if lost else component, "component_verdict": component, "lost_screening_features": lost}
