"""Freeze and replay a private sample of first screening assessments."""
import json
import random
from collections import Counter
from datetime import timedelta, timezone

from ..store import identity_keys
from .recordings import Recorder

SAMPLE_VERSION = "screening-sample-v1"

# Rank before applying the window so a later assessment of an older opening
# cannot enter as a first assessment. Run creation is the archived event clock.
HISTORY = r"""
WITH history AS (
    SELECT a.version AS id, a.job_id, COALESCE(j.duplicate_of,j.id) AS family, r.created_at, r.kind,
           CASE WHEN a.state='error' THEN 'failed' ELSE a.result->>'outcome' END AS outcome,
           CASE WHEN a.state<>'error' THEN COALESCE((a.result->>'model_calls')::int,0)>0 END AS used_model,
           COALESCE(a.review IS NOT NULL OR a.result->>'reviewed_by_user'='true',false) AS reviewed,
           (jsonb_typeof(a.input->'posting')='object' AND jsonb_typeof(a.input->'profile')='object'
            AND NULLIF(btrim(a.input#>>'{posting,description}'),'') IS NOT NULL) IS TRUE AS replayable,
           COALESCE(NULLIF(a.input#>>'{posting,company}',''),j.company) AS employer,
           md5(btrim(regexp_replace(lower(a.input#>>'{posting,description}'),'\s+',' ','g'))) AS description_digest,
           j.identity_keys, j.url, j.title, j.company, j.posting->>'key' AS posting_key,
           j.posting->>'application_url' AS application_url,
           j.review_fingerprint, a.input->>'review_fingerprint' AS saved_fingerprint
    FROM assessments a JOIN runs r ON r.id=a.run_id JOIN jobs j ON j.id=a.job_id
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

SAVED_CASES = """
SELECT a.version AS id, a.input, a.result,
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
    end = end.astimezone(timezone.utc)
    start = end - timedelta(days=30)
    rows = list(conn.execute(HISTORY, {"end": end}))
    reviewed = reviewed_families(rows, prior_cases)
    groups = {key: [] for key in ("before_exclusions", "rechecks", "reviewed_families", "eligible")}
    for row in rows:
        if row["created_at"] <= start:
            continue
        row["employer"] = " ".join(row["employer"].casefold().split())
        groups["before_exclusions"].append(row)
        group = "rechecks" if row["recheck"] else "reviewed_families" if row["family"] in reviewed else "eligible"
        groups[group].append(row)

    eligible = groups["eligible"]
    traffic = random.Random(seed).sample(eligible, min(size, len(eligible)))
    saved = {case["id"]: case for case in conn.execute(SAVED_CASES, {"ids": [row["id"] for row in traffic], "end": end})}
    employers = Counter()
    descriptions, quality, cases = set(), [], []
    quality_exclusions = Counter()
    for row in traffic:
        employer, description = row["employer"], row["description_digest"]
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
        case = saved[row["id"]]
        cases.append({**case, "family": row["family"], "employer": employer,
                      "event_time": row["created_at"].isoformat(), "description_digest": description,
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
    reviewed_path = args.reviewed or path.parent / "screening-reviewed-24" / "locked_cases.json"
    prior_cases = json.loads(reviewed_path.read_text(encoding="utf-8"))
    if not isinstance(prior_cases, list) or any(
        not isinstance(case, dict) or not isinstance(case.get("version"), str) or not case["version"]
        for case in prior_cases
    ):
        raise ValueError("The reviewed screening archive must contain cases with version IDs.")
    sample = freeze(conn, workspace, end=args.window_end, size=args.size, seed=args.seed, prior_cases=prior_cases)
    Recorder.save(path / "sample.json", sample)
    print(json.dumps({**{key: {k: v for k, v in stats.items() if k != "by_employer"}
                         for key, stats in sample["counts"].items()},
                      "quality_exclusions": sample["quality_exclusions"],
                      "prior_review_cases": sample["prior_review_cases"]}, indent=2))


def sample_rows(path):
    data = json.loads((path / "sample.json").read_text(encoding="utf-8"))
    if data.get("version") != SAMPLE_VERSION:
        raise ValueError("Unsupported screening sample version.")
    return data["workspace"], [{**case, "version": case["id"], "group": case["employer"], "split": "traffic",
                                "stratum": None, "original_result": case["result"]}
                               for case in data["cases"]]
