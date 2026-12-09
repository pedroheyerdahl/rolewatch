"""Build the private posting-facts sample on a restored database.

    python -m rolewatch.evals.posting_facts_sample --build ../data/evals/posting-facts-v2 --size 200 --seed 1
"""
import argparse
import csv
import io
import json
import random
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .. import store
from ..boards import ats_lead
from ..boards.application import read_form as read_application_form
from ..countries import COUNTRIES
from ..posting_facts import PostingFacts
from .recordings import Recorder, private_path, write_atomic

SAMPLE_VERSION = "posting-facts-sample-v2"
# The reader that saved each case's form. Block 6b scores only samples its own reader produced.
FORM_READER = "read_form"
EMPLOYER_CAP = 3
REVIEW_ROWS = 60

# Current postings: still on a watched board, with a board payload and a finished screening of the version the job
# holds now. A refresh that changed the posting moves current_version before its screening completes, so a job in
# that window is left out rather than paired with the verdict on its previous version.
CURRENT_POSTINGS = """
SELECT j.workspace_id::text AS workspace, j.id AS job_id, j.company, j.title, j.url, j.posting - 'raw' AS posting,
       j.posting->'raw' AS raw, split_part(j.posting->>'key', ':', 1) AS kind, a.version, a.result
FROM jobs j
JOIN assessments a ON a.workspace_id=j.workspace_id AND a.version=j.current_version AND a.state='complete'
WHERE j.duplicate_of IS NULL AND jsonb_typeof(j.posting->'raw')='object'
  AND a.result->>'outcome' IN ('strong','plausible','needs_review','excluded')
  AND EXISTS (SELECT 1 FROM job_sources s WHERE s.workspace_id=j.workspace_id AND s.job_id=j.id AND s.on_board)
  AND (%(workspaces)s::uuid[] IS NULL OR j.workspace_id=ANY(%(workspaces)s::uuid[]))
ORDER BY j.workspace_id, j.id
"""

# Sample


def normalized(text):
    return " ".join((text or "").casefold().split())


def draw(rows, *, size, seed):
    """Round-robin over (board kind, workspace) strata, at most EMPLOYER_CAP postings per employer."""
    rows = sorted(rows, key=lambda row: (row["workspace"], row["job_id"]))
    random.Random(seed).shuffle(rows)
    strata = defaultdict(list)
    for row in rows:
        strata[(row["kind"], row["workspace"])].append(row)
    queues = [strata[key] for key in sorted(strata)]
    employers, chosen = Counter(), []
    while len(chosen) < size and any(queues):
        for queue in queues:
            while queue:
                row = queue.pop(0)
                employer = normalized(row["company"])
                if employers[employer] < EMPLOYER_CAP:
                    employers[employer] += 1
                    chosen.append(row)
                    break
            if len(chosen) == size:
                break
    return chosen


def read_form(url):
    """The form in the incident set's shape, optional questions included, so application_facts scores it as it
    scores the incident set's forms."""
    form = read_application_form(url)
    if form.state != "read":
        return {"state": "unread", "cause": form.state, "url": form.url}
    return {"state": "read", "url": form.url, "questions": [
        {"text": question.label, "required": question.required, "options": question.options}
        for question in form.questions]}


def form_text(form):
    return "\n".join(f"{question['text']} ({'required' if question['required'] else 'optional'})"
                     + (f": {' | '.join(question['options'])}" if question["options"] else "")
                     for question in form.get("questions", ()))


def posting_facts(row):
    """The facts the board's fields state, read the way versioning reads them."""
    kind = store.board_kind(row["posting"], ats_lead(row["url"]))
    return PostingFacts.model_validate(store.posting_board_facts(kind, row["raw"] or {}, row["posting"]))


def offered_modes(row):
    modes = {claim.value.mode for claim in posting_facts(row).work_options.claims if claim.value.mode}
    location = row["result"].get("work_location") or {}
    return sorted(modes | ({location["arrangement"]} if location.get("arrangement") else set()))


