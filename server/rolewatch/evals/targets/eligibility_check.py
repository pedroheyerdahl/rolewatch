"""Evaluate `check` on the incident set's expected facts. Code decides, so no provider is called.

A row the fit step decides expects `check` to continue.
"""
import json
from collections import Counter
from pathlib import Path

from ... import graph
from ...eligibility import RULE_FACTS, check
from ...posting_facts import PostingFacts
from .screening import fixture_panel

DEFAULT_DATASET = "tests/fixtures/posting_facts_eval.json"
HAS_IMPACT_GATE = False


def cases(args):
    if args.workspace is not None or args.current_brief:
        raise ValueError("The incident set holds its own facts and profiles. Omit --workspace and --current-brief.")
    path = Path(args.dataset) if args.dataset else Path(__file__).resolve().parents[3] / DEFAULT_DATASET
    panel, rows = fixture_panel(path)
    facts = {case["id"]: case["expected_facts"] for case in json.loads(path.read_text(encoding="utf-8"))["cases"]}
    for row in rows:
        expected = row["expected"]
        criterion = expected.get("screening_criterion")
        decided = criterion if criterion in RULE_FACTS else None
        yield {"id": row["version"], "group": row["group"], "split": row["split"], "panel": panel,
               "input": {"facts": facts[row["version"].split("--")[0]], "profile": row["input"]["profile"]},
               "expected": {"outcome": "excluded" if decided else "continue", "criterion": decided},
               "steps": (), "providers": (), "report_fields": {}}


def run(case):
    result = check(PostingFacts.model_validate(case["input"]["facts"]), graph.settings(case["input"]))
    return {"outcome": result.outcome, "criterion": result.criterion,
            "unknowns": sorted({(unknown.criterion, unknown.unread_cause or unknown.state)
                                for unknown in result.unknowns})}


def score(case, output):
    expected = case["expected"]
    checks = {}
    if output["outcome"] != expected["outcome"]:
        checks["false_drop" if output["outcome"] == "excluded" else "missed_conflict"] = 1
    elif output["criterion"] != expected["criterion"]:
        checks["wrong_criterion"] = 1
    return {**output, "unknowns": [list(item) for item in output["unknowns"]], "failed_checks": checks}


def summary(rows):
    done = [row for row in rows if row.get("status") == "ok"]
    totals = Counter()
    for row in done:
        totals.update(row["failed_checks"])
    return {"checks": dict(totals), "failures": {row["id"]: sorted(row["failed_checks"]) for row in done
                                                 if row["failed_checks"]},
            "primary_errors": totals["false_drop"], "primary_denominator": len(done),
            # A wrong criterion still decides visibility correctly. It is reported, not counted.
            "secondary_errors": totals["missed_conflict"],
            "secondary_denominator": len(done)}
