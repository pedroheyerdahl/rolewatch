"""Replay screening on saved assessments or a versioned fixture panel."""
import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path
from statistics import median
from time import perf_counter
from uuid import UUID

from psycopg import sql

from .config import OPENAI_MODEL, model_configured
from .queues import CANONICAL_JOB
from .store import APPLIED_STATUSES, POLICY, bind_workspace, db, digest, profile_data, replay_workspace_id
from .telemetry import failure_reason

VISIBLE_OUTCOMES = ("strong", "plausible", "needs_review")
OUTCOMES = (*VISIBLE_OUTCOMES, "excluded")
DECISION_FIELDS = {"outcome", "reason", "evidence", "uncertainties", "central_duty", "location_scope", "work_location",
                   "remote_evidence", "employer_evidence", "role_level", "pay_fit", "requirements_fit", "review_question",
                   "primary_work", "screening_criterion"}
EXPECTED_FIELDS = {"outcome", "primary_work", "location_scope", "pay_fit", "requirements_fit", "screening_criterion", "evidence"}
DEFAULT_CALL_LIMIT = 120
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


class ReplayBudgetExhausted(RuntimeError):
    pass


def replay(rows, *, profile=None, baseline=None, engine="live", max_calls=None):
    """Full graph replay; model calls may incur charges."""
    from langchain_core.callbacks import UsageMetadataCallbackHandler

    from .graph import build_graph, screening_call_guard

    if engine == "jev":
        from .jev import assess_posting

        gateway_key = os.getenv("AI_GATEWAY_API_KEY", "").strip()
        if not gateway_key:
            raise ValueError("Set AI_GATEWAY_API_KEY for a Jev fixture replay.")
    else:
        if not model_configured():
            raise ValueError("Set OPENAI_API_KEY for a full graph replay.")
        graph = build_graph(allow_research=max_calls is None)

    attempts = 0

    def reserve():
        nonlocal attempts
        if attempts >= max_calls:
            raise ReplayBudgetExhausted
        attempts += 1

    results = []
    for row in rows:
        version = row["version"]
        item = {"version": version, "label": row["label"], "original_queue": row["stratum"],
                "original_result": decision_evidence(row.get("original_result")), "input_digest": None}
        if max_calls is not None:
            item["expected"] = row["expected"]
        usage = UsageMetadataCallbackHandler()
        output, decision = {}, None
        status = "ok"
        start = perf_counter()
        before = attempts
        guard_token = screening_call_guard.set(reserve) if max_calls is not None else None
        try:
            envelope = row["input"]
            graph_input = {"posting": envelope["posting"],
                           "profile": profile if profile is not None else envelope["profile"]}
            item["input_digest"] = digest(graph_input)
            if baseline is not None and pairing_issue(baseline.get(version), item):
                status = "not_run"
            else:
                restored_input = _restore_archived_pay(graph_input, saved_profile=profile is None)
                if engine == "jev":
                    output = {"result": assess_posting(restored_input["posting"], restored_input["profile"], gateway_key)}
                else:
                    output = graph.invoke({"input": restored_input}, {"callbacks": [usage]})
                decision = decision_evidence(output.get("result"))
                if issues := output.get("screening_issues"):
                    status = "incomplete"
                    item["screening_issues"] = issues
                elif not decision or decision.get("outcome") not in OUTCOMES:
                    status = "unavailable"
        except ReplayBudgetExhausted:
            status = "incomplete"
            item["error"] = "call_budget_exhausted"
        except Exception as exc:
            status = "error"
            item["error"] = failure_reason(exc)
        finally:
            if guard_token is not None:
                screening_call_guard.reset(guard_token)
                item["model_attempts"] = attempts - before
        elapsed_ms = None if status == "not_run" else round((perf_counter() - start) * 1000, 3)
        reported = usage.usage_metadata.values()
        model_calls = item.get("model_attempts", output.get("model_calls"))
        # A completed decision without a model call ends before eligibility research.
        if status == "not_run" or (status == "ok" and model_calls is None and not reported):
            model_calls = 0
        # Both paths can observe the same response. The graph uses zero for unreported usage.
        tokens = {}
        for field in ("input_tokens", "output_tokens"):
            counted = max(sum(counts[field] for counts in reported), output.get(field, 0))
            tokens[field] = counted if counted or reported or model_calls == 0 else None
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
    if baseline.get("expected") != candidate.get("expected"):
        return "expectation_changed"
    return None


