"""Pair cases, summarize the provider measurements, and apply the impact gate."""
from collections import Counter, defaultdict
from decimal import Decimal
from math import ceil, isfinite
from statistics import median

from ..store import digest


SCREENING_THRESHOLDS = {
    "primary_gain_per_100": 1, "cost_gain_fraction": 0.10, "p95_gain_fraction": 0.10,
    "overall_p95_ratio": 1.10, "retained_p95_ratio": 1.10,
}

VISIBLE_OUTCOMES = ("strong", "plausible", "needs_review")

MEASUREMENT_FIELDS = {
    "id", "group", "split", "repeat", "version", "input_digest", "expected", "calls", "elapsed_ms",
    "latency_ms", "usage", "cost_usd", "model_attempts", "original_result", "original_queue",
}


def index_cases(items):
    if not isinstance(items, list):
        raise ValueError("Baseline report must contain an items list.")
    indexed = {}
    for item in items:
        case_id = item.get("id", item.get("version")) if isinstance(item, dict) else None
        if not isinstance(case_id, str) or not case_id or case_id in indexed:
            raise ValueError("Baseline report must have a unique ID for each item.")
        indexed[case_id] = item
    return indexed


def pairing_issue(before, after, *, require_completed=True):
    if before is None:
        return "baseline_missing"
    if after is None:
        return "candidate_missing"
    if not before.get("input_digest") or not after.get("input_digest"):
        return "input_unverified"
    if before["input_digest"] != after["input_digest"]:
        return "input_changed"
    for field, issue in (("label", "label_changed"), ("expected", "expectation_changed"),
                         ("split", "split_changed"), ("group", "group_changed"), ("quality", "quality_membership_changed")):
        if field in before and before.get(field) != after.get(field):
            return issue
    if require_completed and not completed(before):
        return "baseline_unavailable"
    return None


def completed(row):
    return row.get("status", "ok") == "ok" and row.get("current") != "unavailable"


def compare_replays(baseline, candidate, *, summarize=None):
    items = []
    paired = []
    for case_id in sorted(baseline.keys() | candidate.keys()):
        before, after = baseline.get(case_id), candidate.get(case_id)
        status = pairing_issue(before, after)
        if status is None:
            status = "comparable" if completed(after) else "candidate_unavailable"
        changed = []
        if status == "comparable":
            paired.append(case_id)
            optional = {"path", "failed_checks", "screening_features"}
            fields = (before.keys() | after.keys()) - MEASUREMENT_FIELDS - optional
            fields |= (before.keys() & after.keys()) & optional
            changed = sorted(field for field in fields if before.get(field) != after.get(field))
        items.append({"version": case_id, "status": status, "changed_fields": changed,
                      "baseline_outcome": before.get("current") if before else None,
                      "candidate_outcome": after.get("current") if after else None})
    statuses = Counter(item["status"] for item in items)
    summary = {"case_count": len(items), "comparable": len(paired), "unavailable": len(items) - len(paired),
               "by_status": dict(statuses)}
    if summarize is not None:
        summary.update(baseline=summarize([baseline[key] for key in paired]),
                       candidate=summarize([candidate[key] for key in paired]))
    return {"summary": summary, "items": items,
            "changed_cases": [item for item in items if item["status"] != "comparable" or item["changed_fields"]]}


def total(values):
    values = list(values)
    if any(value is None for value in values):
        return None
    return float(sum(Decimal(str(value)) for value in values))


def percentiles(values):
    available = sorted(value for value in values if value is not None)
    return {"count": len(available), "p50_ms": median(available) if available else None,
            "p95_ms": available[ceil(0.95 * len(available)) - 1] if available else None}


