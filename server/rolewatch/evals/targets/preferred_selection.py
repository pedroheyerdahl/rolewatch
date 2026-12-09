"""Evaluate the production shortlist against references for the entire pool."""
import json
from pathlib import Path

from ... import preferred
from ...store import digest
from ..scorecard import completed, total

REFERENCES = ("verified", "not an opening", "unknown")
DEFAULT_DATASET = "tests/fixtures/preferred_selection_eval.json"


def cases(args):
    path = args.dataset or Path(__file__).resolve().parents[3] / DEFAULT_DATASET
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data["cases"]:
        raise ValueError("No preferred-employer selection pools to score.")
    panel = {"version": data["version"], "digest": digest(data["cases"])}
    for row in data["cases"]:
        reference = row["expected"]
        ids = {str(result["id"]) for result in row["input"]["results"]}
        if set(reference) != ids or set(reference.values()) - set(REFERENCES):
            raise ValueError(f"Case {row['id']} must label every result exactly once.")
        yield {**row, "panel": panel, "steps": ("preferred_selection",), "providers": ("openai",)}


def run(case):
    return preferred.select_results(case["input"])


def score(case, selected):
    reference = {int(key): value for key, value in case["expected"].items()}
    verified = {key for key, value in reference.items() if value == "verified"}
    other = {key for key, value in reference.items() if value == "not an opening"}
    unknown = reference.keys() - verified - other
    selected_ids = set(selected)
    return {"selected_ids": selected, "missed_openings": len(verified - selected_ids),
            "unproductive_selections": len(other & selected_ids), "verified_in_pool": len(verified),
            "non_openings_in_pool": len(other), "unknown_in_pool": len(unknown),
            "unknown_selected": len(unknown & selected_ids),
            "verified_selected": len(verified & selected_ids)}


def summary(rows):
    valid = [row for row in rows if completed(row)]
    counts = {field: sum(row[field] for row in valid) for field in
              ("missed_openings", "unproductive_selections", "verified_in_pool", "non_openings_in_pool",
               "unknown_in_pool", "unknown_selected", "verified_selected")}
    verified = counts["verified_selected"]
    dollars = total(row["cost_usd"] for row in rows)
    requests = sum(len(row["calls"]) for row in rows)
    return {**counts, "companies": len(valid), "primary_errors": counts["missed_openings"],
            "secondary_errors": counts["unproductive_selections"],
            "primary_denominator": counts["verified_in_pool"],
            "secondary_denominator": counts["non_openings_in_pool"],
            "verified_openings_per_employer": verified / len(valid) if valid else None,
            "selection_requests_per_verified_opening": requests / verified if verified else None,
            "usd_per_verified_opening": dollars / verified if dollars is not None and verified else None}


if __name__ == "__main__":
    from ._verification_build import build_main, preferred_selection_dataset

    build_main("preferred_selection", preferred_selection_dataset, default_max_usd="2.25")


def markdown_details(report, _amount, _whole):
    quality = report["quality"]
    lines = []
    lines.extend(["", f"Employers {quality['companies']} · unknown results {quality['unknown_in_pool']} · "
                  f"unknown results shortlisted {quality['unknown_selected']}",
                  f"Missed openings {quality['missed_openings']} · "
                  f"non-openings shortlisted {quality['unproductive_selections']}"])
    return lines
