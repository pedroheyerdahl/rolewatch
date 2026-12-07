"""Score the unconfirmed early-exclusion proposals and continuation rate."""
from ... import graph, jev
from . import screening


def cases(args):
    rows = screening.node_cases(args, "screening_eval.json", ("early_exclusion",), ("jev",), after_gate=True)
    for row in rows:
        posting = row["input"]["posting"]
        if jev.posting_passages(posting, graph.posting_sources(posting)[0]):
            yield {**row, "route": "jev"}


def run(case):
    return graph.early_exclusion({"input": case["input"]}).update


def score(case, output):
    if "draft" not in output:
        return {"status": "incomplete", "current": "unavailable", "screening_issues": output["screening_issues"]}
    card = screening.proposed_card(case["input"], output["draft"], early=True)
    return screening.score_node(case, card, abstained=card["outcome"] != "excluded")


def summary(rows):
    base = screening.summary(rows)
    usable = [row for row in rows if row["current"] != "unavailable"]
    exclusions = [row for row in usable if not row["abstained"]]
    true = sum(row["expected"]["outcome"] == "excluded" and "evidence" not in row["failed_checks"]
               for row in exclusions)
    expected = sum(row["expected"]["outcome"] == "excluded" for row in usable)
    return {**base, "verified_false_drops": base["false_drops"], "true_conflicts_caught": true,
            "exclusion_precision": true / len(exclusions) if exclusions else None,
            "conflict_recall": true / expected if expected else None,
            "abstentions": len(usable) - len(exclusions),
            "continuation_rate": (len(usable) - len(exclusions)) / len(usable) if usable else None}
