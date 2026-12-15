"""Freeze a private sample of first screening assessments, which the screening target replays."""
import json
import random
from collections import Counter
from datetime import timedelta, UTC

from ..queues import SCREENING_INPUT, SCREENING_TEXT
from ..store import identity_keys, screening_inputs
from ..text import text_key
from .recordings import private_path, write_json

SAMPLE_VERSION = "screening-sample-v1"

# A same-version requeue can replace assessments.run_id. Keep earlier queue
# receipts from runs that could have screened, and rank history before the window.
HISTORY = f"""
WITH first_queued AS (
    SELECT rp.job_id, min(r.created_at) AS created_at
    FROM run_postings rp JOIN runs r ON r.id=rp.run_id
    WHERE rp.disposition IN ('new','updated')
      AND r.state NOT IN ('queued','running')
      AND (r.state<>'cancelled' OR r.cancelled_after_collection)
    GROUP BY rp.job_id
), history AS (
    SELECT a.version AS id, a.job_id, COALESCE(j.duplicate_of,j.id) AS family, r.created_at, r.kind,
           COALESCE(q.created_at < r.created_at,false) AS seen_in_earlier_run,
           CASE WHEN a.state='error' THEN 'failed' ELSE a.result->>'outcome' END AS outcome,
           CASE WHEN a.state<>'error' THEN (a.result->>'model_calls')::int>0 END AS used_model,
           COALESCE(a.review IS NOT NULL OR a.result->>'reviewed_by_user'='true',false) AS reviewed,
           (jsonb_typeof(a.input->'posting')='object' AND jsonb_typeof({SCREENING_INPUT}->'profile')='object'
            AND a.description_digest<>sha256('')) IS TRUE AS replayable,
           COALESCE(NULLIF(a.input#>>'{{posting,company}}',''),j.company) AS employer,
           j.identity_keys, j.url, j.title, j.company, j.posting->>'key' AS posting_key,
           j.posting->>'application_url' AS application_url,
           j.review_fingerprint, a.input->>'review_fingerprint' AS saved_fingerprint
    FROM assessments a JOIN runs r ON r.id=a.run_id JOIN jobs j ON j.id=a.job_id
    LEFT JOIN first_queued q ON q.job_id=a.job_id
    WHERE r.created_at <= %(end)s
      AND ((a.state='error' AND a.attempts>0) OR
           (a.state IN ('complete','review','superseded')
            AND a.result->>'outcome' IN ('strong','plausible','needs_review','excluded','tracked')))
)
SELECT *, (kind='rescreen' OR count(*) FILTER (WHERE kind<>'rescreen') OVER (
    PARTITION BY job_id ORDER BY created_at,id ROWS UNBOUNDED PRECEDING)>1) AS recheck
FROM history
ORDER BY id
"""

SAVED_CASES = f"""
SELECT a.version AS id, {SCREENING_INPUT} AS input, {SCREENING_TEXT} AS description_body, a.result,
       (SELECT to_jsonb(d) - 'workspace_id' - 'job_id' FROM decision_feedback d
        WHERE d.job_id=a.job_id AND d.created_at <= %(end)s ORDER BY d.created_at DESC,d.id DESC LIMIT 1
       ) AS user_decision,
       (SELECT to_jsonb(e) - 'workspace_id' - 'job_id' FROM application_events e
        WHERE e.job_id=a.job_id AND e.recorded_at <= %(end)s ORDER BY e.recorded_at DESC,e.id DESC LIMIT 1
       ) AS application_event
FROM assessments a
WHERE a.version=ANY(%(ids)s)
"""


def reviewed_families(rows, prior_cases):
    ids = {case["version"] for case in prior_cases}
    aliases, fingerprints = set(), set()
    for case in prior_cases:
        envelope = case.get("input") or {}
        aliases.update(identity_keys(envelope.get("posting") or {}))
        if fingerprint := envelope.get("review_fingerprint"):
            fingerprints.add(fingerprint)
    families = set()
    for row in rows:
        if (row["reviewed"] or row["id"] in ids or row["review_fingerprint"] in fingerprints
                or row["saved_fingerprint"] in fingerprints):
            families.add(row["family"])
        elif aliases:
            keys = row["identity_keys"] or identity_keys({
                "key": row["posting_key"] or "", "url": row["url"], "application_url": row["application_url"],
                "company": row["company"], "title": row["title"],
            })
            if aliases.intersection(keys):
                families.add(row["family"])
    return families