def measurements(rows, recorder):
    by_provider, by_step, by_path = defaultdict(list), defaultdict(list), defaultdict(list)
    provider_models = defaultdict(set)
    for row in rows:
        # Parallel provider calls can overlap. Preserve the provider sequence for screening
        # and report the measured wall clock separately.
        by_path[row["path"]].append(row["latency_ms"])
        for call in row["calls"]:
            by_provider[call["provider"]].append(call)
            by_step[call["step"]].append(call)
            if call["model"]:
                provider_models[call["step"]].add(call["model"])

    def costs(groups):
        return {key: {"calls": len(calls), "usd": total(call["dollars"] for call in calls),
                      "unpriced_calls": sum(call["dollars"] is None for call in calls)}
                for key, calls in sorted(groups.items())}

    provider_costs = costs(by_provider)
    for provider, stats in provider_costs.items():
        stats["basis"] = {"openai": "usage estimate", "exa": "provider-reported",
                          "jev": "gateway-reported or usage estimate"}.get(provider, "provider reply")

    all_costs = total(row["cost_usd"] for row in rows)
    per_item = all_costs / len(rows) if all_costs is not None and rows else None
    costs_block = {
        "usd": all_costs,
        "usd_per_item": per_item, "usd_per_1000_items": per_item * 1_000 if per_item is not None else None,
        "estimated_spend_usd": float(recorder.spent), "unreported_live_cost_upper_bound_usd": float(recorder.unreported),
        "live_calls": recorder.attempts, "by_provider": provider_costs, "by_step": costs(by_step),
    }
    latency = {"item": percentiles(row["latency_ms"] for row in rows if completed(row)),
               "by_step": {step: percentiles(call["latency_ms"] for call in calls) for step, calls in sorted(by_step.items())},
               "by_path": {path: percentiles(values) for path, values in sorted(by_path.items())},
               "wall_clock": percentiles(row["elapsed_ms"] for row in rows if completed(row))}
    return costs_block, latency, {step: sorted(models) for step, models in provider_models.items()}


def exceeds_quality_allowance(before, after, case_count):
    return (after["primary_errors"] - before["primary_errors"] > max(1, case_count / 100)
            or after["secondary_errors"] - before["secondary_errors"] > max(1, 3 * case_count / 100))


def impact_verdict(before, after, thresholds, *, case_count, new_challenge_failure=False, promotion=None):
    """Evaluate complete, comparable arms. Promotion measures come from the block 5 cohorts."""
    if case_count < 1 or any(arm.get("primary_errors") is None for arm in (before, after)):
        return "inconclusive"
    cost_before, cost_after = before.get("cost"), after.get("cost")
    p95_before, p95_after = before.get("p95"), after.get("p95")
    retained_before, retained_after = before.get("retained_p95"), after.get("retained_p95")
    feature_loss = False
    if promotion is not None:
        feature_keys = ("lost_warranted_questions", "lost_supported_recommendations")
        if (promotion.get("feature_review_complete") is not True
                or promotion.get("challenge_complete") is not True
                or any(not isinstance(promotion.get(key), list) for key in feature_keys)):
            return "inconclusive"
        feature_loss = any(promotion[key] for key in feature_keys)
        cost_before, cost_after = promotion.get("traffic_cost_before"), promotion.get("traffic_cost_after")
        p95_before, p95_after = promotion.get("live_p95_before"), promotion.get("live_p95_after")
        retained_before, retained_after = promotion.get("live_retained_p95_before"), promotion.get("live_retained_p95_after")

    quality_rejected = new_challenge_failure or feature_loss or exceeds_quality_allowance(before, after, case_count)
    if promotion is None and quality_rejected:
        return "reject"
    measurements_needed = [cost_before, cost_after, p95_before, p95_after]
    if promotion is not None or retained_before is not None or retained_after is not None:
        measurements_needed += [retained_before, retained_after]
    if any(type(value) not in (int, float) or not isfinite(value) or value < 0
           for value in measurements_needed):
        return "inconclusive"
    if quality_rejected:
        return "reject"

    primary_change = after["primary_errors"] - before["primary_errors"]
    secondary_change = after["secondary_errors"] - before["secondary_errors"]
    if p95_after > p95_before * thresholds["overall_p95_ratio"] or (
        retained_before is not None and retained_after > retained_before * thresholds["retained_p95_ratio"]
    ):
        return "reject"
    quality_got_worse = primary_change > 0 or secondary_change > 0
    if quality_got_worse and (cost_before <= 0 or cost_after > cost_before * 0.70):
        return "reject"
    if cost_after > cost_before * 1.10:
        return "needs_owner" if primary_change < 0 or secondary_change < 0 else "reject"

    primary_gain = -primary_change * 100 / case_count >= thresholds["primary_gain_per_100"]
    cost_gain = cost_before > 0 and cost_after <= cost_before * (1 - thresholds["cost_gain_fraction"])
    p95_gain = p95_before > 0 and p95_after <= p95_before * (1 - thresholds["p95_gain_fraction"])
    return "pass" if primary_gain or cost_gain or p95_gain else "reject"


