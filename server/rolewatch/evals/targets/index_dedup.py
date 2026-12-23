"""Evaluate whether index dedup merges only postings that are the same opening."""
import argparse
import json
import random
from collections import Counter
from datetime import timedelta
from itertools import batched
from pathlib import Path

from ... import index_dedup, index_openings, index_version, store
from ..recordings import PRIVATE_EVALS, private_path, write_json
from ..scorecard import completed
from ._panel import case_input, read_panel

STEP = "index_dedup"
DEFAULT_DATASET = "tests/fixtures/index_dedup_eval.json"
LABELS = ("same", "different")
BANDS = {"same": "similarity_same", None: "model", "different": "similarity_different"}
POSTING_FIELDS = ("title", "company", "location", "description")


def cases(args):
    data, panel = read_panel(args.dataset)
    for row in data["cases"]:
        if row.get("expected") not in LABELS:
            raise ValueError(f"Case {row['id']} needs an expected label: same or different.")
        yield case_input(row, panel, STEP, row["input"], row["expected"], report_fields={"kind": row.get("kind")})


def _comparable(posting):
    """A labeled posting as dedup compares it, with the board facts production compared when the case saved them,
    else its place read the way a Greenhouse board's location is."""
    facts = posting.get("board_facts") or index_version.read_board_facts(
        "greenhouse", {**posting, "raw": {"location": {"name": posting["location"]}}})
    return index_dedup.comparable(posting, facts, posting.get("sources") or ())


def run(case):
    verdict, evidence = index_dedup.decide(_comparable(case["input"]["first"]), _comparable(case["input"]["second"]))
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

    Pairs are the ones production compares, so a board never lists both at once. A pair one board has listed, the
    older posting now closed, is a repost across crawls."""
    pairs = {band: [] for band in BANDS.values()}
    groups = set()
    with store.db(control=True, read_snapshot=True) as conn:
        # One opening per employer and role, in a seeded order, so the sample does not lean on the largest employers.
        openings = [row["id"] for row in conn.execute("""
            SELECT DISTINCT ON (employer_key,role_key) id FROM rolewatch_index.openings
            WHERE state<>'merged' AND employer_key IS NOT NULL AND role_key<>''
            ORDER BY employer_key,role_key,md5(id::text||%s)""", (str(seed),))]
        random.Random(seed).shuffle(openings)
        for batch in batched(openings, index_dedup.DEDUP_BATCH):
            found = index_openings.dedup_pairs(conn, batch, timedelta(days=index_dedup.DEDUP_CLOSED_DAYS))
            ids = sorted({opening_id for pair in found for opening_id in pair})
            boards = {row["opening_id"]: set(row["boards"]) for row in conn.execute(
                """SELECT opening_id,array_agg(DISTINCT source_id) AS boards FROM rolewatch_index.posting_presence
                   WHERE opening_id=ANY(%s) GROUP BY opening_id""", (ids,))}
            postings = {row["id"]: {**index_dedup.comparable(row["posting"], index_dedup.board_facts(row)),
                                    "opening_id": row["id"], "boards": boards.get(row["id"], set()),
                                    "board_facts": index_dedup.board_facts(row)}
                        for row in index_openings.dedup_postings(conn, ids)} if ids else {}
            olders = {}
            for new, old in found:
                olders.setdefault(new, []).append(postings[old])
            for new, older in olders.items():
                first = postings[new]
                for scores, second in index_dedup.ranked_candidates(first, older)[:1]:
                    band = BANDS[index_dedup.similarity_verdict(scores)]
                    group = (first["company"], first["role"])
                    if len(pairs[band]) >= per_band or group in groups:
                        continue
                    groups.add(group)
                    pairs[band].append({
                        "id": f"{first['opening_id']}:{second['opening_id']}", "group": first["company"],
                        "split": "private", "band": band, "expected": None, "scores": scores,
                        "kind": "same_board" if first["boards"] & second["boards"] else "cross_board",
                        "input": {side: {**{field: posting.get(field) or "" for field in POSTING_FIELDS},
                                         "board_facts": posting["board_facts"]}
                                  for side, posting in (("first", first), ("second", second))}})
            if all(len(rows) >= per_band for rows in pairs.values()):
                break
    return {"version": "index-dedup-private-v2", "cases": [case for band in BANDS.values() for case in pairs[band]]}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Sample unlabeled index_dedup pairs from the index under data/evals/.")
    parser.add_argument("--out", type=Path, default=PRIVATE_EVALS / "index-dedup" / "pairs.json")
    parser.add_argument("--per-band", type=int, default=20)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    sample = build(args.per_band, args.seed)
    write_json(private_path(args.out), sample, rows=True)
    print(json.dumps(Counter(case["kind"] for case in sample["cases"])))


if __name__ == "__main__":
    main()