def counts(rows):
    return {
        "cases": len(rows),
        "employers": len({row["employer"] for row in rows}),
        "missing_inputs": sum(not row["replayable"] for row in rows),
        "by_employer": dict(Counter(row["employer"] for row in rows)),
        "by_outcome": dict(Counter(row["outcome"] for row in rows)),
        "by_route": dict(Counter(
            "unknown" if row["used_model"] is None else "model" if row["used_model"] else "no_model_call"
            for row in rows
        )),
    }


def freeze(conn, workspace, *, end, size, seed, prior_cases):
    end = end or conn.execute("SELECT max(created_at) AS latest FROM runs").fetchone()["latest"]
    if end is None:
        raise ValueError("The workspace has no runs to sample.")
    if end.utcoffset() is None:
        raise ValueError("--window-end needs a time zone.")
    end = end.astimezone(UTC)
    start = end - timedelta(days=30)
    rows = list(conn.execute(HISTORY, {"end": end}))
    reviewed = reviewed_families(rows, prior_cases)
    groups = {key: [] for key in ("before_exclusions", "rechecks", "earlier_queue", "reviewed_families", "eligible")}
    for row in rows:
        if row["created_at"] <= start:
            continue
        row["employer"] = text_key(row["employer"])
        groups["before_exclusions"].append(row)
        if row["recheck"]:
            groups["rechecks"].append(row)
        elif row["seen_in_earlier_run"]:
            groups["earlier_queue"].append(row)
        elif row["family"] in reviewed:
            groups["reviewed_families"].append(row)
        else:
            groups["eligible"].append(row)

    eligible = groups["eligible"]
    traffic = random.Random(seed).sample(eligible, min(size, len(eligible)))
    saved = {case["id"]: case for case in screening_inputs(
        conn, conn.execute(SAVED_CASES, {"ids": [row["id"] for row in traffic], "end": end}).fetchall())}
    employers = Counter()
    descriptions, quality, cases = set(), [], []
    quality_exclusions = Counter()
    for row in traffic:
        case = saved[row["id"]]
        # The same text, whatever its case and spacing.
        description = " ".join(((case["input"] or {}).get("posting", {}).get("description") or "").lower().split())
        employer = row["employer"]
        exclusion = (
            "missing_input" if not row["replayable"] else "repeated_description" if description in descriptions
            else "employer_cap" if employers[employer] >= 3 else None
        )
        if exclusion:
            quality_exclusions[exclusion] += 1
        else:
            employers[employer] += 1
            descriptions.add(description)
            quality.append(row)
        cases.append({**case, "family": row["family"], "employer": employer,
                      "event_time": row["created_at"].isoformat(),
                      "production_outcome": row["outcome"], "replayable": row["replayable"],
                      "traffic": True, "quality": exclusion is None})
    return {
        "version": SAMPLE_VERSION, "workspace": str(workspace), "window_start": start.isoformat(),
        "window_end": end.isoformat(), "seed": seed, "requested_size": size,
        "prior_review_cases": len(prior_cases), "quality_exclusions": dict(quality_exclusions),
        "counts": {key: counts(value) for key, value in {**groups, "traffic": traffic, "quality": quality}.items()},
        "cases": cases,
    }


def write_sample(path, conn, workspace, args):
    path = private_path(path)
    sample_path = path / "sample.json"
    if sample_path.exists():
        raise ValueError("A frozen sample already exists at this destination. Choose a new --build directory.")
    reviewed_path = args.reviewed or path.parent / "screening-reviewed-24" / "locked_cases.json"
    try:
        prior_cases = json.loads(reviewed_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if args.reviewed:
            raise
        prior_cases = []
    if not isinstance(prior_cases, list) or any(
        not isinstance(case, dict) or not isinstance(case.get("version"), str) or not case["version"]
        for case in prior_cases
    ):
        raise ValueError("The reviewed screening archive must contain cases with version IDs.")
    sample = freeze(conn, workspace, end=args.window_end, size=args.size, seed=args.seed, prior_cases=prior_cases)
    write_json(sample_path, sample, replace=False, rows=True)
    print(json.dumps({**{key: {k: v for k, v in stats.items() if k != "by_employer"}
                         for key, stats in sample["counts"].items()},
                      "quality_exclusions": sample["quality_exclusions"],
                      "prior_review_cases": sample["prior_review_cases"]}, indent=2))


def sample_rows(path):
    data = json.loads((path / "sample.json").read_text(encoding="utf-8"))
    if data.get("version") != SAMPLE_VERSION:
        raise ValueError("Unsupported screening sample version.")
    return data["workspace"], [
        {"version": case["id"], "group": case["employer"], "split": "traffic", "traffic": True,
         "quality": case["quality"], "replayable": case["replayable"], "input": case["input"],
         "original_result": case["result"]}
        for case in data["cases"]
    ]