def compare_replays(baseline, candidate, *, include_history=True):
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
    summary = {"case_count": len(items), "comparable": len(paired), "unavailable": len(items) - len(paired),
               "by_status": dict(statuses)}
    if include_history:
        summary.update(baseline=replay_summary([baseline[version] for version in paired]),
                       candidate=replay_summary([candidate[version] for version in paired]))
    return {"summary": summary, "items": items}


def fixture_panel(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("version"), str) or not data["version"]:
        raise ValueError("Fixture panel needs a version.")
    profiles, cases = data.get("profiles"), data.get("cases")
    if not isinstance(profiles, dict) or not isinstance(cases, list) or not cases:
        raise ValueError("Fixture panel needs profiles and at least one case.")
    rows, seen = [], set()
    for case in cases:
        case_id = case.get("id") if isinstance(case, dict) else None
        if not isinstance(case_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", case_id) or case_id in seen:
            raise ValueError("Fixture cases need unique lowercase IDs.")
        seen.add(case_id)
        profile_name = case.get("profile")
        profile = profiles.get(profile_name) if isinstance(profile_name, str) else None
        posting = case.get("posting")
        if (not isinstance(profile, dict) or not isinstance(posting, dict)
                or not all(isinstance(posting.get(field), str) and posting[field].strip() for field in ("title", "description"))):
            raise ValueError(f"Case {case_id} needs a known profile and a posting title and description.")
        expected = case.get("expected")
        if (not isinstance(expected, dict) or expected.get("outcome") not in ("visible", "excluded")
                or expected.keys() - EXPECTED_FIELDS
                or not all(isinstance(value, str) for field, value in expected.items() if field != "evidence")):
            raise ValueError(f"Case {case_id} needs supported expectation fields and an outcome of visible or excluded.")
        evidence = expected.get("evidence", [])
        if (not isinstance(evidence, list) or (expected["outcome"] == "excluded" and not evidence)
                or not all(isinstance(group, list) and group and all(isinstance(text, str) and text.strip() for text in group)
                           for group in evidence)):
            raise ValueError(f"Case {case_id} needs nonempty evidence groups for an exclusion, with at least one excerpt per group.")
        posting = {"company": "Example employer", **posting, "key": case_id, "url": f"https://example.test/jobs/{case_id}"}
        rows.append({"version": case_id, "label": "consider" if expected["outcome"] == "visible" else "skip",
                     "expected": expected, "stratum": None, "input": {"posting": posting, "profile": profile}})
    return {"version": data["version"], "digest": digest(data)}, rows


def fixture_score(item):
    if item["current"] == "unavailable":
        return None
    actual = item.get("result") or {}
    screened_out = item["current"] == "excluded" or actual.get("location_scope") == "excluded"
    actual = {**actual, "outcome": "excluded" if screened_out else "visible"}
    expected = item["expected"]
    mismatches = {field: actual.get(field) for field, value in expected.items() if field != "evidence" and actual.get(field) != value}
    if actual["outcome"] == expected["outcome"] and (groups := expected.get("evidence")):
        quotes = [" ".join(evidence["quote"].casefold().split()) for evidence in actual.get("evidence", [])]
        missing = [group for group in groups if not any(
            re.search(rf"(?<!\w){re.escape(' '.join(excerpt.casefold().split()))}(?!\w)", quote)
            for excerpt in group for quote in quotes
        )]
        if missing:
            mismatches["evidence"] = missing
    return mismatches


def fixture_evaluation(items, baseline, comparison):
    failures = {item["version"]: findings for item in items if (findings := fixture_score(item))}
    false_drops = sorted(case for case, findings in failures.items() if findings.get("outcome") == "excluded")
    missed_conflicts = sorted(case for case, findings in failures.items() if findings.get("outcome") == "visible")
    usable = [item for item in items if item["current"] != "unavailable"]
    comparable = comparison["summary"]["comparable"] if comparison else len(usable)
    complete = comparable == len(items) and (comparison is None or comparison["summary"]["case_count"] == len(items))
    result = {"verdict": "complete" if complete else "inconclusive", "cases": len(items),
              "comparable": comparable, "false_drops": false_drops, "missed_conflicts": missed_conflicts,
              "failures": failures, "model_attempts": sum(item["model_attempts"] for item in items),
              "median_elapsed_ms": median(item["elapsed_ms"] for item in usable) if usable else None}
    if baseline is None or result["verdict"] == "inconclusive":
        return result
    previous = {key: mismatches for key, item in baseline.items() if (mismatches := fixture_score(item))}
    previous_checks = {(case, field) for case, fields in previous.items() for field in fields}
    checks = {(case, field) for case, fields in failures.items() for field in fields}
    new = sorted(checks - previous_checks)
    fixed = sorted(previous_checks - checks)
    fixed_cases = sorted(previous.keys() - failures.keys())
    new_false_drops = [case for case in false_drops if previous.get(case, {}).get("outcome") != "excluded"]
    result.update(new_false_drops=new_false_drops, new_failed_checks=new, fixed_checks=fixed, fixed_cases=fixed_cases,
                  baseline_false_drops=sum(fields.get("outcome") == "excluded" for fields in previous.values()),
                  baseline_missed_conflicts=sum(fields.get("outcome") == "visible" for fields in previous.values()))
    if new_false_drops:
        result["verdict"] = "regressed"
    elif new:
        result["verdict"] = "mixed" if fixed_cases else "regressed"
    else:
        result["verdict"] = "improved" if fixed_cases else "unchanged"
    return result


def fixture_markdown(report, baseline):
    score = report["evaluation"]
    lines = ["## Screening evaluation", "", f"**{score['verdict'].capitalize()}** · {score['comparable']}/{score['cases']} cases",
             f"Engine: `{report['configuration']['engine']}` · Model attempts: {score['model_attempts']}"]
    if score["median_elapsed_ms"] is not None:
        lines.append(f"Median time per scored case: {score['median_elapsed_ms']:,.0f} ms")
    lines.extend(["",
             "| Measure | Cases |", "| --- | ---: |", f"| False drops | {len(score['false_drops'])} |",
             f"| Missed confirmed conflicts | {len(score['missed_conflicts'])} |",
             f"| Cases missing expected evidence | {sum('evidence' in fields for fields in score['failures'].values())} |",
             f"| Cases failing any expectation | {len(score['failures'])} |"])
    if "new_false_drops" in score:
        lines.extend([f"| Baseline false drops | {score['baseline_false_drops']} |",
                      f"| Baseline missed confirmed conflicts | {score['baseline_missed_conflicts']} |",
                      f"| New false drops | {len(score['new_false_drops'])} |"])
    changes = []
    for item in report["items"]:
        case = item["version"]
        previous = baseline.get(case) if baseline is not None else None
        if case in score["failures"] or item["current"] == "unavailable" or (previous and previous["current"] != item["current"]):
            before = previous["current"] if previous else "—"
            details = ", ".join(score["failures"].get(case, ())) or item.get("error", item["status"])
            changes.append(f"| `{case}` | {before} | {item['current']} | {details} |")
    if changes:
        lines.extend(["", "| Case | Baseline | Candidate | Check |", "| --- | --- | --- | --- |", *changes])
    return "\n".join(lines) + "\n"


def fixture_configuration(engine, max_calls):
    if engine == "jev":
        from .jev import MODEL
    else:
        MODEL = OPENAI_MODEL
    revision = os.getenv("GITHUB_SHA")
    if not revision:
        try:
            revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError):
            revision = None
    return {"engine": engine, "model": MODEL, "policy": POLICY, "revision": revision,
            "eligibility_research": False, "attempt_limit": max_calls}


