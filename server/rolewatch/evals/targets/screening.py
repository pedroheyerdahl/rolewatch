"""Evaluate the screening graph on synthetic cases or saved decisions."""
import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from uuid import UUID

from psycopg import sql

from ... import graph
from ...config import exa_configured, screening_engine
from ...queues import CANONICAL_JOB
from ...store import APPLIED_STATUSES, POLICY, bind_workspace, db, digest, profile_data, replay_workspace_id
from ..decision_set import decision_rows
from ..scorecard import VISIBLE_OUTCOMES, exceeds_quality_allowance, impact_verdict, review_digest
from ..screening_sample import sample_rows, write_sample

OUTCOMES = (*VISIBLE_OUTCOMES, "excluded")
DECISION_FIELDS = {"outcome", "reason", "evidence", "uncertainties", "central_duty", "location_scope", "work_location",
                   "remote_evidence", "employer_evidence", "role_level", "pay_fit", "requirements_fit", "review_question",
                   "primary_work", "screening_criterion"}
EXPECTED_FIELDS = {"outcome", "primary_work", "location_scope", "pay_fit", "requirements_fit", "screening_criterion", "evidence"}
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


def decision_evidence(decision, *, include_profile_question=False):
    fields = DECISION_FIELDS | {"profile_question"} if include_profile_question else DECISION_FIELDS
    return None if decision is None else {key: value for key, value in decision.items() if key in fields}


def _restore_archived_pay(graph_input, *, saved_profile):
    posting, profile = graph_input["posting"], graph_input["profile"]
    if not posting.get("salary_cap") and (maximum := posting.get("salary_usd_max")) is not None:
        posting = {**posting, "salary_cap": {"currency": "USD", "annual_maximum": maximum}}
    criteria = profile.get("criteria", {})
    if saved_profile and "pay_currency" not in criteria and criteria.get("salary_minimum"):
        profile = {**profile, "criteria": {**criteria, "pay_currency": "USD"}}
    return {**graph_input, "posting": posting, "profile": profile}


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
        posting = {"company": "Example employer", "url": f"https://example.test/jobs/{case_id}",
                   **posting, "key": case_id}
        rows.append({"version": case_id, "label": "consider" if expected["outcome"] == "visible" else "skip",
                     "expected": expected, "stratum": None, "input": {"posting": posting, "profile": profile},
                     "group": case.get("group"), "split": case.get("split")})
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


GRAPH_STEPS = ("screening_assessment", "pay_confirmation", "preference_confirmation",
               "requirement_confirmation", "qualification_confirmation", "remote_option_confirmation")
RESEARCH_STEPS = ("eligibility_research", "eligibility_followup", "application_boundary_confirmation")
JEV_STEPS = ("early_exclusion", "early_exclusion_location_confirmation")


def build(args):
    workspace = replay_workspace_id(args.workspace)
    with bind_workspace(workspace), db(read_snapshot=True) as conn:
        write_sample(args.build, conn, workspace, args)


def cases(args):
    if args.baseline_report is not None and not args.dataset:
        if not any(item.get("input_digest") and item.get("current") in OUTCOMES
                   for item in args.baseline_report["items"]):
            raise ValueError("No usable baseline cases. Generate a fresh baseline report with at least one complete result.")
    recorded_route = getattr(args, "recorded_route", None)
    route = screening_engine(default="luna" if recorded_route in (None, "screening") else recorded_route)
    workspace = None
    decisions = bool(args.dataset and (args.dataset / "decisions.json").is_file())
    sample = bool(args.dataset and args.dataset.is_dir()) and not decisions
    if decisions:
        if args.workspace is not None or args.current_brief:
            raise ValueError("The decision set uses its saved profile. Omit --workspace and --current-brief.")
        panel, profile, rows = None, None, decision_rows(args.dataset)
    elif sample:
        if args.current_brief:
            raise ValueError("The frozen sample uses its saved profiles.")
        saved_workspace, rows = sample_rows(args.dataset)
        workspace = UUID(saved_workspace)
        if args.workspace is None and args.mode != "replay":
            raise ValueError("Pass --workspace for paid runs on a frozen sample.")
        if args.workspace is not None and args.workspace != workspace:
            raise ValueError("--workspace does not match the frozen sample.")
        panel, profile = None, None
    elif args.dataset:
        if args.current_brief or args.workspace is not None:
            raise ValueError("The fixture panel uses its own profiles. Omit --workspace and --current-brief.")
        panel, rows = fixture_panel(args.dataset)
        profile = None
    else:
        workspace = replay_workspace_id(args.workspace)
        with bind_workspace(workspace), db() as conn:
            rows = conn.execute(REPLAY_ROWS).fetchall()
            profile = profile_data(conn) if args.current_brief else None
        if not rows and not args.baseline:
            raise ValueError("No labeled decisions have a comparable screening.")
        panel = None

    allow_research = panel is None
    steps = (*GRAPH_STEPS, *RESEARCH_STEPS) if allow_research else GRAPH_STEPS
    providers = ("openai", "ats_form") if allow_research else ("openai",)
    if allow_research and exa_configured():
        providers = (*providers, "exa")
    if route == "jev":
        steps = (*JEV_STEPS, *steps)
        providers = ("jev", *providers)
    compiled = graph.build_graph(allow_research=allow_research)
    for row in rows:
        envelope = row["input"]
        group = row.get("group")
        if not sample:
            posting = envelope["posting"]
            envelope = {"posting": posting, "profile": profile if profile is not None else envelope["profile"]}
            group = group or posting.get("company") or row["version"]
        yield {**row, "id": row["version"], "input": envelope, "profile_is_historical": profile is None and not decisions,
               "group": group, "split": row.get("split") or ("development" if panel else "history"),
               "expected": row.get("expected"), "panel": panel, "steps": steps, "providers": providers,
               "compiled": compiled, "workspace": workspace, "policy": POLICY, "route": route,
               "report_fields": report_fields(row)}


