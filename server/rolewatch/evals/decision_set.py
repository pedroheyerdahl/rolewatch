"""Freeze a private set of one workspace's real decisions as a screening gate.

Applied and restored openings must stay visible. Openings the user declined must be screened out, except the ones
the screening rules keep visible with a flag: a missing skill, and a location or eligibility the posting left unclear.
The build reads production through ops/prod-sql.sh. Running it again follows the decisions as they stand: it adds new
ones, updates labels, and drops withdrawn ones, while a frozen case keeps its posting, its application form and,
while its decision stands, its label. A decision with no posting text, in the job or the job index, is counted but
not frozen.
"""
import argparse
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from .. import queues
from ..store import APPLIED_STATUSES, PROFILE_DATA, screening_profile, with_board_facts
from .posting_facts_sample import read_form
from .recordings import Recorder, private_path

DECISIONS_VERSION = "screening-decisions-v1"
PROD_SQL = Path(__file__).resolve().parents[3] / "ops" / "prod-sql.sh"
GOOD, BAD, FLAG = "consider", "skip", "flag"
# A declined job is flagged instead of hidden when the rules only flag its reason, or when the screening saved at the
# time could not place the location behind a location reason. Only a clear conflict is a reason to hide.
FLAG_REASONS = {"missing-skills"}
LOCATION_REASONS = {"country-restriction", "not-remote"}
JSON_COLUMNS = {"posting", "data"}
FORM_READERS = 8

STATUSES = ", ".join(f"'{status}'" for status in (*APPLIED_STATUSES, "Decided not to apply"))
DECIDED_JOBS = f"""j.workspace_id=%(workspace)s AND {queues.CANONICAL_JOB}
  AND (j.status IN ({STATUSES}) OR j.restore_override IS NOT NULL)"""
# Small queries joined here: one query with correlated lookups resets the gateway connection.
JOBS = f"SELECT j.id, j.status, j.posting FROM jobs j WHERE {DECIDED_JOBS} ORDER BY j.id"
REASONS = """
SELECT DISTINCT ON (job_id) job_id AS id, id AS decision, reason FROM decision_feedback
WHERE workspace_id=%(workspace)s AND action='skip' ORDER BY job_id, decision_feedback.id DESC
"""
# Older assessments saved the scope on the posting in their input, and an unplaced scope is unclear.
SCOPES = f"""SELECT j.id, COALESCE({queues.LOCATION_SCOPE}, a.input->'posting'->>'location_scope', 'unknown') AS scope
{queues.JOBS} WHERE {DECIDED_JOBS}"""
# Tracker imports and old tracked jobs keep no text. The job index may still hold the opening.
INDEXED = f"""
SELECT DISTINCT ON (j.id) j.id, pv.posting
FROM jobs j JOIN rolewatch_index.openings o ON o.identity_keys && j.identity_keys
JOIN rolewatch_index.posting_versions pv ON pv.opening_id=o.id AND pv.version=o.current_version
WHERE {DECIDED_JOBS}
  AND NULLIF(btrim(j.posting->>'description'), '') IS NULL
  AND NULLIF(btrim(pv.posting->>'description'), '') IS NOT NULL
ORDER BY j.id, (SELECT max(p.last_seen) FROM rolewatch_index.posting_presence p WHERE p.opening_id=o.id) DESC NULLS LAST
"""
PROFILE = f"{PROFILE_DATA} WHERE workspace_id=%(workspace)s"


def prod_rows(query, workspace):
    result = subprocess.run([str(PROD_SQL)], input=query.replace("%(workspace)s", f"'{workspace}'"),
                            capture_output=True, text=True, check=False)
    if result.returncode:
        raise ValueError(f"Production read failed: {(result.stderr or result.stdout).strip()}")
    rows = json.loads(result.stdout)
    for row in rows:
        # The gateway returns jsonb columns as text.
        for key in JSON_COLUMNS.intersection(row):
            row[key] = json.loads(row[key])
    return rows


