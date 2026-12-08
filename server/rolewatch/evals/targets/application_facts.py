"""Evaluate the requirement facts read from application forms.

The incident set's forms are the committed panel. The private posting facts sample, whose builder reads each form
once into the same shape, is the frozen sample:

    python -m rolewatch.evals application_facts --dataset ../data/evals/posting-facts-v2-6b
"""
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import get_args

from ... import application_facts as step
from ...boards.application import Form
from ...posting_facts import AUTHORIZATION_KINDS
from ...store import digest
from ..posting_facts_sample import FORM_READER, SAMPLE_VERSION
from ..recordings import private_path
from ..scorecard import completed

STEP = "application_requirements"
DEFAULT_DATASET = "tests/fixtures/posting_facts_eval.json"
STATES = get_args(Form.model_fields["state"].annotation)
CHECKS = ("missed_requirement", "invented_requirement", "wrong_country", "wrong_state")


def stored_form(application):
    """A form saved in the incident set's shape, which the posting facts sample shares."""
    if application["state"] != "read":
        return Form(state=application["cause"])
    # The incident set cites a question by its position, so that position is its ID.
    return Form(state="read", questions=[
        {"id": f"questions[{index}]", "label": question["text"], "required": question["required"],
         "options": question["options"]}
        for index, question in enumerate(application["questions"])])


def incident_expected(case):
    application = case["posting"]["application"]
    if application["state"] != "read":
        return {"state": "unread", "cause": application["cause"], "requirements": []}
    claims = case["expected_facts"].get("application_requirements", {}).get("claims", [])
    found = sorted({(claim["ref"], claim["value"]["kind"], claim["value"]["country"])
                    for claim in claims if claim["source"] == "application_form"}, key=str)
    return {"state": "stated" if found else "unstated", "cause": None, "requirements": [list(item) for item in found]}