def promotion_thresholds(evidence):
    thresholds = SCREENING_THRESHOLDS.copy()
    if evidence is not None and "thresholds" in evidence:
        proposed = evidence["thresholds"]
        if (not isinstance(proposed, dict) or not proposed.keys() <= thresholds.keys()
                or any(type(value) not in (int, float) or not isfinite(value) or value <= 0
                       for value in proposed.values())):
            raise ValueError("Promotion thresholds must be positive numbers for the supported gains and p95 ceilings.")
        thresholds.update(proposed)
    return thresholds


def quality_summary(summarize, rows):
    quality = summarize(rows)
    quality["groups"] = len({row["group"] for row in rows if "group" in row and completed(row)})
    return quality


def insufficient_coverage(report):
    coverage = report["coverage"]
    comparison = report.get("comparison", {}).get("summary")
    header = report["header"]
    if not header.get("review_digest") or header.get("mode") == "replay":
        return coverage["completed"] < coverage["total"] or bool(comparison and comparison["unavailable"])
    if comparison is None:
        return (coverage["total"] - coverage["completed"]) * 10 > coverage["total"]
    statuses = comparison["by_status"]
    failed = statuses.get("baseline_unavailable", 0) + statuses.get("candidate_unavailable", 0)
    # Refuse missing or mismatched case identities regardless of the failure allowance.
    return comparison["unavailable"] != failed or failed * 10 > comparison["case_count"]


def review_digest(header, rows, workspace):
    # Cached replies reproduce the evidence even when elapsed time and billed spend change.
    return digest({
        "workspace": str(workspace),
        "settings": {key: header.get(key) for key in
                     ("target", "dataset_digest", "route", "policy", "models", "overrides", "step_digests", "providers")},
        "items": [{key: row.get(key) for key in
                   ("id", "quality", "status", "current", "result", "screening_features", "screening_issues", "error", "path",
                    "cost_usd", "latency_ms")} for row in rows],
    })


def failed_check_counts(row):
    checks = row.get("failed_checks") or ()
    if isinstance(checks, dict):
        # Screening stores evidence or outcome values. Profile checks store error counts.
        return Counter({name: value if type(value) is int else 1 for name, value in checks.items()})
    return Counter(checks)