def run(case):
    envelope = _restore_archived_pay(case["input"], saved_profile=case.get("profile_is_historical", True))
    return case["compiled"].invoke({"input": envelope, "screening_route": case.get("route") or screening_engine()})


def report_fields(case):
    traffic = case.get("traffic", False)
    original = decision_evidence(case.get("original_result"), include_profile_question=traffic)
    fields = {"version": case["version"], "original_result": original, "current": "unavailable"}
    if traffic:
        return {**fields, "traffic": True, "replayable": case["replayable"]}
    return {**fields, "label": case["label"], "original_queue": case["stratum"], "reason": case.get("reason")}


def score(case, output):
    decision = decision_evidence(output.get("result"), include_profile_question=case.get("traffic", False))
    status = "ok"
    item = {"result": decision}
    if issues := output.get("screening_issues"):
        status = "incomplete"
        item["screening_issues"] = issues
    elif not decision or decision.get("outcome") not in OUTCOMES:
        status = "unavailable"
    item.update(status=status, current=decision["outcome"] if status == "ok" else "unavailable")
    if status == "ok":
        card = output["result"]
        item["screening_features"] = {
            "recommended": (card["outcome"] in ("strong", "plausible") and card.get("location_scope") != "excluded"
                            and card.get("primary_work") == "target" and card.get("requirements_fit") in ("met", "gaps")),
            "profile_question": card.get("profile_question"),
        }
    if case.get("expected") is not None:
        item["failed_checks"] = fixture_score({**item, "expected": case["expected"]}) or {}
    return item


def summary(rows):
    if rows and rows[0].get("traffic"):
        quality = [row for row in rows if row["quality"]]
        return {"quality_cases": len(quality), "quality_employers": len({row["group"] for row in quality}),
                "quality_completed": sum(row["current"] != "unavailable" for row in quality),
                "missing_inputs": sum(not row["replayable"] for row in rows)}
    if not rows or rows[0].get("expected") is None:
        quality = replay_summary(rows)
        return {**quality, "primary_errors": quality["current_screened_out"],
                "secondary_errors": quality["current_unwanted_in_inbox"],
                "primary_denominator": quality["comparable_consider"],
                "secondary_denominator": quality["comparable_skip"]}
    usable = [row for row in rows if row["current"] != "unavailable"]
    failures = {}
    for row in usable:
        # Older Model regression reports have the result and expectations but no scored checks.
        checks = row["failed_checks"] if "failed_checks" in row else fixture_score(row)
        if checks:
            failures[row.get("id") or row["version"]] = checks
    false_drops = sorted(case for case, checks in failures.items() if checks.get("outcome") == "excluded")
    missed_conflicts = sorted(case for case, checks in failures.items() if checks.get("outcome") == "visible")
    return {"false_drops": false_drops, "missed_conflicts": missed_conflicts, "failures": failures,
            "primary_errors": len(false_drops), "secondary_errors": len(missed_conflicts),
            "primary_denominator": len(usable), "secondary_denominator": len(usable),
            "cases_missing_expected_evidence": sum("evidence" in checks for checks in failures.values()),
            "unknowns": {"expected": sum(value == "unknown" for row in rows
                                        for value in row["expected"].values()),
                         "preserved": sum(value == "unknown" and (row.get("result") or {}).get(field) == "unknown"
                                          for row in rows for field, value in row["expected"].items())}}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build a private screening traffic sample.")
    parser.add_argument("--build", type=Path, required=True, metavar="DIR")
    parser.add_argument("--workspace", type=UUID)
    parser.add_argument("--size", type=int, default=300)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--window-end", type=datetime.fromisoformat)
    parser.add_argument("--reviewed", type=Path, help="Earlier reviewed screening cases to exclude by opening family.")
    args = parser.parse_args(argv)
    if args.size < 1:
        parser.error("--size must be positive.")
    try:
        build(args)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def markdown_details(report, _amount, _whole):
    quality = report["quality"]
    lines = []
    if "comparable_consider" in quality:
        kept = quality["comparable_consider"] - quality["current_screened_out"]
        removed = quality["comparable_skip"] - quality["current_unwanted_in_inbox"]
        lines.extend(["", f"**Good kept {kept} of {quality['labeled_consider']} · "
                      f"bad removed {removed} of {quality['labeled_skip']}** · "
                      f"unavailable {quality['unavailable_consider']} good, {quality['unavailable_skip']} bad"])
        by_reason = {}
        for row in report["items"]:
            if row.get("label") == "skip":
                total, gone = by_reason.get(row.get("reason") or "none", (0, 0))
                by_reason[row.get("reason") or "none"] = (total + 1, gone + (row["current"] == "excluded"))
        lines.extend(["", "| Declined reason | Removed |", "| --- | ---: |"])
        lines.extend(f"| {reason} | {gone} of {total} |" for reason, (total, gone) in sorted(by_reason.items()))
    if "cases_missing_expected_evidence" in quality:
        lines.extend(["", f"Cases missing expected citations {quality['cases_missing_expected_evidence']} · "
                      f"unknowns preserved {quality['unknowns']['preserved']}/{quality['unknowns']['expected']}"])
    return lines


