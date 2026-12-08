"""Evaluate whether index dedup merges only postings that are the same opening."""
import argparse
import json
import random
from collections import Counter
from datetime import timedelta
from pathlib import Path

from ... import index_dedup, index_store, store
from ...queues import COMPANY_NAME_KEY_SQL
from ..recordings import PRIVATE_EVALS, private_path, write_atomic
from ..scorecard import completed
from .profile_panel import read_panel

STEP = "index_dedup"
DEFAULT_DATASET = "tests/fixtures/index_dedup_eval.json"
LABELS = ("same", "different")
BANDS = {"same": "similarity_same", None: "model", "different": "similarity_different"}
POSTING_FIELDS = ("title", "company", "location", "description", "workplace")


def cases(args):
    data, panel = read_panel(args, DEFAULT_DATASET)
    for row in data["cases"]:
        if row.get("expected") not in LABELS:
            raise ValueError(f"Case {row['id']} needs an expected label: same or different.")
        yield {"id": row["id"], "group": row["group"], "split": row["split"], "panel": panel,
               "input": row["input"], "expected": row["expected"], "steps": (STEP,), "providers": ("openai",),
               "report_fields": {"kind": row.get("kind")}}


def run(case):
    verdict, evidence = index_dedup.decide(case["input"]["first"], case["input"]["second"])
    return {"verdict": verdict, **evidence}


def score(case, output):
    merged = output["verdict"] == "same"
    failed = (["different_openings_merged"] if merged and case["expected"] == "different"
              else ["duplicate_left_separate"] if not merged and case["expected"] == "same" else [])
    return {**output, "failed_checks": failed}


def summary(rows):
    rows = [row for row in rows if completed(row)]
    expected = Counter(row["expected"] for row in rows)
    failed = Counter(check for row in rows for check in row["failed_checks"])
    return {"pairs": len(rows), "by_method": dict(Counter(row["method"] for row in rows)),
            "by_verdict": dict(Counter(row["verdict"] for row in rows)),
            "model_share": sum(row["method"] == "model" for row in rows) / len(rows) if rows else None,
            "primary_errors": failed["different_openings_merged"], "primary_denominator": expected["different"],
            "secondary_errors": failed["duplicate_left_separate"], "secondary_denominator": expected["same"]}


def markdown_details(report, _amount, _whole):
    quality = report["quality"]
    methods = " · ".join(f"{method} {count}" for method, count in sorted(quality["by_method"].items()))
    return ["", f"Pairs {quality['pairs']} · decided by {methods}",
            f"Different openings merged {quality['primary_errors']} of {quality['primary_denominator']} · "
            f"duplicates left separate {quality['secondary_errors']} of {quality['secondary_denominator']}"]


def build(per_band, seed=0):
    """Sample candidate pairs from the index, the same number from each band, for the owner to label.

    Pairs drop their boards. A pair one board lists at once then stands in for a repost, which the index sees only
    across crawls."""
    pairs = {band: [] for band in BANDS.values()}
    with store.db(control=True, read_snapshot=True) as conn:
        employers = conn.execute(f"""
            SELECT {COMPANY_NAME_KEY_SQL.format('o.employer')} AS employer,
                   count(DISTINCT p.source_id)>1 AS boards
            FROM rolewatch_index.openings o JOIN rolewatch_index.posting_presence p ON p.opening_id=o.id
            WHERE o.state<>'merged' GROUP BY 1 ORDER BY 1""").fetchall()
        random.Random(seed).shuffle(employers)
        # Employers on several boards come first, since only they yield pairs from two boards in one crawl.
        for employer in (row["employer"] for row in sorted(employers, key=lambda row: not row["boards"])):
            openings = index_store.employer_openings(conn, employer, timedelta(days=index_dedup.DEDUP_CLOSED_DAYS))
            if len(openings) < 2:
                continue
            postings = index_dedup.employer_postings(conn, openings)
            boards = {opening_id: set(posting.pop("sources")) for opening_id, posting in postings.items()}
            # One pair per employer and band keeps the sample from leaning on the largest employers.
            found = {}
            for index, new in enumerate(openings):
                # Same-board pairs are sampled too, so boards are left out of the check.
                older = [postings[row["id"]] for row in openings[:index]
                         if index_dedup.may_repeat({"title": new["title"]}, {"title": row["title"]})]
                for scores, posting in index_dedup.ranked_candidates(postings[new["id"]], older):
                    kind = "same_board" if boards[new["id"]] & boards[posting["opening_id"]] else "cross_board"
                    found.setdefault(BANDS[index_dedup.similarity_verdict(scores)],
                                     (postings[new["id"]], posting, scores, kind))
            for band, (first, second, scores, kind) in found.items():
                if len(pairs[band]) < per_band:
                    pairs[band].append({
                        "id": f"{first['opening_id']}:{second['opening_id']}", "group": employer, "split": "private",
                        "kind": kind, "band": band, "expected": None, "scores": scores,
                        "input": {"first": {field: first.get(field) or "" for field in POSTING_FIELDS},
                                  "second": {field: second.get(field) or "" for field in POSTING_FIELDS}}})
            if all(len(rows) >= per_band for rows in pairs.values()):
                break
    return {"version": "index-dedup-private-v1", "cases": [case for band in BANDS.values() for case in pairs[band]]}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Sample unlabeled index_dedup pairs from the index under data/evals/.")
    parser.add_argument("--out", type=Path, default=PRIVATE_EVALS / "index-dedup" / "pairs.json")
    parser.add_argument("--per-band", type=int, default=20)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    sample = build(args.per_band, args.seed)
    write_atomic(private_path(args.out), lambda handle: json.dump(sample, handle, indent=1, ensure_ascii=False))
    print(json.dumps(Counter(case["kind"] for case in sample["cases"])))


if __name__ == "__main__":
    main()