def panel_cases(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    panel = {"version": data["version"], "digest": digest(data)}
    for case in data["cases"]:
        yield {"id": case["id"], "group": case["group"], "split": case["split"], "panel": panel,
               "input": {"form": stored_form(case["posting"]["application"]).model_dump(mode="json")},
               "expected": incident_expected(case), "steps": (STEP,), "providers": ("openai",),
               "report_fields": {"board_kind": case["posting"]["board"]["kind"]}}


def confirmed_countries(directory):
    """Authorization countries from the sample's review rows the owner marked confirmed."""
    review = private_path(directory / "review.csv")
    if not review.exists():
        return {}
    with review.open(encoding="utf-8", newline="") as file:
        return {row["case_id"]: row["authorization_country"].strip().upper() for row in csv.DictReader(file)
                if row.get("confirmed", "").strip().casefold() in ("yes", "y", "true", "1", "x")}


def sample_cases(directory):
    data = json.loads(private_path(directory / "sample.json").read_text(encoding="utf-8"))
    if (data["version"], data.get("reader")) != (SAMPLE_VERSION, FORM_READER):
        raise ValueError(f"The sample is {data['version']} read by {data.get('reader')}. Build a {SAMPLE_VERSION} sample "
                         f"read by {FORM_READER} in a new directory.")
    confirmed = confirmed_countries(directory)
    for case in data["cases"]:
        # A row the owner has not confirmed has no reference.
        expected = {"authorization_country": confirmed[case["id"]]} if case["id"] in confirmed else {}
        yield {"id": case["id"], "group": case["employer"], "split": "sample", "workspace": case["workspace"],
               "traffic": True, "input": {"form": stored_form(case["form"]).model_dump(mode="json")},
               "expected": expected, "steps": (STEP,), "providers": ("openai",),
               "report_fields": {"board_kind": case["board_kind"]}}


def cases(args):
    if args.workspace is not None or args.current_brief:
        raise ValueError("Application forms are frozen inputs. Omit --workspace and --current-brief.")
    path = Path(args.dataset) if args.dataset else Path(__file__).resolve().parents[3] / DEFAULT_DATASET
    return sample_cases(path) if path.is_dir() else panel_cases(path)


def run(case):
    form = Form.model_validate(case["input"]["form"])
    fact = step.application_facts(form).application_requirements
    return {"state": fact.state, "cause": fact.unread_cause,
            "requirements": sorted({(claim.ref, claim.value.kind, claim.value.country) for claim in fact.claims}, key=str),
            "form_state": form.state}


def countries_by_question(requirements):
    """The set of countries claimed for each (question, kind), so an extra country is a wrong country."""
    found = defaultdict(set)
    for ref, kind, country in requirements:
        found[(ref, kind)].add(country)
    return found


def score(case, output):
    expected = case["expected"]
    actual = [tuple(item) for item in output["requirements"]]
    result = {"form_state": output["form_state"], "state": output["state"], "cause": output["cause"],
              "requirements": [list(item) for item in actual]}
    if not expected:
        checks = {}
    elif "authorization_country" in expected:
        # A confirmed sample row names the one country any authorization requirement names, or none.
        wanted = {expected["authorization_country"]} - {""}
        found = {country for _, kind, country in actual if kind in AUTHORIZATION_KINDS and country}
        checks = {"missed_requirement": len(wanted - found), "invented_requirement": len(found - wanted),
                  "wrong_country": 0, "wrong_state": 0}
    else:
        wanted, found = countries_by_question(map(tuple, expected["requirements"])), countries_by_question(actual)
        checks = {"missed_requirement": len(wanted.keys() - found.keys()),
                  "invented_requirement": len(found.keys() - wanted.keys()),
                  "wrong_country": sum(found[key] != countries for key, countries in wanted.items() if key in found),
                  "wrong_state": int((output["state"], output["cause"]) != (expected["state"], expected["cause"]))}
    return {**result, "failed_checks": {name: count for name, count in checks.items() if count}}


def summary(rows):
    done = [row for row in rows if completed(row)]
    totals = Counter()
    for row in done:
        totals.update(row["failed_checks"])
    forms = defaultdict(Counter)
    runs = defaultdict(set)
    for row in done:
        if row.get("repeat", 1) == 1:
            forms[row["board_kind"]][row["form_state"]] += 1
        runs[row["id"].split("#")[0]].add(json.dumps([row["state"], row["cause"], row["requirements"]]))
    unstable = sorted(case_id for case_id, answers in runs.items() if len(answers) > 1)
    # Only rows with a reference are scored. An unconfirmed sample row has none.
    judged = [row for row in done if row["expected"]]
    return {
        "checks": {check: totals[check] for check in CHECKS},
        "forms_by_board_kind": {kind: {state: counts[state] for state in STATES} for kind, counts in sorted(forms.items())},
        "unstable_cases": unstable,
        "failures": {row["id"]: sorted(row["failed_checks"]) for row in done if row["failed_checks"]},
        # An invented requirement, a wrong country, or an answer that changes across runs can exclude a posting the
        # user should see.
        "primary_errors": sum(bool(row["failed_checks"].keys() & {"invented_requirement", "wrong_country"})
                              or row["id"].split("#")[0] in unstable for row in judged),
        "primary_denominator": len(judged),
        "secondary_errors": sum(bool(row["failed_checks"].keys() & {"missed_requirement", "wrong_state"})
                                for row in judged),
        "secondary_denominator": len(judged),
    }


def markdown_details(report, _amount, _whole):
    quality = report["quality"]
    lines = ["", f"Checks `{quality['checks']}` · cases that differ across runs `{quality['unstable_cases']}`", "",
             "| Board kind | Read | No reader | Read failed |", "| --- | ---: | ---: | ---: |"]
    for kind, counts in quality["forms_by_board_kind"].items():
        lines.append(f"| {kind} | {counts['read']} | {counts['no_reader']} | {counts['read_failed']} |")
    return lines