def configure(args, recorded):
    if args.max_calls is None and args.dataset and args.dataset.is_file():
        args.max_calls = 120
    if args.mode != "replay":
        return
    if "providers" in recorded:
        if args.recorded_route is None:
            args.recorded_route = "jev" if "jev" in recorded["providers"] else "luna"
    elif not (args.dataset and args.dataset.is_file()):
        raise ValueError("History replay needs recorded provider settings. Supply the original report with --baseline.")


LEGACY_ROUTE = "luna"


def gate_verdict(component, *, saved, report, baseline, evidence, before, after, case_count,
                 challenge_failure, review_workspace):
    header = report["header"]
    previous_header = saved.get("header", {})
    summary = report["comparison"]["summary"]
    verdict = "inconclusive"
    if evidence is not None:
        # The adjudicated cohort is a separate denominator from the fixture panel.
        quality = evidence.get("adjudicated_quality", {})
        quality_fields = {"case_count", "primary_before", "primary_after", "secondary_before", "secondary_after"}
        if (isinstance(quality, dict) and all(type(quality.get(field)) is int and quality[field] >= 0
                                            for field in quality_fields)):
            if review_workspace is not None:
                before_digest = review_digest(previous_header, baseline.values(), review_workspace)
                digests = {"baseline_review_digest": before_digest,
                           "candidate_review_digest": header.get("review_digest")}
                if (previous_header.get("review_digest") != before_digest
                        or any(evidence.get(key) != value for key, value in digests.items())
                        or quality["case_count"] != summary["candidate"]["quality_completed"]):
                    return {"verdict": "inconclusive", "component_verdict": component,
                            "reason": "promotion_evidence_mismatch"}
            verdict = impact_verdict(
                {"primary_errors": quality["primary_before"], "secondary_errors": quality["secondary_before"]},
                {"primary_errors": quality["primary_after"], "secondary_errors": quality["secondary_after"]},
                header["thresholds"], case_count=quality["case_count"],
                new_challenge_failure=challenge_failure or bool(evidence.get("new_challenge_failures")),
                promotion=evidence,
            )
            if verdict != "inconclusive" and all(
                "primary_errors" in arm and "secondary_errors" in arm for arm in (before, after)
            ) and exceeds_quality_allowance(before, after, case_count):
                verdict = "reject"
    return {"verdict": verdict, "component_verdict": component}


def node_cases(args, fixture, steps, providers, *, after_gate=False):
    if args.workspace is not None or args.current_brief:
        raise ValueError("Screening nodes use saved inputs. Omit --workspace and --current-brief.")
    path = args.dataset or Path(__file__).resolve().parents[3] / "tests" / "fixtures" / fixture
    panel, rows = fixture_panel(path)
    for row in rows:
        envelope = row["input"]
        if after_gate and graph.facts_gate(envelope["posting"], envelope["profile"]):
            continue
        yield {**row, "id": row["version"], "panel": panel, "steps": steps, "providers": providers,
               "report_fields": {"current": "unavailable"}}


def proposed_card(envelope, draft):
    """Score what a model proposed before confirmation, using the production grounding rules."""
    if draft.findings is None:
        return draft.card
    posting, profile = envelope["posting"], envelope["profile"]
    criteria = graph.screening_context(posting, profile)["search_criteria"]
    proposals, maximum = graph.exclusion_proposals(draft.card, draft.findings, posting, profile, criteria, draft.facts)
    answers = dict.fromkeys(range(len(proposals)), True)
    card = graph.decide(draft.card, draft.findings, posting["description"], criteria["salary_minimum"],
                        proposals, answers, maximum)
    sources = graph.posting_sources(posting)
    remote_only = (None, False) if draft.from_jev else graph.remote_only_arrangement(criteria, sources[0])
    return graph.eligibility_result(card, draft.findings.eligibility, criteria, sources, posting["description"],
                                    remote_only=remote_only, early_screening=draft.from_jev)


def score_node(case, card, **outcome):
    scored = {"result": decision_evidence(card, include_profile_question=True), "current": card["outcome"]}
    return {**scored, **outcome, "failed_checks": fixture_score({**scored, "expected": case["expected"]}) or {}}
