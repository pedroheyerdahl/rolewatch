"""Evaluate whether the site publisher read tells job boards from employers and staffing agencies."""
from collections import Counter

from ... import site_publisher
from ..scorecard import completed
from ._panel import case_input, read_panel

STEP = "site_publisher"
DEFAULT_DATASET = "tests/fixtures/site_publisher_eval.json"


def cases(args):
    data, panel = read_panel(args.dataset)
    for row in data["cases"]:
        yield case_input(row, panel, STEP, row["input"], row["expected"])


def run(case):
    return site_publisher.read_publisher(case["input"]["host"], case["input"]["jobs"]).model_dump()


def score(case, output):
    flagged, board = output["publisher"] == "job_board", case["expected"] == "job_board"
    failed = ["publisher_hidden"] if flagged and not board else ["job_board_missed"] if board and not flagged else []
    return {**output, "failed_checks": failed}


def summary(rows):
    rows = [row for row in rows if completed(row)]
    failed = Counter(check for row in rows for check in row["failed_checks"])
    boards = sum(row["expected"] == "job_board" for row in rows)
    return {"by_verdict": dict(Counter(row["publisher"] for row in rows)),
            "primary_errors": failed["publisher_hidden"], "primary_denominator": len(rows) - boards,
            "secondary_errors": failed["job_board_missed"], "secondary_denominator": boards}
