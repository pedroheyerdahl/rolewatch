"""Freeze a private set of one workspace's real decisions as a screening gate.

Applied and restored openings must stay visible. Openings the user declined must be screened out.
The build reads production through ops/prod-sql.sh. Running it again adds new decisions and
updates labels, so a decision is never dropped once frozen. A decision with no posting text, in the job or the job index, is counted but not frozen.
"""
import argparse
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from ..store import APPLIED_STATUSES, POLICY, screening_profile
from .recordings import Recorder, private_path

DECISIONS_VERSION = "screening-decisions-v1"
PROD_SQL = Path(__file__).resolve().parents[3] / "ops" / "prod-sql.sh"
GOOD, BAD = "consider", "skip"

STATUSES = ", ".join(f"'{status}'" for status in (*APPLIED_STATUSES, "Decided not to apply"))
# Small queries joined here: one query with correlated lookups resets the gateway connection.
JOBS = f"""
SELECT j.id, j.status, j.restore_override IS NOT NULL AS restored,
       j.posting - 'raw' AS posting
FROM jobs j
WHERE j.workspace_id=%(workspace)s AND j.duplicate_of IS NULL
  AND (j.status IN ({STATUSES}) OR j.restore_override IS NOT NULL)
ORDER BY j.id
"""
REASONS = """
SELECT DISTINCT ON (job_id) job_id AS id, reason FROM decision_feedback
WHERE workspace_id=%(workspace)s AND action='skip' ORDER BY job_id, id DESC
"""
EMPLOYMENT = """
SELECT j.id, a.input#>'{posting,board_employment}' AS board_employment
FROM jobs j JOIN assessments a ON a.workspace_id=j.workspace_id AND a.version=j.current_version
WHERE j.workspace_id=%(workspace)s AND a.input#>'{posting,board_employment}' IS NOT NULL
"""
# Tracker imports and old tracked jobs keep no text. The job index may still hold the opening.
INDEXED = f"""
SELECT DISTINCT ON (j.id) j.id, pv.posting - 'raw' AS posting
FROM jobs j JOIN rolewatch_index.openings o ON o.identity_keys && j.identity_keys
JOIN rolewatch_index.posting_versions pv ON pv.opening_id=o.id AND pv.version=o.current_version
WHERE j.workspace_id=%(workspace)s AND j.duplicate_of IS NULL
  AND (j.status IN ({STATUSES}) OR j.restore_override IS NOT NULL)
  AND NULLIF(btrim(j.posting->>'description'), '') IS NULL
  AND NULLIF(btrim(pv.posting->>'description'), '') IS NOT NULL
ORDER BY j.id, o.last_seen DESC
"""
PROFILE = "SELECT data - 'onboarding_hidden' - 'search_schedule' AS data FROM profile WHERE workspace_id=%(workspace)s"


def prod_rows(query, workspace):
    result = subprocess.run([str(PROD_SQL)], input=query.replace("%(workspace)s", f"'{workspace}'"),
                            capture_output=True, text=True, check=False)
    if result.returncode:
        raise ValueError(f"Production read failed: {(result.stderr or result.stdout).strip()}")
    rows = json.loads(result.stdout)
    for row in rows:
        for key, value in row.items():
            if isinstance(value, str) and value[:1] in "{[" and key in ("posting", "data", "board_employment"):
                row[key] = json.loads(value)
    return rows


def labeled(row, reason):
    if row["status"] in APPLIED_STATUSES or row["restored"]:
        return GOOD, None
    # Saved reasons are codes such as country-restriction. Free text from older screening is one group.
    return BAD, "none" if not reason else "other" if " " in reason else reason


def refresh(path, workspace):
    """Return the set at `path` updated from production: new decisions added, labels refreshed."""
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
    reasons = {row["id"]: row["reason"] for row in prod_rows(REASONS, workspace)}
    indexed = {row["id"]: row["posting"] for row in prod_rows(INDEXED, workspace)}
    employment = {row["id"]: row["board_employment"] for row in prod_rows(EMPLOYMENT, workspace)}
    missing_text = 0
    for job in jobs:
        label, reason = labeled(job, reasons.get(job["id"]))
        case = frozen.get(job["id"])
        if case is None:
            posting = job["posting"] if (job["posting"].get("description") or "").strip() else indexed.get(job["id"])
            if posting is None:
                missing_text += 1
                continue
            posting = {**posting, **({"board_employment": employment[job["id"]]} if job["id"] in employment else {})}
            case = frozen[job["id"]] = {"id": job["id"], "posting": posting}
        case.update(label=label, reason=reason, status=job["status"])
    cases = sorted(frozen.values(), key=lambda case: case["id"])
    data = {"version": DECISIONS_VERSION, "workspace": str(workspace), "policy": POLICY,
            "built_at": datetime.now(timezone.utc).isoformat(), "missing_text": missing_text,
            "profile": screening_profile(profile), "cases": cases}
    Recorder.save(saved, data, replace=True)
    return data


def decision_rows(path):
    data = json.loads((path / "decisions.json").read_text(encoding="utf-8"))
    if data.get("version") != DECISIONS_VERSION:
        raise ValueError("Unsupported decision set version.")
    return [{"version": case["id"], "label": case["label"], "reason": case["reason"], "stratum": "inbox",
             "group": case["posting"].get("company") or case["id"],
             "input": {"posting": case["posting"], "profile": data["profile"]}}
            for case in data["cases"]]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, metavar="DIR", help="Under data/evals/.")
    parser.add_argument("--workspace", type=UUID, required=True)
    args = parser.parse_args(argv)
    try:
        data = refresh(args.out, args.workspace)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    counts = {label: sum(case["label"] == label for case in data["cases"]) for label in (GOOD, BAD)}
    print(json.dumps({"cases": len(data["cases"]), **counts, "without_text": data["missing_text"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
