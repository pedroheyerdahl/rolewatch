"""Evaluate the fit step alone on the screening panel's cases that it decides.

The description stage runs first, as it does before the fit step in the funnel. `check` decides nothing here: a case
whose expected exclusion is a setting `check` decides is not a fit case.
"""
from pathlib import Path
from types import SimpleNamespace

from ... import graph
from ...eligibility import check
from .screening import FIT_STEPS, decision_evidence, fixture_panel, fixture_score

DEFAULT_DATASET = "tests/fixtures/screening_eval.json"
FIT_CRITERIA = {"skills", "avoid_required_duties", "languages", "qualification"}
FIT_FIELDS = ("outcome", "primary_work", "requirements_fit", "screening_criterion", "evidence")


def fit_case(expected):
    return (expected["outcome"] == "visible" or expected.get("screening_criterion") in FIT_CRITERIA
            or expected.get("primary_work") == "other" or expected.get("requirements_fit") == "conflict")


def cases(args):
    if args.workspace is not None or args.current_brief:
        raise ValueError("The fit step uses the panel's profiles. Omit --workspace and --current-brief.")
    path = Path(args.dataset)
    panel, rows = fixture_panel(path)
    for row in rows:
        if fit_case(row["expected"]):
            expected = {field: row["expected"][field] for field in FIT_FIELDS if field in row["expected"]}
            yield {"id": row["version"], "group": row["group"] or row["version"], "split": row["split"] or "development",
                   "panel": panel, "input": row["input"], "expected": expected,
                   "steps": ("description_location", "description_facts", *FIT_STEPS),
                   "providers": ("openai",), "report_fields": {"current": "unavailable"}}


def run(case):
    # The fit step follows the description stage, whose statements it can read in place of the description.
    state = {"input": case["input"], "stages": {}}
    state |= graph.description_stage(state, SimpleNamespace(context=None)).update
    state["check"] = check(graph.facts_of(state), graph.settings(case["input"]))
    update = graph.fit(state, SimpleNamespace(context=None)).update
    return graph.card({**state, **update}, update["fit"])


def score(case, card):
    scored = {"result": decision_evidence(card, include_profile_question=True), "current": card["outcome"]}
    return {**scored, "failed_checks": fixture_score({**scored, "expected": case["expected"]}) or {}}


def summary(rows):
    done = [row for row in rows if row.get("status") == "ok"]
    false_drops = sorted(row["id"] for row in done if row["failed_checks"].get("outcome") == "excluded")
    missed = sorted(row["id"] for row in done if row["failed_checks"].get("outcome") == "visible")
    return {"false_drops": false_drops, "missed_conflicts": missed,
            "failures": {row["id"]: row["failed_checks"] for row in done if row["failed_checks"]},
            "primary_errors": len(false_drops), "primary_denominator": len(done),
            "secondary_errors": len(missed), "secondary_denominator": len(done)}
