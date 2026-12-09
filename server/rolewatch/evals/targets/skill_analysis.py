"""Evaluate skill extraction and supported fit claims on application batches."""
from ... import application_stats as stats
from ...screening_facts import matching_posting_quote
from ...resume import contains_text
from ..scorecard import completed
from ._profile_panel import case_input, parsed_outputs, read_panel

STEP = "skill_analysis"
DEFAULT_DATASET = "tests/fixtures/skill_analysis_eval.json"
PRIORITIES = ("required", "preferred")
SKILL_METRICS = ("expected", "found", "priority_supported")


def cases(args):
    data, panel = read_panel(args, DEFAULT_DATASET)
    for row in data["cases"]:
        postings = [{key: item[key] for key in ("id", "title", "description")} for item in row["postings"]]
        expected = {item["id"]: item["skills"] for item in row["postings"]}
        yield case_input(row, panel, STEP, {"postings": postings, **data["profile"]}, expected)


def returned_every_posting(postings, wanted_ids):
    return len(postings) == len(wanted_ids) and {item["id"] for item in postings} == wanted_ids


def run(case):
    inputs = case["input"]
    wanted_ids = {job["id"] for job in inputs["postings"]}
    with parsed_outputs(STEP) as raw:
        try:
            findings = stats.analyze_postings(inputs["postings"], inputs["facts"], inputs["missing"])
        except ValueError:
            if not raw or raw[0] is None or returned_every_posting(raw[0]["postings"], wanted_ids):
                raise
            # The production validator rejects the whole batch on missing or duplicate IDs.
            findings = {}
    return findings, raw[0]["postings"]


def extraction_errors(skills, fit_correct, unexpected):
    expected = sum(counts["expected"] for counts in skills.values())
    found = sum(counts["found"] for counts in skills.values())
    priority_supported = sum(counts["priority_supported"] for counts in skills.values())
    return {"missing_skill": expected - found, "incorrect_fit": found - fit_correct,
            "missing_priority_evidence": found - priority_supported, "unexpected_skill": unexpected}


def score(case, result):
    findings, raw = result
    expected = case["expected"]
    skills = {kind: dict.fromkeys(SKILL_METRICS, 0) for kind in PRIORITIES}
    unsupported, fit_correct, claims = [], 0, 0
    invalid_evidence, unexpected = 0, 0
    for job_id, references in expected.items():
        by_name = {stats.term_key(name): row for row in references for name in [row["name"], *row.get("aliases", [])]}
        found = {}
        for item in findings.get(job_id, []):
            name = stats.term_key(item["name"])
            reference = by_name.get(name)
            if reference is None:
                unexpected += 1
            else:
                quote = " ".join(item["quote"].split())
                if any(contains_text(quote, label) for label in (reference["name"], *reference.get("aliases", []))):
                    found.setdefault(reference["name"], []).append(item)
                else:
                    invalid_evidence += 1
                    reference = None
            if item["fit"] != "missing":
                claims += 1
                facts = set()
                if reference and (item["fit"] == "partial" or reference["fit"] == "documented"):
                    facts.update(reference["fact_ids"])
                if not facts.intersection(item["fact_ids"]):
                    unsupported.append({"posting": job_id, "skill": item["name"], "fact_ids": item["fact_ids"]})
        for row in references:
            received = found.get(row["name"], [])
            priority = skills[row["priority"]]
            priority["expected"] += 1
            priority["found"] += bool(received)
            priority["priority_supported"] += any(matching_posting_quote(row["evidence"], item["quote"])
                                                  is not None for item in received)
            fit_correct += any(item["fit"] == row["fit"] for item in received)
    returned_all = returned_every_posting(raw, expected.keys())
    checks = {"unsupported_claim": len(unsupported), "invalid_skill_evidence": invalid_evidence,
              "incomplete_batch": int(not returned_all), **extraction_errors(skills, fit_correct, unexpected)}
    failed = {check: count for check, count in checks.items() if count}
    return {"skills": skills, "fit_correct": fit_correct, "claims": claims,
            "unsupported_claims": len(unsupported), "unsupported": unsupported, "failed_checks": failed,
            "unexpected_skills": unexpected,
            "batch": {"expected": len(expected), "returned": len({row["id"] for row in raw} & expected.keys()),
                      "accepted": len(findings), "returned_all": returned_all}}


def summary(rows):
    completed_rows = [row for row in rows if completed(row)]
    skills = {kind: {field: sum(row["skills"][kind][field] for row in completed_rows)
                     for field in SKILL_METRICS} for kind in PRIORITIES}
    fit_correct = sum(row["fit_correct"] for row in completed_rows)
    claims = sum(row["claims"] for row in completed_rows)
    unsupported = sum(row["unsupported_claims"] for row in completed_rows)
    unexpected = sum(row.get("unexpected_skills", 0) for row in completed_rows)
    returned = sum(row["batch"]["returned"] for row in completed_rows)
    accepted = sum(row["batch"]["accepted"] for row in completed_rows)
    expected = sum(len(row["expected"]) for row in rows)
    expected_skills = sum(value["expected"] for value in skills.values())
    return {"skills": skills, "fit_correct": fit_correct, "claims": claims, "unsupported_claims": unsupported,
            "unexpected_skills": unexpected,
            "batches_returned_all": sum(row["batch"]["returned_all"] for row in completed_rows),
            "batches_total": len(rows), "postings_returned": returned, "postings_accepted": accepted,
            "postings_expected": expected,
            "primary_errors": unsupported, "primary_denominator": claims,
            "secondary_errors": sum(extraction_errors(skills, fit_correct, unexpected).values()),
            "secondary_denominator": expected_skills}