def labeled(status, reason, scope):
    # The query selects applied, declined and restored jobs. A decline outlasts an earlier restore.
    if status != "Decided not to apply":
        return GOOD, None
    # Saved reasons are codes such as country-restriction. Free text from older screening is one group.
    reason = "none" if not reason else "other" if " " in reason else reason
    unclear = reason in FLAG_REASONS or (reason in LOCATION_REASONS and scope == "unknown")
    return (FLAG if unclear else BAD), reason


def frozen_form(posting, saved):
    """The application form, read once so every run sees the same one. A form that failed to load is read again."""
    if saved is not None and saved.get("cause") != "read_failed":
        return saved
    return read_form(posting.get("application_url") or posting["url"])


def refresh(path, workspace):
    """Return the set at `path` rebuilt from production, keeping the postings already frozen."""
    path = private_path(path)
    saved = path / "decisions.json"
    frozen = {}
    if saved.exists():
        data = json.loads(saved.read_text(encoding="utf-8"))
        if data.get("version") != DECISIONS_VERSION or data["workspace"] != str(workspace):
            raise ValueError("The saved decision set is for another workspace or version.")
        frozen = {case["id"]: case for case in data["cases"]}
    profile = prod_rows(PROFILE, workspace)[0]["data"]
    jobs = prod_rows(JOBS, workspace)
    skips = {row["id"]: row for row in prod_rows(REASONS, workspace)}
    scopes = {row["id"]: row["scope"] for row in prod_rows(SCOPES, workspace)}
    indexed = {row["id"]: row["posting"] for row in prod_rows(INDEXED, workspace)}
    cases, missing_text = [], 0
    for job in jobs:
        kept = frozen.get(job["id"], {})
        posting = kept.get("posting") or (
            job["posting"] if (job["posting"].get("description") or "").strip() else indexed.get(job["id"]))
        if posting is None:
            missing_text += 1
            continue
        skip = skips.get(job["id"], {})
        label, reason = labeled(job["status"], skip.get("reason"), scopes.get(job["id"]))
        decision = {"status": job["status"], "decision": skip.get("decision")}
        # The scope behind a location flag comes from the current screening, which later screening changes move.
        # The same decision keeps the label it was frozen with, so a rebuilt set still pairs with older reports. A new
        # skip, even with the same reason, is labeled afresh. Sets saved before decisions were kept compare the reason.
        if kept and kept["reason"] == reason and all(kept.get(key, value) == value for key, value in decision.items()):
            label = kept["label"]
        cases.append({"id": job["id"], **decision, "posting": posting, "label": label, "reason": reason,
                      "application": kept.get("application")})
    with ThreadPoolExecutor(max_workers=FORM_READERS) as pool:
        forms = pool.map(lambda case: frozen_form(case["posting"], case["application"]), cases)
        for case, form in zip(cases, forms):
            case["application"] = form
    data = {"version": DECISIONS_VERSION, "workspace": str(workspace),
            "built_at": datetime.now(timezone.utc).isoformat(), "missing_text": missing_text,
            "profile": screening_profile(profile), "cases": cases}
    Recorder.save(saved, data, replace=True)
    return data


def decision_rows(path):
    data = json.loads((path / "decisions.json").read_text(encoding="utf-8"))
    if data.get("version") != DECISIONS_VERSION:
        raise ValueError("Unsupported decision set version.")
    rows = []
    for case in data["cases"]:
        # As versioning saves a posting: current code reads the facts its board payload states.
        posting = with_board_facts({key: value for key, value in case["posting"].items() if key != "raw"}, case["posting"])
        if case.get("application") is not None:
            # Screening reads this saved form instead of the live one.
            posting["application"] = case["application"]
        rows.append({"version": case["id"], "label": case["label"], "reason": case["reason"], "stratum": None,
                     "private": True, "group": posting.get("company") or case["id"],
                     "input": {"posting": posting, "profile": data["profile"]}})
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, metavar="DIR", help="Under data/evals/.")
    parser.add_argument("--workspace", type=UUID, required=True)
    args = parser.parse_args(argv)
    try:
        data = refresh(args.out, args.workspace)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    counts = {label: sum(case["label"] == label for case in data["cases"]) for label in (GOOD, BAD, FLAG)}
    print(json.dumps({"cases": len(data["cases"]), **counts, "without_text": data["missing_text"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
