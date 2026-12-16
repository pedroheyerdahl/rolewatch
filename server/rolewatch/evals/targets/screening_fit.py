"""Evaluate the fit step alone on the screening panel's cases that it decides.

Facts and `check` are left out: a case whose expected exclusion is a setting `check` decides is not a fit case.
"""
from pathlib import Path
from types import SimpleNamespace

from ... import graph
from ...eligibility import check
from . import screening
from .screening import FIT_STEPS, decision_evidence, fixture_panel, fixture_score

DEFAULT_DATASET = "tests/fixtures/screening_eval.json"
FIT_CRITERIA = {"skills", "avoid_required_duties", "languages", "qualification"}
FIT_FIELDS = ("outcome", "primary_work", "requirements_fit", "screening_criterion", "evidence", "missing_skills")


def fit_case(expected):
    return (expected["outcome"] == "visible" or expected.get("screening_criterion") in FIT_CRITERIA
            or expected.get("primary_work") == "other" or expected.get("requirements_fit") == "conflict")


def cases(args):
    panel, rows = fixture_panel(Path(args.dataset))
    for row in rows:
        if fit_case(row["expected"]):
            expected = {field: row["expected"][field] for field in FIT_FIELDS if field in row["expected"]}
            yield {"id": row["version"], "group": row["group"] or row["version"], "split": row["split"] or "development",
                   "panel": panel, "input": row["input"], "expected": expected, "steps": FIT_STEPS,
                   "providers": ("openai",), "report_fields": {"current": "unavailable"}}


def run(case):
    state = {"input": case["input"], "stages": {}}
    state["check"] = check(graph.facts_of(state), graph.settings(case["input"]))
    update = graph.fit(state, SimpleNamespace(context=None)).update
    return graph.card({**state, **update}, update["fit"])


def score(case, card):
    scored = {"result": decision_evidence(card, include_profile_question=True), "current": card["outcome"]}
    return {**scored, "failed_checks": fixture_score({**scored, "expected": case["expected"]}) or {}}


# Fit rows meet the screening panel's contract, so screening scores them.
summary = screening.summary
markdown_details = screening.markdown_details
