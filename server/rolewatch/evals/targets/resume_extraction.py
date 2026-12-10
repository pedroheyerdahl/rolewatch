"""Evaluate field recall, original role attribution, and grounding in résumé import."""
from collections import defaultdict

from ... import resume
from ..scorecard import completed
from ._panel import case_input, read_panel
from ...text import text_key

STEP = "resume_extraction"
DEFAULT_DATASET = "tests/fixtures/resume_eval.json"
RECORDS = resume.RECORD_ANCHORS
KINDS = (*RECORDS, "responsibilities", "skills", "languages")


def cases(args):
    data, panel = read_panel(args.dataset)
    for row in data["cases"]:
        yield case_input(row, panel, STEP, {"text": row["text"]}, row["expected"])


def run(case):
    text = case["input"]["text"]
    return resume.ground_suggestions(text, resume.read_suggestions(text))


def matched_rows(section, expected, actual):
    anchor = RECORDS[section]
    expected_values = [{field: text_key(value) for field, value in reference.items()
                        if field != "responsibilities" and value} for reference in expected]
    remaining = {item["id"]: item for item in actual}
    exact_matches = [remaining.pop(resume.resume_record_id(section, values), None) for values in expected_values]
    for reference, values, found in zip(expected, expected_values, exact_matches, strict=True):
        if found is None:
            candidates = (item for item in remaining.values() if text_key(item[anchor]) == values[anchor])
            found = max(candidates, key=lambda item: sum(text_key(item[field]) == value
                                                        for field, value in values.items()), default={})
            if found:
                del remaining[found["id"]]
        yield reference, values, found
    for item in remaining.values():
        yield {}, {}, item


def score(case, grounding):
    actual = grounding.sections | {"skills": grounding.skills, "languages": grounding.languages}
    expected = case["expected"]
    recall = {kind: {"found": 0, "expected": 0} for kind in KINDS}
    ownership = defaultdict(set)
    for index, role in enumerate(expected.get("work_history", [])):
        for duty in role.get("responsibilities", []):
            ownership[text_key(duty)].add(index)
    wrong_role = 0
    for section in RECORDS:
        expected_rows = expected.get(section, [])
        for index, (reference, values, found) in enumerate(matched_rows(section, expected_rows, actual[section])):
            recall[section]["expected"] += len(values)
            recall[section]["found"] += sum(text_key(found.get(field, "")) == value
                                            for field, value in values.items())
            if section == "work_history":
                wanted = {text_key(value) for value in reference.get("responsibilities", [])}
                source_keys = [text_key(value) for value in grounding.sources.get(found.get("id"), [])]
                display_keys = [text_key(value) for value in found.get("responsibilities", [])]
                recall["responsibilities"]["expected"] += len(wanted)
                recall["responsibilities"]["found"] += len(wanted.intersection(source_keys))
                wrong_role += sum(
                    any(value in ownership and index not in ownership[value] for value in (source, display))
                    for source, display in zip(source_keys, display_keys, strict=True)
                )
    for kind in ("skills", "languages"):
        wanted = {text_key(value) for value in expected.get(kind, [])}
        got = {text_key(value) for value in actual[kind]}
        recall[kind] = {"found": len(wanted & got), "expected": len(wanted)}
    missed = sum(value["expected"] - value["found"] for value in recall.values())
    failed = [check for check, count in (("missed_fields", missed),
                                         ("misattributed_responsibilities", wrong_role)) if count]
    return {"recall": recall, "grounding": {"rejected": sum(grounding.rejected.values()), "proposed": grounding.proposed},
            "missed_fields": missed,
            "misattributed_responsibilities": wrong_role, "failed_checks": failed}


def summary(rows):
    rows = [row for row in rows if completed(row)]
    recall = {kind: {field: sum(row["recall"][kind][field] for row in rows) for field in ("found", "expected")}
              for kind in KINDS}
    proposed = sum(row["grounding"]["proposed"] for row in rows)
    rejected = sum(row["grounding"]["rejected"] for row in rows)
    missed = sum(row["missed_fields"] for row in rows)
    wrong_role = sum(row["misattributed_responsibilities"] for row in rows)
    return {"recall": recall, "missed_fields": missed, "misattributed_responsibilities": wrong_role,
            "grounding": {"rejected": rejected, "proposed": proposed,
                          "rejected_share": rejected / proposed if proposed else None},
            "primary_denominator": len(rows),
            "primary_errors": sum(bool(row["missed_fields"] or row["misattributed_responsibilities"]) for row in rows),
            "secondary_errors": rejected, "secondary_denominator": proposed}