def remote_hiring_area(row):
    """The countries the board says a remote option hires in."""
    areas = [claim.value.hiring_area for claim in posting_facts(row).work_options.claims
             if claim.value.mode == "remote" and claim.value.hiring_area]
    if "anywhere" in areas:
        return "Anywhere"
    return "; ".join(dict.fromkeys(COUNTRIES["names"][code] for area in areas for code in area))


def review_sheet(cases):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=(
        "case_id", "board_kind", "title", "url", "production_outcome", "production_location_evidence",
        "form_questions", "modes_offered", "remote_hiring_area", "authorization_country", "confirmed", "notes"))
    writer.writeheader()
    for case in cases[:REVIEW_ROWS]:
        result = case["production_result"]
        evidence = (result.get("work_location") or {}).get("evidence") or result.get("remote_evidence") or {}
        row = {
            "case_id": case["id"], "board_kind": case["board_kind"], "title": case["title"], "url": case["url"],
            "production_outcome": result["outcome"], "production_location_evidence": evidence.get("quote", ""),
            "form_questions": form_text(case["form"]) if case["form"]["state"] == "read" else case["form"]["cause"],
            "modes_offered": " | ".join(case["prefill"]["modes_offered"]),
            "remote_hiring_area": case["prefill"]["remote_hiring_area"],
            "authorization_country": case["prefill"]["authorization_country"], "confirmed": "", "notes": "",
        }
        # Posting and form text are untrusted. Keep formula-like cells as text in spreadsheet apps.
        writer.writerow({field: "'" + value if value and value.lstrip().startswith(("=", "+", "-", "@")) else value
                         for field, value in row.items()})
    return buffer.getvalue()


def build(conn, destination, *, workspaces, size, seed):
    destination = private_path(destination)
    sample_path, review_path = destination / "sample.json", destination / "review.csv"
    if sample_path.exists() or review_path.exists():
        raise ValueError("A sample already exists at this destination. Choose a new --build directory.")
    rows = list(conn.execute(CURRENT_POSTINGS, {"workspaces": workspaces or None}))
    if len(rows) < 150:
        raise ValueError(f"Only {len(rows)} current postings have a saved board payload. The block needs 150.")
    cases = []
    for row in draw(rows, size=size, seed=seed):
        result = row["result"]
        cases.append({
            "id": row["version"][:16], "workspace": row["workspace"], "job_id": row["job_id"],
            "board_kind": row["kind"], "title": row["title"], "employer": row["company"], "url": row["url"],
            "posting": row["posting"], "board_payload": row["raw"],
            "form": read_form(row["posting"].get("application_url") or row["url"]),
            "production_result": result,
            # Production saves no authorization country, so that column starts empty.
            "prefill": {"modes_offered": offered_modes(row), "remote_hiring_area": remote_hiring_area(row),
                        "authorization_country": ""},
        })
    summary = {"current_postings": len(rows), "drawn": len(cases),
               "by_board_kind": dict(Counter(case["board_kind"] for case in cases)),
               "workspaces": len({case["workspace"] for case in cases}),
               "forms": dict(Counter(case["form"].get("cause", "read") for case in cases))}
    Recorder.save(sample_path, {"version": SAMPLE_VERSION, "reader": FORM_READER, "seed": seed, "size": size,
                                "built_at": datetime.now(timezone.utc).isoformat(),
                                "summary": summary, "cases": cases}, replace=False)
    write_atomic(review_path, lambda file: file.write(review_sheet(cases)), replace=False)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the private posting-facts sample.")
    parser.add_argument("--build", type=Path, metavar="DIR", required=True, help="Sample directory under data/evals/.")
    parser.add_argument("--workspace", action="append", default=[], metavar="UUID",
                        help="Draw only from this workspace. Repeat for several. Default: every workspace.")
    parser.add_argument("--size", type=int, default=200)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        with store.db(control=True, read_snapshot=True) as conn:
            print(json.dumps(build(conn, args.build, workspaces=args.workspace, size=args.size, seed=args.seed),
                             indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