def impact_gate(saved, report, baseline, candidate, evidence, summarize, *, review_workspace=None):
    comparison = report["comparison"]
    summary = comparison["summary"]
    # The owner compares eligible yield across the three discovery arms.
    if report["header"]["target"] == "discovery_run" or not summary["comparable"] or (summary["unavailable"] and (
        insufficient_coverage(report)
        or any(not completed(row) and row.get("status") != "input_unavailable"
               for arm in (baseline, candidate) for row in arm.values())
    )):
        return {"verdict": "inconclusive", "component_verdict": "inconclusive"}
    header = report["header"]
    previous_header = saved.get("header", {})
    same_cost = saved.get("cost", {}).get("usd_per_item") == report.get("cost", {}).get("usd_per_item")
    same_latency = (saved.get("latency", {}).get("item", {}).get("p95_ms")
                    == report.get("latency", {}).get("item", {}).get("p95_ms"))
    routes = [arm.get("route") for arm in (previous_header, header)]
    if header["target"] == "screening":
        routes = ["luna" if route == "screening" else route for route in routes]
    neutral = (not comparison["changed_cases"] and same_cost and same_latency
               and routes[0] == routes[1]
               and all(header.get(field) == previous_header.get(field)
                       for field in ("policy", "step_digests", "models")))
    if neutral and evidence is None:
        return {"verdict": "neutral", "component_verdict": "neutral"}

    pairs = [(baseline[key], item) for key, item in candidate.items()
             if completed(baseline[key]) and completed(item)]
    retained_pairs = [(before, after) for before, after in pairs if all(
        row.get("current") in VISIBLE_OUTCOMES for row in (before, after)
    )]
    challenge_failure = any(after.get("split") == "challenge" and failed_check_counts(after) - failed_check_counts(before)
                            for before, after in pairs)
    thresholds = header["thresholds"]

    def measures(arm, retained, quality):
        cost = arm.get("cost", {}).get("usd_per_item")
        if header["target"] == "title_triage":
            cost = arm["downstream"].get("all_in_usd")
        return {**quality, "cost": cost,
                "p95": arm.get("latency", {}).get("item", {}).get("p95_ms"),
                "retained_p95": percentiles(row.get("latency_ms") for row in retained)["p95_ms"]}

    baseline_quality = comparison["summary"].get("baseline") or summarize(list(baseline.values()))
    before = measures(saved, [pair[0] for pair in retained_pairs], baseline_quality)
    after = measures(report, [pair[1] for pair in retained_pairs], report["quality"])
    if header["target"] == "discovery_planner":
        if after["inspected_known_verified"] < before["inspected_known_verified"]:
            return {"verdict": "reject", "component_verdict": "reject"}
        if not after["verified_inspection_labeled_cases"] or after["verification_unavailable_cases"]:
            return {"verdict": "inconclusive", "component_verdict": "inconclusive"}
    has_reference = all("primary_errors" in item and "secondary_errors" in item for item in (before, after))
    component = "inconclusive"
    if neutral:
        component = "neutral"
    elif has_reference:
        labeled_count = before.get("labeled_titles", len(pairs))
        component = impact_verdict(
            before, after, thresholds, case_count=labeled_count, new_challenge_failure=challenge_failure,
        )
    verdict = component
    if header["target"] == "title_triage" and component in ("neutral", "pass"):
        # This component omits the description audit and the owner's promotion thresholds.
        verdict = "needs_owner"
    if header["target"] == "screening":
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
                    thresholds, case_count=quality["case_count"],
                    new_challenge_failure=challenge_failure or bool(evidence.get("new_challenge_failures")),
                    promotion=evidence,
                )
                if verdict != "inconclusive" and has_reference and exceeds_quality_allowance(before, after, len(pairs)):
                    verdict = "reject"
    return {"verdict": verdict, "component_verdict": component}


def build_report(header, panel, rows, recorder, summary, saved, baseline, evidence, *, review_workspace=None):
    costs, latency, observed_models = measurements(rows, recorder)
    header["models"].update(observed_models)
    header["providers"] = sorted(set(header["providers"]) | costs["by_provider"].keys())
    if review_workspace is not None:
        header["review_digest"] = review_digest(header, rows, review_workspace)
    by_status = Counter(row["status"] for row in rows)
    completed_count = sum(completed(row) for row in rows)
    outcomes = Counter(row["current"] for row in rows if "current" in row)
    quality = quality_summary(summary, rows)
    downstream = quality.get("downstream", {
        "outcomes": dict(outcomes), "forwarded": sum(outcomes[outcome] for outcome in VISIBLE_OUTCOMES), "cost_usd": None,
    })
    if header["target"] == "title_triage":
        downstream = {**downstream, "all_in_usd": total([costs["usd"], downstream["cost_usd"]])}
    report = {
        "header": header, "panel": panel, "items": rows, "quality": quality,
        "coverage": {"attempted": len(rows) - by_status["not_run"], "completed": completed_count,
                     "comparable": completed_count, "total": len(rows), "by_status": dict(by_status),
                     "by_error": dict(Counter(row["error"] for row in rows if "error" in row))},
        "cost": costs, "latency": latency,
        "downstream": downstream,
    }
    if baseline is not None:
        candidate = index_cases(rows)

        def summarize(items):
            return quality_summary(summary, items)

        comparison = compare_replays(baseline, candidate, summarize=summarize if panel is None else None)
        if header["target"] == "title_triage":
            comparable_ids = (item["version"] for item in comparison["items"] if item["status"] == "comparable")
            comparison["new_protected_drops"] = {
                case_id: newly_dropped for case_id in comparable_ids
                if (newly_dropped := sorted(set(candidate[case_id]["protected_drops"])
                                            - set(baseline[case_id]["protected_drops"])))
            }
        report["comparison"] = comparison
        report["coverage"].update(comparable=comparison["summary"]["comparable"],
                                  pairing_statuses=comparison["summary"]["by_status"])
        report["gate"] = impact_gate(saved, report, baseline, candidate, evidence, summarize,
                                     review_workspace=review_workspace)
        if evidence is not None:
            report["gate"]["promotion_evidence"] = evidence
    return report


