"""Replay the matcher against saved assessments for openings the user acted on."""
import argparse
import json
import sys
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path
from time import perf_counter

from psycopg import sql

from .config import model_configured
from .queues import CANONICAL_JOB
from .store import APPLIED_STATUSES, db, digest, profile_data
from .telemetry import failure_reason

VISIBLE_OUTCOMES = ("strong", "plausible", "needs_review")
OUTCOMES = (*VISIBLE_OUTCOMES, "excluded")
DECISION_FIELDS = {"outcome", "reason", "evidence", "uncertainties", "central_duty", "location_scope", "work_location",
                   "remote_evidence", "employer_evidence", "role_level", "pay_fit", "requirements_fit", "review_question"}
APPLIED_STATUS_SQL = sql.SQL(", ").join(map(sql.Literal, APPLIED_STATUSES)).as_string()
# A rejection is an employer outcome. An explicit candidate skip is negative.
DECISION_CASE = f"""CASE WHEN j.status IN ({APPLIED_STATUS_SQL}) THEN 'consider'
                        WHEN j.status='Decided not to apply' THEN 'skip' END"""

# One comparison per opening, using the posting saved with the assessment.
# Use the last saved automatic screening from a run started by the first recorded decision,
# when a decision timestamp exists. Imports without timestamps keep unknown dates.
REPLAY_ROWS = f"""
WITH decisions AS (
 SELECT j.id, {DECISION_CASE} AS label,
        (SELECT min(e.recorded_at) FROM application_events e WHERE e.job_id=j.id
         AND e.status IN ({APPLIED_STATUS_SQL},'Decided not to apply')) AS decided_at
 FROM jobs j WHERE {CANONICAL_JOB} AND ({DECISION_CASE}) IS NOT NULL
)
SELECT d.label, screening.stratum, screening.version, screening.input, screening.result AS original_result
FROM decisions d
JOIN LATERAL (
   SELECT a.version, a.input, a.result,
          CASE WHEN COALESCE(a.result->>'location_scope', a.input->'posting'->>'location_scope')='excluded'
                 OR a.result->>'outcome'='excluded' THEN 'excluded' ELSE 'inbox' END AS stratum
   FROM assessments a JOIN runs r ON r.id=a.run_id
   WHERE a.job_id=d.id AND r.kind IN ('live','search','rescreen')
     AND a.result->>'outcome' IN ('strong','plausible','needs_review','excluded')
     AND a.state IN ('complete','review','superseded') AND a.review IS NULL
     AND a.input IS NOT NULL
     AND COALESCE(a.result->>'reviewed_by_user','false') <> 'true'
     AND (d.decided_at IS NULL OR r.created_at <= d.decided_at)
   ORDER BY r.created_at DESC, a.version LIMIT 1
) screening ON true
ORDER BY d.id
"""


def decision_evidence(decision):
    return None if decision is None else {key: value for key, value in decision.items() if key in DECISION_FIELDS}


def _restore_archived_pay(graph_input, *, saved_profile):
    posting, profile = graph_input["posting"], graph_input["profile"]
    if not posting.get("salary_cap") and (maximum := posting.get("salary_usd_max")) is not None:
        posting = {**posting, "salary_cap": {"currency": "USD", "annual_maximum": maximum}}
    criteria = profile.get("criteria", {})
    if saved_profile and "pay_currency" not in criteria and (
        criteria.get("salary_minimum") or criteria.get("salary_target")
    ):
        profile = {**profile, "criteria": {**criteria, "pay_currency": "USD"}}
    return {"posting": posting, "profile": profile}


def replay(rows, *, profile=None, baseline=None):
    """Full graph replay; model calls may incur charges."""
    from langchain_core.callbacks import UsageMetadataCallbackHandler

    from .graph import build_graph

    if not model_configured():
        raise ValueError("Set OPENAI_API_KEY for a full graph replay.")
    graph = build_graph(None)
    results = []
    for row in rows:
        version = row["version"]
        item = {"version": version, "label": row["label"], "original_queue": row["stratum"],
                "original_result": decision_evidence(row.get("original_result")), "input_digest": None}
        usage = UsageMetadataCallbackHandler()
        output, decision = {}, None
        status = "ok"
        start = perf_counter()
        try:
            envelope = row["input"]
            graph_input = {"posting": envelope["posting"],
                           "profile": profile if profile is not None else envelope["profile"]}
            item["input_digest"] = digest(graph_input)
            if baseline is not None and pairing_issue(baseline.get(version), item):
                status = "not_run"
            else:
                restored_input = _restore_archived_pay(graph_input, saved_profile=profile is None)
                output = graph.invoke({"input": restored_input}, {"callbacks": [usage]})
                decision = decision_evidence(output.get("result"))
                if issues := output.get("screening_issues"):
                    status = "incomplete"
                    item["screening_issues"] = issues
                elif not decision or decision.get("outcome") not in OUTCOMES:
                    status = "unavailable"
        except Exception as exc:
            status = "error"
            item["error"] = failure_reason(exc)
        elapsed_ms = None if status == "not_run" else round((perf_counter() - start) * 1000, 3)
        reported = usage.usage_metadata.values()
        model_calls = output.get("model_calls")
        # A completed decision without a model call ends before eligibility research.
        if status == "not_run" or (status == "ok" and model_calls is None and not reported):
            model_calls = 0
        # Both paths can observe the same response. The graph uses zero for unreported usage.
        tokens = {}
        for key in ("input_tokens", "output_tokens"):
            counted = max(sum(counts[key] for counts in reported), output.get(key, 0))
            tokens[key] = counted if counted or reported or model_calls == 0 else None
        results.append({**item, "current": decision["outcome"] if status == "ok" else "unavailable",
                        "result": decision, "status": status, "elapsed_ms": elapsed_ms,
                        "usage": {"model_calls": model_calls, **tokens}, "cost_usd": 0 if model_calls == 0 else None})
    return results


