"""Score board facts against the incident set: facts missed and facts wrong, per field and per board kind.

    python -m rolewatch.evals posting_facts_board

Board facts are code, so the target makes no provider call. A case's reference is every board claim its expected
facts hold. A fact field with no board claim in the reference expects none from the board.
"""
import json
from collections import Counter
from pathlib import Path

from ...boards.facts import board_facts
from ...posting_facts import PostingFacts
from ...store import digest
from ..scorecard import completed

HAS_IMPACT_GATE = False
DEFAULT_DATASET = "tests/fixtures/posting_facts_eval.json"


def board_claims(facts):
    """Each field's board claims, in a form that compares equal when the claims do. Only form claims set required."""
    return {name: sorted(json.dumps({key: value for key, value in claim.items() if key != "required"},
                                    sort_keys=True, ensure_ascii=False)
                         for claim in fact.get("claims", ()) if claim["source"] == "board_field")
            for name, fact in facts.items()}


def cases(args):
    path = args.dataset or Path(__file__).resolve().parents[3] / DEFAULT_DATASET
    data = json.loads(path.read_text(encoding="utf-8"))
    panel = {"version": data["version"], "digest": digest(data["cases"])}
    for row in data["cases"]:
        posting = row["posting"]
        yield {"id": row["id"], "group": row["group"], "split": row["split"], "panel": panel,
               "input": {"kind": posting["board"]["kind"], "payload": posting["board"]["payload"],
                         "employer": posting["employer"]},
               "expected": board_claims(row["expected_facts"]),
               "steps": (), "providers": ()}


def run(case):
    source = case["input"]
    return board_facts(source["kind"], source["payload"], {"company": source["employer"]}).model_dump(mode="json")


def score(case, output):
    found, expected = board_claims(output), case["expected"]
    missed, wrong = {}, {}
    for name in PostingFacts.model_fields:
        if lost := (Counter(expected.get(name, ())) - Counter(found.get(name, ()))).total():
            missed[name] = lost
        if extra := (Counter(found.get(name, ())) - Counter(expected.get(name, ()))).total():
            wrong[name] = extra
    return {"kind": case["input"]["kind"], "missed": missed, "wrong": wrong,
            "expected_claims": sum(map(len, expected.values())), "found_claims": sum(map(len, found.values())),
            "failed_checks": sorted({*missed, *wrong})}


def summary(rows):
    valid = [row for row in rows if completed(row)]
    by_field, by_kind = Counter(), {}
    for row in valid:
        kind = by_kind.setdefault(row["kind"], Counter(cases=0))
        kind["cases"] += 1
        for error in ("missed", "wrong"):
            for name, count in row[error].items():
                by_field[f"{name}.{error}"] += count
                kind[error] += count
    missed, wrong = (sum(sum(row[error].values()) for row in valid) for error in ("missed", "wrong"))
    # Primary errors are facts missed, and secondary errors are facts wrong.
    return {"primary_errors": missed, "secondary_errors": wrong,
            "primary_denominator": sum(row["expected_claims"] for row in valid),
            "secondary_denominator": sum(row["found_claims"] for row in valid),
            "by_field": dict(sorted(by_field.items())),
            "by_kind": {kind: dict(counts) for kind, counts in sorted(by_kind.items())},
            "failures": {row["id"]: row["failed_checks"] for row in valid if row["failed_checks"]}}


def markdown_details(report, _amount, _whole):
    quality = report["quality"]
    lines = ["", "| Board kind | Cases | Facts missed | Facts wrong |", "| --- | ---: | ---: | ---: |"]
    for kind, counts in quality["by_kind"].items():
        lines.append(f"| {kind} | {counts['cases']} | {counts.get('missed', 0)} | {counts.get('wrong', 0)} |")
    if quality["by_field"]:
        lines.extend(["", "| Field and error | Facts |", "| --- | ---: |"])
        lines.extend(f"| `{name}` | {count} |" for name, count in quality["by_field"].items())
    return lines