def main():
    parser = argparse.ArgumentParser(description="Replay the configured model on saved assessments. May incur provider charges.")
    parser.add_argument("--current-brief", action="store_true",
                        help="Replay using the current profile and Search Brief rather than the historical version.")
    parser.add_argument("--baseline", help="Compare with a saved JSON report. Use - to read from stdin.")
    parser.add_argument("--fixtures", type=Path, help="Read a versioned fixture panel instead of workspace history.")
    parser.add_argument("--workspace", type=UUID, help="Workspace UUID (defaults to the only workspace).")
    parser.add_argument("--engine", choices=("live", "jev"), default="live", help="Model path for fixture replay.")
    parser.add_argument("--max-calls", type=int, help=f"Fixture provider attempt cap (default {DEFAULT_CALL_LIMIT}).")
    parser.add_argument("--markdown", type=Path, help="Write the fixture scorecard as Markdown.")
    args = parser.parse_args()
    if args.fixtures and args.current_brief:
        parser.error("Fixture replay uses the supplied profiles. Omit --current-brief.")
    if args.fixtures and args.workspace is not None:
        parser.error("Fixture replay does not use a workspace. Omit --workspace.")
    if not args.fixtures and (args.engine != "live" or args.max_calls is not None or args.markdown):
        parser.error("--engine jev, --max-calls and --markdown require --fixtures.")
    if args.max_calls is not None and args.max_calls < 1:
        parser.error("--max-calls must be positive.")
    baseline = None
    if args.baseline is not None:
        try:
            saved = json.load(sys.stdin) if args.baseline == "-" else json.loads(
                Path(args.baseline).read_text(encoding="utf-8"))
            baseline = index_cases(saved.get("items") if isinstance(saved, dict) else None)
        except (OSError, ValueError) as exc:
            parser.error(f"Cannot read baseline report: {exc}")
        if not args.fixtures and not any(case.get("input_digest") and case["current"] in OUTCOMES for case in baseline.values()):
            parser.error("No usable baseline cases. Generate a fresh baseline report with at least one complete result.")
    if args.fixtures:
        try:
            panel, rows = fixture_panel(args.fixtures)
            if baseline is not None and (saved.get("panel") != panel or any("expected" not in item for item in baseline.values())):
                parser.error("Baseline fixture panel differs. Run the baseline on this panel before comparing.")
            max_calls = args.max_calls or DEFAULT_CALL_LIMIT
            with redirect_stdout(sys.stderr):
                results = replay(rows, baseline=baseline, engine=args.engine, max_calls=max_calls)
            comparison = compare_replays(baseline, index_cases(results), include_history=False) if baseline is not None else None
            report = {"panel": panel, "configuration": fixture_configuration(args.engine, max_calls),
                      "evaluation": fixture_evaluation(results, baseline, comparison), "items": results}
            if comparison is not None:
                report.update(comparison=comparison, baseline_configuration=saved.get("configuration"))
            if args.markdown:
                args.markdown.write_text(fixture_markdown(report, baseline), encoding="utf-8")
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        print(json.dumps(report, indent=2))
        return 2 if report["evaluation"]["verdict"] == "inconclusive" else 0
    try:
        # Keep graph telemetry out of stdout so the report can be saved as JSON.
        with bind_workspace(replay_workspace_id(args.workspace)), redirect_stdout(sys.stderr):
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
    raise SystemExit(main())
