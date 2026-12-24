"""Freeze a private set of one workspace's real decisions as a screening gate.

Applied and restored openings must stay visible. Openings the user declined must be screened out, except the ones
the screening rules keep visible with a flag: a missing skill, and a location or eligibility the posting left unclear.
The build reads production through ops/prod-sql.sh. Running it again follows the decisions as they stand: it adds new
ones, updates labels, and drops withdrawn ones, while a frozen case keeps its posting, its application form and,
while its decision stands, its label. A decision with no posting text, in the job or the job index, is counted but
not frozen. An applied job the owner rules out of the set with --drop, because it breaks their own settings, stays out
of every later refresh.
"""
import argparse
import base64
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, UTC
from pathlib import Path
from uuid import UUID

from .. import index_text, index_version, queues
from ..boards.application import application_page
from ..job_store import APPLIED_STATUSES, ASSESSMENT_POSTING_METADATA, JOB_TEXT, screening_profile
from ..workspace_store import PROFILE_DATA
from .posting_facts_sample import read_form, with_payload_facts
from .recordings import private_path, write_json

DECISIONS_VERSION = "screening-decisions-v1"
PROD_SQL = Path(__file__).resolve().parents[3] / "ops" / "prod-sql.sh"
GOOD, BAD, FLAG = "consider", "skip", "flag"
# A job skipped because it closed says nothing about fit, so it is left out of the set.
CLOSED_REASON = "job-closed"
# A declined job is flagged instead of hidden when the rules only flag its reason, or when the screening saved at the
# time could not place the location behind a location reason. Only a clear conflict is a reason to hide.
FLAG_REASONS = {"missing-skills"}
LOCATION_REASONS = {"country-restriction", "not-remote"}
JSON_COLUMNS = {"posting", "data"}
FORM_READERS = 8

DECIDED_JOBS = f"""j.workspace_id=%(workspace)s
  AND ({queues.DECIDED} OR j.restore_override IS NOT NULL)"""
# Small queries joined here: one query with correlated lookups resets the gateway connection.
# Each job's posting with the index version it was read from, which has what the job row leaves out. The gateway passes
# bytes as base64.
JOBS = f"""SELECT j.id, j.status, j.posting || jsonb_build_object('title',j.title,'company',j.company,'url',j.url) AS posting,
 encode(v.posting, 'base64') AS indexed, encode({JOB_TEXT}, 'base64') AS description_body
FROM jobs j LEFT JOIN rolewatch_index.posting_versions v
 ON (v.version,v.opening_id)=(decode(j.posting->>'{index_version.INDEX_BOARD_VERSION}','hex'),j.opening_id) WHERE {DECIDED_JOBS} ORDER BY j.id"""
REASONS = """
SELECT DISTINCT ON (job_id) job_id AS id, id AS decision, reason FROM decision_feedback
WHERE workspace_id=%(workspace)s AND action='skip' ORDER BY job_id, decision_feedback.id DESC
"""
# Older assessments saved the scope on the posting in their input, and an unplaced scope is unclear.
SCOPES = f"""SELECT j.id, COALESCE({queues.LOCATION_SCOPE}, a.input->'posting'->>'location_scope', 'unknown') AS scope
{queues.JOBS} WHERE {DECIDED_JOBS}"""
# Tracker imports and old tracked jobs keep no text. The job index may still hold the opening the job is.
INDEXED = f"""
SELECT j.id, encode(pv.posting, 'base64') AS indexed, encode(t.body, 'base64') AS description FROM jobs j
JOIN rolewatch_index.openings o ON o.id=j.opening_id
JOIN rolewatch_index.posting_versions pv ON pv.id=o.current_version_id
JOIN rolewatch_index.texts t ON t.digest=pv.description_digest
WHERE {DECIDED_JOBS} AND (j.description_digest IS NULL OR j.description_digest=sha256(''))
"""
# Texts and index postings are compressed with these (index_text).
DICTIONARIES = "SELECT id, encode(body, 'base64') AS body FROM rolewatch_index.text_dictionaries"
PROFILE = f"{PROFILE_DATA} WHERE workspace_id=%(workspace)s"


def decided_jobs(workspace):
    """Each decided job with its whole posting."""
    jobs = prod_rows(JOBS, workspace)
    for job in jobs:
        indexed = job.pop("indexed")
        job["posting"] = (index_text.unpack(None, base64.b64decode(indexed)) if indexed else {}) | job["posting"]
        job["description_body"] = job["description_body"] and base64.b64decode(job["description_body"])
    return index_text.describe(None, jobs)