def markdown(report):
    header, quality, cost, latency = (report[key] for key in ("header", "quality", "cost", "latency"))
    coverage = report["coverage"]
    gate = report.get("gate", {})

    def amount(value):
        return f"${value:.6f}" if value is not None else "—"

    def whole(value):
        return f"{value:,.0f}" if value is not None else "—"

    if "quality_cases" in quality:
        quality_line = (f"Quality subset {quality['quality_completed']}/{quality['quality_cases']} completed "
                        f"across {quality['quality_employers']} employers · missing inputs {quality['missing_inputs']}")
    else:
        primary = quality["primary_errors"]
        primary_score = (f"{primary}/{quality.get('primary_denominator', coverage['comparable'])}"
                         if primary is not None else "unavailable")
        quality_line = (f"Primary errors {primary_score} · "
                        f"secondary errors {quality['secondary_errors']}/{quality.get('secondary_denominator', coverage['comparable'])}")

    lines = [
        f"## Evaluation for {header['target']}", "",
        f"Revision `{header['revision']}` · {header['mode']} · {header['route']} · "
        f"`{header['dataset'] or 'workspace history'}` ({header['dataset_version'] or 'frozen inputs'})",
        "", f"Splits {', '.join(header['split'])} · pricing {header['pricing_date']} · budget `{header['budget']}`",
        f"Models `{header['models']}` · overrides `{header['overrides']}`",
        f"Impact thresholds `{header['thresholds']}`",
        "", f"Attempted {coverage['attempted']}/{coverage['total']} · "
        f"completed {coverage['completed']} · comparable {coverage['comparable']}",
        "", f"Coverage statuses `{coverage['by_status']}`",
        "", quality_line,
        f"Independent groups {quality['groups']}",
        "", f"Production cost {amount(cost['usd'])} · {amount(cost['usd_per_item'])} per item · "
        f"{amount(cost['usd_per_1000_items'])} per 1,000 items",
        f"Evaluation spend {amount(cost['estimated_spend_usd'])} from {cost['live_calls']} live calls · "
        f"unreported live cost up to {amount(cost['unreported_live_cost_upper_bound_usd'])}",
        "", "| Provider or step | Calls | Cost | Cost basis | p50 ms | p95 ms |",
        "| --- | ---: | ---: | --- | ---: | ---: |",
    ]
    for name, stats in cost["by_provider"].items():
        lines.append(f"| {name} | {stats['calls']} | {amount(stats['usd'])} | {stats['basis']} | — | — |")
    for name, stats in cost["by_step"].items():
        step = latency["by_step"][name]
        lines.append(f"| `{name}` | {stats['calls']} | {amount(stats['usd'])} |  | "
                     f"{whole(step['p50_ms'])} | {whole(step['p95_ms'])} |")
    lines.extend(["", "| Item path | Items | p50 ms | p95 ms |", "| --- | ---: | ---: | ---: |"])
    for path, stats in {"all completed items": latency["item"], **latency["by_path"]}.items():
        lines.append(f"| {path} | {stats['count']} | {whole(stats['p50_ms'])} | {whole(stats['p95_ms'])} |")
    downstream = report["downstream"]
    lines.extend(["", f"Forwarded {downstream['forwarded']} · downstream cost {amount(downstream['cost_usd'])} · "
                  f"outcomes `{downstream['outcomes']}`",
                  "", f"Step digests `{header['step_digests']}`"])
    if header["target"] == "title_triage":
        usage = {}
        for key in ("model_calls", "input_tokens", "output_tokens"):
            counts = [row["usage"][key] for row in report["items"]]
            usage[key] = None if None in counts else sum(counts)
        lines.extend([
            "", f"Labeled titles {quality['labeled_titles']}/{quality['titles']} · failed batches {quality['failed_batches']}",
            f"Calls {whole(usage['model_calls'])} · input tokens {whole(usage['input_tokens'])} · "
            f"output tokens {whole(usage['output_tokens'])}",
            f"Estimated downstream detail reads {downstream['detail_reads']} and assessments {downstream['assessments']}",
            f"Units {downstream['unit_cost_usd']} · estimated all-in cost {amount(downstream['all_in_usd'])}",
        ])
        if "comparison" in report:
            lines.append(f"Newly dropped protected titles {sum(map(len, report['comparison']['new_protected_drops'].values()))}")
    if header["target"] == "discovery_run":
        lines.extend(["", "| Brief | Searches | Inspections | Verified | Visible | Location eligible | Visible and eligible | Wall clock ms |",
                      "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"])
        for row in report["items"]:
            if "verified_openings" in row:
                lines.append(f"| {row['id']} | {row['searches_used']} | {row['inspections_used']} | "
                             f"{row['verified_openings']} | {row['visible_openings']} | {row['eligible_openings']} | "
                             f"{row['visible_eligible_openings']} | {whole(row['elapsed_ms'])} |")
    if header["target"] == "discovery_planner":
        lines.extend(["", f"Known verified leads inspected {quality['inspected_known_verified']} "
                      f"across {quality['verified_inspection_labeled_cases']} labeled cases"])
        if quality["verification_unavailable_cases"]:
            lines.append(f"Captures missing verification evidence {quality['verification_unavailable_cases']}")
    if "cases_missing_expected_evidence" in quality:
        lines.extend(["", f"Cases missing expected citations {quality['cases_missing_expected_evidence']} · "
                      f"unknowns preserved {quality['unknowns']['preserved']}/{quality['unknowns']['expected']}"])
    if header["target"] == "page_reader":
        pending = (report.get("panel") or {}).get("unconfirmed_references", 0)
        lines.extend(["", f"Confirmed references {quality['confirmed_references']} · awaiting review {pending}",
                      f"Missed originals {quality['missed_originals']} · wrong closures {quality['wrong_closures']} · "
                      f"false verified openings {quality['false_verified_openings']}",
                      f"Reader turns {quality['reader_turns']} · "
                      f"cost per verified opening {amount(quality['usd_per_verified_opening'])}"])
        if quality.get("expected_ats_handoffs"):
            lines.append(f"Missed ATS handoffs {quality['missed_ats_handoffs']}/{quality['expected_ats_handoffs']}")
    if header["target"] == "preferred_selection":
        lines.extend(["", f"Employers {quality['companies']} · unknown results {quality['unknown_in_pool']} · "
                      f"unknown results shortlisted {quality['unknown_selected']}",
                      f"Missed openings {quality['missed_openings']} · "
                      f"non-openings shortlisted {quality['unproductive_selections']}"])
    if failures := quality.get("failures"):
        lines.extend(["", "| Case | Failed checks |", "| --- | --- |"])
        for case_id, checks in failures.items():
            lines.append(f"| `{case_id}` | {', '.join(checks)} |")
    if gate:
        lines.extend(["", f"**{gate['verdict']}** · component verdict **{gate['component_verdict']}**"])
    changed = report.get("comparison", {}).get("changed_cases", [])
    failed = [row for row in report["items"] if not completed(row)]
    if changed:
        lines.extend(["", "| Changed case | Baseline | Candidate | Reason |", "| --- | --- | --- | --- |"])
        for row in changed:
            reason = ", ".join(row["changed_fields"]) or row["status"]
            lines.append(f"| `{row['version']}` | {row['baseline_outcome']} | {row['candidate_outcome']} | {reason} |")
    if failed:
        lines.extend(["", "| Incomplete case | Status | Detail |", "| --- | --- | --- |"])
        for row in failed:
            lines.append(f"| `{row['id']}` | {row['status']} | {row.get('error', ', '.join(row.get('screening_issues', [])))} |")
    return "\n".join(lines) + "\n"