def replay_summary(rows):
    comparable = [row for row in rows if row["current"] in OUTCOMES]
    considered = [row for row in comparable if row["label"] == "consider"]
    skipped = [row for row in comparable if row["label"] == "skip"]
    total_consider = sum(row["label"] == "consider" for row in rows)
    total_skip = sum(row["label"] == "skip" for row in rows)
    return {"labeled_consider": total_consider, "comparable_consider": len(considered),
            "original_screened_out": sum(row["original_queue"] == "excluded" for row in considered),
            "current_screened_out": sum(row["current"] == "excluded" for row in considered),
            "good_roles_recovered": sum(row["original_queue"] == "excluded" and row["current"] in VISIBLE_OUTCOMES for row in considered),
            "good_roles_lost": sum(row["original_queue"] == "inbox" and row["current"] == "excluded" for row in considered),
            "unavailable_consider": total_consider - len(considered),
            "labeled_skip": total_skip, "comparable_skip": len(skipped), "unavailable_skip": total_skip - len(skipped),
            "original_unwanted_in_inbox": sum(row["original_queue"] == "inbox" for row in skipped),
            "current_unwanted_in_inbox": sum(row["current"] in VISIBLE_OUTCOMES for row in skipped),
            "comparable": len(comparable), "unavailable": len(rows) - len(comparable),
            "history_size": len(rows)}


def index_cases(items):
    if not isinstance(items, list):
        raise ValueError("Replay report must contain an items list.")
    cases = {}
    for item in items:
        version = item.get("version") if isinstance(item, dict) else None
        if not isinstance(version, str) or not version or version in cases:
            raise ValueError("Replay report must have a unique assessment version for each item.")
        if not {"label", "original_queue", "current"} <= item.keys():
            raise ValueError(f"Incomplete replay result for case {version}.")
        if item["current"] not in (*OUTCOMES, "unavailable"):
            raise ValueError(f"Invalid replay outcome for case {version}.")
        cases[version] = item
    return cases


def pairing_issue(baseline, candidate):
    if baseline is None:
        return "baseline_missing"
    if candidate is None:
        return "candidate_missing"
    if baseline["current"] not in OUTCOMES:
        return "baseline_unavailable"
    if not baseline.get("input_digest") or not candidate.get("input_digest"):
        return "input_unverified"
    if baseline["input_digest"] != candidate["input_digest"]:
        return "input_changed"
    if baseline["label"] != candidate["label"]:
        return "label_changed"
    return None


def compare_replays(baseline, candidate):
    items = []
    paired = []
    for version in sorted(baseline.keys() | candidate.keys()):
        before, after = baseline.get(version), candidate.get(version)
        status = pairing_issue(before, after)
        if status is None:
            status = "comparable" if after["current"] in OUTCOMES else "candidate_unavailable"
        if status == "comparable":
            paired.append(version)
        items.append({"version": version, "status": status, "baseline_outcome": before["current"] if before else None,
                      "candidate_outcome": after["current"] if after else None})
    statuses = Counter(item["status"] for item in items)
    return {"summary": {"case_count": len(items), "comparable": len(paired), "unavailable": len(items) - len(paired),
                        "by_status": dict(statuses),
                        "baseline": replay_summary([baseline[version] for version in paired]),
                        "candidate": replay_summary([candidate[version] for version in paired])},
            "items": items}


def main():
    parser = argparse.ArgumentParser(description="Replay the configured model on saved assessments. May incur provider charges.")
    parser.add_argument("--current-brief", action="store_true",
                        help="Replay using the current profile and Search Brief rather than the historical version.")
    parser.add_argument("--baseline", help="Compare with a saved JSON report. Use - to read from stdin.")
    args = parser.parse_args()
    baseline = None
    if args.baseline is not None:
        try:
            saved = json.load(sys.stdin) if args.baseline == "-" else json.loads(
                Path(args.baseline).read_text(encoding="utf-8"))
            baseline = index_cases(saved.get("items") if isinstance(saved, dict) else None)
        except (OSError, ValueError) as exc:
            parser.error(f"Cannot read baseline report: {exc}")
        if not any(case.get("input_digest") and case["current"] in OUTCOMES for case in baseline.values()):
            parser.error("No usable baseline cases. Generate a fresh baseline report with at least one complete result.")
    try:
        # Keep graph telemetry out of stdout so the report can be saved as JSON.
        with redirect_stdout(sys.stderr):
            with db() as conn:
                profile = profile_data(conn) if args.current_brief else None
                rows = conn.execute(REPLAY_ROWS).fetchall()
            if not rows and baseline is None:
                parser.error("No labeled decisions have a comparable screening.")
            results = replay(rows, profile=profile, baseline=baseline) if rows else []
    except ValueError as exc:
        parser.error(str(exc))
    report = {"summary": replay_summary(results), "items": results}
    if baseline is not None:
        report["comparison"] = compare_replays(baseline, index_cases(results))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