def indexed_postings(workspace):
    """The index's current posting of each decided job that keeps no text of its own, where it has a description."""
    postings = {}
    for row in prod_rows(INDEXED, workspace):
        description = index_text.decode(None, base64.b64decode(row["description"]))
        if description.strip():
            postings[row["id"]] = {**index_text.unpack(None, base64.b64decode(row["indexed"])), "description": description}
    return postings


def prod_rows(query, workspace):
    result = subprocess.run([str(PROD_SQL)], input=query.replace("%(workspace)s", f"'{workspace}'"),
                            capture_output=True, text=True, check=False)
    if result.returncode:
        raise ValueError(f"Production read failed: {(result.stderr or result.stdout).strip()}")
    rows = json.loads(result.stdout)
    for row in rows:
        # The gateway returns jsonb columns as text.
        for key in JSON_COLUMNS.intersection(row):
            row[key] = row[key] and json.loads(row[key])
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
    return read_form(application_page(posting))


def refresh(path, workspace, drop=()):
    """Return the set at `path` rebuilt from production, keeping the postings already frozen. Jobs in `drop`, and
    those dropped before, are left out."""
    path = private_path(path)
    saved = path / "decisions.json"
    frozen, dropped = {}, set(drop)
    if saved.exists():
        data = json.loads(saved.read_text(encoding="utf-8"))
        if data.get("version") != DECISIONS_VERSION or data["workspace"] != str(workspace):
            raise ValueError("The saved decision set is for another workspace or version.")
        frozen = {case["id"]: case for case in data["cases"]}
        dropped.update(data.get("dropped", []))
    profile = prod_rows(PROFILE, workspace)[0]["data"]
    for row in prod_rows(DICTIONARIES, workspace):
        index_text.add_dictionary(int(row["id"]), base64.b64decode(row["body"]))
    jobs = decided_jobs(workspace)
    skips = {row["id"]: row for row in prod_rows(REASONS, workspace)}
    scopes = {row["id"]: row["scope"] for row in prod_rows(SCOPES, workspace)}
    indexed = indexed_postings(workspace)
    cases, missing_text, missing_applied = [], 0, 0
    for job in jobs:
        skip = skips.get(job["id"], {})
        if job["status"] == "Decided not to apply" and skip.get("reason") == CLOSED_REASON or job["id"] in dropped:
            continue
        kept = frozen.get(job["id"], {})
        posting = kept.get("posting") or (
            job["posting"] if (job["posting"].get("description") or "").strip() else indexed.get(job["id"]))
        if posting is None:
            missing_text += 1
            missing_applied += job["status"] in APPLIED_STATUSES
            continue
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
            "built_at": datetime.now(UTC).isoformat(), "missing_text": missing_text,
            "missing_applied": missing_applied, "dropped": sorted(dropped), "profile": screening_profile(profile), "cases": cases}
    write_json(saved, data, rows=True)
    return data


def decision_rows(path):
    data = json.loads((path / "decisions.json").read_text(encoding="utf-8"))
    if data.get("version") != DECISIONS_VERSION:
        raise ValueError("Unsupported decision set version.")
    rows = []
    for case in data["cases"]:
        # Read the frozen payload on both arms. A live index pointer would fetch today's facts
        # and make a comparison depend on the production database.
        material = {key: value for key, value in case["posting"].items()
                    if key not in ASSESSMENT_POSTING_METADATA and key not in ("raw", "board_facts")}
        posting = with_payload_facts(material, case["posting"])
        if case.get("application") is not None:
            # Screening reads this saved form instead of the live one.
            posting["application"] = case["application"]
        rows.append({"version": case["id"], "label": case["label"], "reason": case["reason"], "stratum": None,
                     "application_stage": case.get("status"),
                     "private": True, "group": posting.get("company") or case["id"],
                     "input": {"posting": posting, "profile": data["profile"]}})
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, metavar="DIR", help="Under data/evals/.")
    parser.add_argument("--workspace", type=UUID, required=True)
    parser.add_argument("--drop", action="append", default=[], metavar="JOB_ID",
                        help="Leave out an applied job that breaks your own settings, now and in later refreshes.")
    args = parser.parse_args(argv)
    try:
        data = refresh(args.out, args.workspace, args.drop)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    counts = {label: sum(case["label"] == label for case in data["cases"]) for label in (GOOD, BAD, FLAG)}
    applied = sum(case["status"] in APPLIED_STATUSES for case in data["cases"])
    print(json.dumps({"cases": len(data["cases"]), **counts, "without_text": data["missing_text"],
                      "applied": applied, "applied_without_text": data["missing_applied"], "dropped": len(data["dropped"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
