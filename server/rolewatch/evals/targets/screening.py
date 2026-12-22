"""Evaluate the screening graph on synthetic cases or saved decisions."""
# The only target that reads a live workspace: its frozen sample and its history replay.
ACCEPTS_WORKSPACE = True
import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from uuid import UUID

from ... import application_facts, description_facts, eligibility, employer, graph, index_match
from ...boards.application import Form
from ...config import INDEX_WORKSPACE_ID, exa_configured
from ...content_hash import digest
from ...criteria import criteria_from
from ...eligibility import RULES
from ...paid_usage import PaidUsageLimit
from ...index_version import INDEX_BOARD_VERSION
from ...posting_facts import Fact, PostingFacts
from ...queues import APPLICATIONS, CANONICAL_JOB, RECOMMENDED_K, SCREENING_INPUT, SCREENING_TEXT, SKIPPED
from ...text import text_key
from ...store import (APPLIED_STATUSES, POLICY, bind_workspace, db, profile_data, screening_inputs,
                      with_board_facts)
from ..decision_set import BAD, FLAG, GOOD, LOCATION_REASONS, decision_rows
from ..posting_facts_sample import posting_board_facts, stored_form, with_payload_facts
from ..scorecard import VISIBLE_OUTCOMES, completed, exceeds_quality_allowance, impact_verdict, measured
from ..screening_sample import sample_rows, write_sample

OUTCOMES = (*VISIBLE_OUTCOMES, "excluded")
DECISION_FIELDS = {"outcome", "reason", "evidence", "uncertainties", "central_duty", "location_scope", "work_location",
                   "remote_evidence", "employer_evidence", "role_level", "pay_fit", "requirements_fit", "review_question",
                   "primary_work", "screening_criterion", "screening_stage", "unknowns"}
EXPECTED_FIELDS = {"outcome", "primary_work", "location_scope", "pay_fit", "requirements_fit", "screening_criterion", "evidence",
                   "missing_skills"}
# The saved missing skills a card flags, read back from the flag the fit step writes.
MISSING_SKILL = re.compile(re.escape(graph.MISSING_SKILL_FLAG).replace(r"\{\}", "(.+)"))
# The rules that hide an opening for where it hires or how it is worked. A job declined for its location is handled
# right when one of them hides it, as well as when it stays visible with a flag.
LOCATION_METRICS = {*graph.LOCATION_CRITERIA, "employer_locations", "exclude_local_payroll"}
# The other rules that follow a saved setting: the search brief's work, and the settings `check` applies. A profile
# judgment, such as a qualification conflict, is not one, so a flag case it hides counts against.
SETTING_CRITERIA = {"skills", "avoid_required_duties", *(rule.__name__ for rule in RULES)} - LOCATION_METRICS
# A rejection is an employer outcome. An explicit candidate skip is negative.
DECISION_CASE = f"CASE WHEN {SKIPPED} THEN 'skip' WHEN {APPLICATIONS} THEN 'consider' END"

# One comparison per opening, using the posting saved with the assessment.
# Use the last saved automatic screening from a run started by the first recorded decision,
# when a decision timestamp exists. Imports without timestamps keep unknown dates.
REPLAY_ROWS = f"""
WITH decisions AS (
 SELECT j.id, {DECISION_CASE} AS label,
        (SELECT min(e.recorded_at) FROM application_events e WHERE e.job_id=j.id
         AND e.status<>'Not applied yet') AS decided_at
 FROM jobs j WHERE {CANONICAL_JOB} AND ({DECISION_CASE}) IS NOT NULL
)
SELECT d.label, screening.stratum, screening.version, screening.input, screening.description_body,
       screening.result AS original_result
FROM decisions d
JOIN LATERAL (
   SELECT a.version, {SCREENING_INPUT} AS input, {SCREENING_TEXT} AS description_body, a.result,
          CASE WHEN COALESCE(a.result->>'location_scope', a.input->'posting'->>'location_scope')='excluded'
                 OR a.result->>'outcome'='excluded' THEN 'excluded' ELSE 'inbox' END AS stratum
   FROM assessments a JOIN runs r ON r.id=a.run_id
   WHERE a.job_id=d.id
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


def flagged(row):
    """Whether a flag case was handled right: kept visible with something to ask the user, hidden by another saved
    setting, such as work the brief avoids or a posting language, or, when it was declined for its location, hidden by
    a location rule. A location hide of a case declined for another reason counts against, since the decision does
    not confirm the place. Scored from the saved card, so a baseline report is judged by the same rule as the run it
    is compared with."""
    card = row.get("result") or {}
    if row.get("current") == "excluded":
        criterion = card.get("screening_criterion")
        if criterion in LOCATION_METRICS:
            return row.get("reason") in LOCATION_REASONS
        return criterion in SETTING_CRITERIA
    return row.get("current") in VISIBLE_OUTCOMES and (
        card.get("outcome") == "needs_review" or bool(card.get("unknowns")) or card.get("requirements_fit") == "gaps")


def application_coverage(rows):
    """Count each confirmed application once. It must survive every repeat to count as kept."""
    jobs = {}
    for row in rows:
        if row.get("application_stage"):
            jobs.setdefault(row["version"], []).append(row)
    checked = [runs for runs in jobs.values()
               if all(completed(row) and isinstance(row.get("index_location_excluded"), bool) for row in runs)]
    passed = [runs for runs in checked if not any(row["index_location_excluded"] for row in runs)]
    return {"total": len(jobs), "employers": len({runs[0]["group"] for runs in jobs.values()}),
            "checked": len(checked), "before_ranking": len(passed),
            "kept": sum(all(row["current"] in VISIBLE_OUTCOMES for row in runs) for runs in passed)}


# Top-ranked slots counted for the ranking hit rate: about a first screen and a first session of the inbox.
RANKING_TOP = (10, 25)


def pairwise(positives, negatives):
    """How often a wanted opening ranks above an unwanted one, ties counting half: 0.5 is a coin flip."""
    if not positives or not negatives:
        return None
    wins = sum((p > n) + (p == n) / 2 for p in positives for n in negatives)
    return round(wins / (len(positives) * len(negatives)), 3)


def title_closeness(title, targets):
    """pg_trgm's similarity() between the title and the nearest target title, as the inbox reads it (api.TITLE_CLOSENESS)."""
    def trigrams(text):
        return {f"  {word} "[at:at + 3] for word in re.findall(r"[^\W_]+", text.lower()) for at in range(len(word) + 1)}
    found = trigrams(title)
    return max((len(found & wanted) / (len(found | wanted) or 1) for wanted in map(trigrams, targets)), default=None)


def fuse_order(rows):
    """Set each row's place in Recommended among the ones given, higher first, as api.RECOMMENDED does."""
    for row in rows:
        row["recommended"] = 0
    for signal in ("preference_score", "title_closeness"):
        values = [-1 if row.get(signal) is None else row[signal] for row in rows]
        first = {}
        for place, value in enumerate(sorted(values, reverse=True), 1):
            first.setdefault(value, place)
        for row, value in zip(rows, values, strict=True):
            row["recommended"] += 1 / (RECOMMENDED_K + first[value])


def ranking_summary(rows):
    """Recommended order over the decided openings screening keeps visible: applied and restored ones against
    declined ones. Hard negatives are declined openings screening still rated strong or plausible."""
    visible = [{**row} for row in rows if row["current"] in VISIBLE_OUTCOMES and not row.get("index_location_excluded")]
    # A repeated run ranks each draw on its own, so a repeated opening fills one slot.
    # A draw with no visible opening counts as one with no good opening on top.
    draws = {row.get("repeat", 1): [] for row in rows}
    for row in visible:
        draws[row.get("repeat", 1)].append(row)
    for draw in draws.values():
        fuse_order(draw)
    ordered = [sorted(draw, key=lambda row: -row["recommended"]) for draw in draws.values()]
    good = [row["recommended"] for row in visible if row["label"] == GOOD]
    declined = [row for row in visible if row["label"] in (BAD, FLAG)]
    hard = [row["recommended"] for row in declined if row["current"] in ("strong", "plausible")]
    return {"good": len(good), "declined": len(declined), "hard_declined": len(hard),
            "unscored": sum("preference_score" not in row for row in visible),
            "pairwise": pairwise(good, [row["recommended"] for row in declined]), "pairwise_hard": pairwise(good, hard),
            "top": {str(k): round(sum(row["label"] == GOOD for draw in ordered for row in draw[:k]) / len(ordered), 1)
                    if ordered else 0 for k in RANKING_TOP}}


def replay_summary(rows):
    comparable = [row for row in rows if row["current"] in OUTCOMES]
    considered = [row for row in comparable if row["label"] == "consider"]
    skipped = [row for row in comparable if row["label"] == "skip"]
    flags = [row for row in comparable if row["label"] == "flag"]
    total_consider = sum(row["label"] == "consider" for row in rows)
    total_skip = sum(row["label"] == "skip" for row in rows)
    index = [row for row in considered if "index_location_excluded" in row]
    return {"applied": application_coverage(rows), "labeled_consider": total_consider, "comparable_consider": len(considered),
            "index_good_checked": len(index), "index_good_lost": sum(row["index_location_excluded"] for row in index),
            "original_screened_out": sum(row["original_queue"] == "excluded" for row in considered),
            "current_screened_out": sum(row["current"] == "excluded" for row in considered),
            "good_roles_recovered": sum(row["original_queue"] == "excluded" and row["current"] in VISIBLE_OUTCOMES for row in considered),
            "good_roles_lost": sum(row["original_queue"] == "inbox" and row["current"] == "excluded" for row in considered),
            "unavailable_consider": total_consider - len(considered),
            "labeled_skip": total_skip, "comparable_skip": len(skipped), "unavailable_skip": total_skip - len(skipped),
            "original_unwanted_in_inbox": sum(row["original_queue"] == "inbox" for row in skipped),
            "current_unwanted_in_inbox": sum(row["current"] in VISIBLE_OUTCOMES for row in skipped),
            # An opening the rules keep visible with a flag is a good one when it is hidden.
            "comparable_flag": len(flags),
            "current_flag_hidden": sum(row["current"] == "excluded" and not flagged(row) for row in flags),
            "comparable": len(comparable), "unavailable": len(rows) - len(comparable),
            "history_size": len(rows), "ranking": ranking_summary(comparable)}


def frozen(envelope):
    """The input as saved. Board facts are read from the board payload by current code, so a change to that reader
    leaves the input, and its pairing with an earlier report, the same."""
    posting = {key: value for key, value in envelope["posting"].items() if key != "board_facts"}
    return {**envelope, "posting": posting}


def panel_posting(case_id, posting):
    """A fixture posting as versioning saves it: the facts its board states, read once."""
    posting = {"company": posting.get("employer", "Example employer"), "url": f"https://example.test/jobs/{case_id}",
               **posting, "key": case_id}
    board = posting.pop("board", None) or {"kind": "web", "payload": {}}
    return {**posting, "board_facts": posting_board_facts(board["kind"], board["payload"], posting)}


def incident_rows(case, profiles):
    """One row for each profile the incident set decides the posting for."""
    for expected in case["expected"]:
        decision = {"outcome": expected["outcome"]}
        if criterion := expected.get("criterion"):
            decision["screening_criterion"] = criterion
        if "unknowns" in expected:
            decision["unknowns"] = expected["unknowns"]
        yield {"id": f"{case['id']}--{expected['profile']}" if len(case["expected"]) > 1 else case["id"],
               "profile": profiles[expected["profile"]], "expected": decision}


def single_profile_rows(case, profiles):
    expected = case.get("expected")
    if (not isinstance(expected, dict) or expected.get("outcome") not in ("visible", "excluded")
            or expected.keys() - EXPECTED_FIELDS
            or not all(isinstance(value, str) for field, value in expected.items() if field not in ("evidence", "missing_skills"))
            or not all(isinstance(skill, str) for skill in expected.get("missing_skills", []))):
        raise ValueError(f"Case {case['id']} needs supported expectation fields and an outcome of visible or excluded.")
    evidence = expected.get("evidence", [])
    if (not isinstance(evidence, list) or (expected["outcome"] == "excluded" and not evidence)
            or not all(isinstance(group, list) and group and all(isinstance(text, str) and text.strip() for text in group)
                       for group in evidence)):
        raise ValueError(f"Case {case['id']} needs nonempty evidence groups for an exclusion, with at least one excerpt per group.")
    profile = profiles.get(case.get("profile")) if isinstance(case.get("profile"), str) else None
    yield {"id": case["id"], "profile": profile, "expected": expected}


def fixture_panel(path):
    """The screening panel, the challenge set, or the incident set, whose cases list an expectation per profile."""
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
        posting = case.get("posting")
        if (not isinstance(posting, dict)
                or not all(isinstance(posting.get(field), str) and posting[field].strip() for field in ("title", "description"))):
            raise ValueError(f"Case {case_id} needs a posting title and description.")
        posting = panel_posting(case_id, posting)
        for row in (incident_rows if isinstance(case.get("expected"), list) else single_profile_rows)(case, profiles):
            if not isinstance(row["profile"], dict):
                raise ValueError(f"Case {case_id} needs a known profile.")
            rows.append({"version": row["id"], "label": "consider" if row["expected"]["outcome"] == "visible" else "skip",
                         "expected": row["expected"], "stratum": None,
                         "input": {"posting": posting, "profile": row["profile"]},
                         "group": case.get("group"), "split": case.get("split"),
                         "expected_facts": case.get("expected_facts")})
    return {"version": data["version"], "digest": digest(data)}, rows


def unknown_reason(unknown):
    """How an expectation names an unknown: a disagreement between sources, else the unread cause or the fact state."""
    return "disagreement" if unknown.get("disagreement") else unknown.get("unread_cause") or unknown["state"]


def missing_unknowns(expected, actual):
    """The expected unknowns the result does not flag. A case lists the unknowns it is about, so a flag it does not
    list, such as an unstated pay range, is not a failure."""
    found = {(unknown["criterion"], unknown_reason(unknown)) for unknown in actual or ()}
    return [item for item in expected if (item["setting"], item["reason"]) not in found]


def fixture_score(item):
    if item["current"] == "unavailable":
        return None
    actual = item.get("result") or {}
    screened_out = item["current"] == "excluded" or actual.get("location_scope") == "excluded"
    actual = {**actual, "outcome": "excluded" if screened_out else "visible",
              "missing_skills": [match[1] for flag in actual.get("uncertainties", ()) if (match := MISSING_SKILL.fullmatch(flag))]}
    expected = item["expected"]
    mismatches = {field: actual.get(field) for field, value in expected.items()
                  if field not in ("evidence", "unknowns") and actual.get(field) != value}
    if missing := missing_unknowns(expected.get("unknowns", ()), actual.get("unknowns")):
        mismatches["unknowns"] = missing
    if actual["outcome"] == expected["outcome"] and (groups := expected.get("evidence")):
        quotes = [text_key(evidence["quote"]) for evidence in actual.get("evidence", [])]
        missing = [group for group in groups if not any(
            re.search(rf"(?<!\w){re.escape(text_key(excerpt))}(?!\w)", quote)
            for excerpt in group for quote in quotes
        )]
        if missing:
            mismatches["evidence"] = missing
    return mismatches


FIT_STEPS = ("screening_fit", "preference_confirmation", "requirement_confirmation", "qualification_confirmation")
FACT_STEPS = (application_facts.STEP, description_facts.LOCATION_STEP, description_facts.STEP, employer.STEP)
SEARCH_STEPS = ("eligibility_research",)


def replay_workspace_id(workspace_id: UUID | None) -> UUID:
    with db(control=True) as conn:
        if workspace_id is not None:
            if conn.execute("SELECT 1 FROM rolewatch_control.workspaces WHERE id=%s", (workspace_id,)).fetchone():
                return workspace_id
            raise ValueError("Workspace not found")
        rows = conn.execute("SELECT id FROM rolewatch_control.workspaces WHERE id<>%s LIMIT 2",
                            (INDEX_WORKSPACE_ID,)).fetchall()
    if not rows:
        raise ValueError("No workspace exists")
    if len(rows) > 1:
        raise ValueError("Multiple workspaces exist. Select one with --workspace.")
    return rows[0]["id"]


def build(args):
    workspace = replay_workspace_id(args.workspace)
    with bind_workspace(workspace), db(read_snapshot=True) as conn:
        write_sample(args.build, conn, workspace, args)


BOARD_POSTINGS = "SELECT a.version, j.posting FROM assessments a JOIN jobs j ON j.id=a.job_id WHERE a.version=ANY(%s)"


def rows_with_board_facts(workspace, rows):
    """Envelopes save no board facts: an index posting's come from its version, and one from before the index has them
    read from its job's own board payload."""
    missing = [row["version"] for row in rows if row["input"] and "board_facts" not in row["input"]["posting"]]
    if not missing:
        return rows
    with bind_workspace(workspace), db() as conn:
        jobs = {row["version"]: row["posting"] for row in conn.execute(BOARD_POSTINGS, (missing,))}
        for row in rows:
            if row["version"] not in missing:
                continue
            try:
                posting = row["input"]["posting"]
                row["input"] = {**row["input"], "posting": with_board_facts(posting, conn=conn)
                                if INDEX_BOARD_VERSION in posting else with_payload_facts(posting, jobs[row["version"]])}
            except LookupError:  # KeyError included: the job is gone, or its index version is
                row["replayable"] = False
    return rows


def cases(args):  # noqa: C901
    if args.baseline_report is not None and not args.dataset:
        if not any(item.get("input_digest") and item.get("current") in OUTCOMES
                   for item in args.baseline_report["items"]):
            raise ValueError("No usable baseline cases. Generate a fresh baseline report with at least one complete result.")
    workspace = None
    decisions = bool(args.dataset and (args.dataset / "decisions.json").is_file())
    sample = bool(args.dataset and args.dataset.is_dir()) and not decisions
    if decisions:
        if args.workspace is not None or args.current_brief:
            raise ValueError("The decision set uses its saved profile. Omit --workspace and --current-brief.")
        if args.baseline_report and any(completed(row) and not isinstance(row.get("index_location_excluded"), bool)
                                        for row in args.baseline_report["items"]):
            raise ValueError("Missing pre-ranking location measurements. Rerun the baseline with this evaluator "
                             "on the frozen decision set (docs/DEVELOPMENT.md).")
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
        rows = rows_with_board_facts(workspace, rows)
        panel, profile = None, None
    elif args.dataset:
        if args.current_brief or args.workspace is not None:
            raise ValueError("The fixture panel uses its own profiles. Omit --workspace and --current-brief.")
        panel, rows = fixture_panel(args.dataset)
        profile = None
    else:
        workspace = replay_workspace_id(args.workspace)
        with bind_workspace(workspace), db() as conn:
            rows = screening_inputs(conn, conn.execute(REPLAY_ROWS).fetchall())
            profile = profile_data(conn) if args.current_brief else None
        # Saved decisions are workspace data, so the runner keeps the reports under data/evals/.
        rows = [{**row, "private": True} for row in rows_with_board_facts(workspace, rows)]
        if not rows and not args.baseline:
            raise ValueError("No labeled decisions have a comparable screening.")
        panel = None

    # A fixture holds its form and first-party pages. Saved traffic reads them again.
    steps, providers = (*FACT_STEPS, "screening_route", *FIT_STEPS, "preference_rank"), ("openai",)
    if panel is None:
        steps, providers = (*steps, *SEARCH_STEPS), ("openai", "ats_form", "workday")
        if exa_configured():
            providers = (*providers, "exa")
    compiled = graph.build_graph()
    for row in rows:
        envelope = row["input"]
        group = row.get("group")
        if not sample:
            posting = envelope["posting"]
            envelope = {"posting": posting, "profile": profile if profile is not None else envelope["profile"]}
            group = group or posting.get("company") or row["version"]
        yield {**row, "id": row["version"], "input": envelope,
               "group": group, "split": row.get("split") or ("development" if panel else "history"),
               "expected": row.get("expected"), "panel": panel, "steps": steps, "providers": providers,
               "compiled": compiled, "workspace": workspace, "policy": POLICY, "fixture": panel is not None,
               "decisions": decisions,
               "report_fields": report_fields(row), **({"pairing_input": frozen(envelope)} if envelope else {})}


# The issue a fixture's deferred research raises, and the one its saved failed form raises. Its expectation scores
# the result, so these issues do not make the run incomplete; any other issue, such as a failed model read, does.
FIXTURE_DEFERRAL = "shared_exa"
FIXTURE_ISSUES = {FIXTURE_DEFERRAL, "application_facts_unavailable"}


def saved_form(application):
    """A reader that returns the form a fixture or the decision set saved, in place of reading it again."""
    return lambda _url: stored_form(application) if application else Form(state="no_reader")


def fixture_attempt(posting):
    """The form and pages a fixture saved, in place of reading them again."""
    research = posting.get("research")

    def search(_posting, **_needs):
        if research is None or research["state"] != "read":
            if research is not None and research.get("cause") == "deferred":
                raise PaidUsageLimit("The fixture's research was deferred.", None, reason=FIXTURE_DEFERRAL)
            return None, None
        return tuple(research["pages"]), None

    return graph.ScreeningAttempt(read_form=saved_form(posting.get("application")), research=search)


def run(case):
    envelope = case["input"]
    posting = envelope["posting"]
    if case.get("fixture"):
        attempt = fixture_attempt(posting)
    elif "application" in posting:
        # The decision set froze the form, so both sides of a comparison read the same one.
        attempt = graph.ScreeningAttempt(read_form=saved_form(posting["application"]))
    else:
        attempt = graph.ScreeningAttempt()
    output = case["compiled"].invoke({"input": envelope}, context=attempt)
    if case.get("decisions") and not output.get("screening_issues"):
        # Only the facts available before ranking count. An early exclusion can skip the reads
        # that the index still performs. Reuse screening's answers whenever it ran those reads.
        board = output["stages"]["board_facts"]
        description = output["stages"].get("description_facts")
        location = (PostingFacts(work_options=description.work_options) if description is not None
                    else description_facts.read(posting, description_facts.LOCATION_STEP)[0])
        detail = None
        if (description_facts.open_remote_hiring_area(board, location)
                and description_facts.needs_detail_read(posting["description"])):
            detail = (description.model_copy(update={"work_options": Fact()}) if description is not None
                      else description_facts.read(posting, description_facts.STEP)[0])
        output["index_facts"] = index_match.index_facts(board, location, detail)
    return output


def report_fields(case):
    traffic = case.get("traffic", False)
    original = decision_evidence(case.get("original_result"), include_profile_question=traffic)
    fields = {"version": case["version"], "original_result": original, "current": "unavailable"}
    if case.get("application_stage") in APPLIED_STATUSES:
        fields["application_stage"] = case["application_stage"]
    if traffic:
        return {**fields, "traffic": True, "replayable": case["replayable"]}
    return {**fields, "label": case["label"], "original_queue": case["stratum"], "reason": case.get("reason")}


def score(case, output):
    decision = decision_evidence(output.get("result"), include_profile_question=case.get("traffic", False))
    status = "ok"
    item = {"result": decision}
    if issues := output.get("screening_issues"):
        item["screening_issues"] = issues
    if set(issues or ()) - (FIXTURE_ISSUES if case.get("fixture") else set()):
        status = "incomplete"
    elif not decision or decision.get("outcome") not in OUTCOMES:
        status = "unavailable"
    item.update(status=status, current=decision["outcome"] if status == "ok" else "unavailable")
    if status == "ok":
        card = output["result"]
        if "preference_score" in card:
            item["preference_score"] = card["preference_score"]
        if case.get("stratum"):  # Only openings a person decided are ranked, not fixtures.
            envelope = case["input"]
            item["title_closeness"] = title_closeness(envelope["posting"]["title"], criteria_from(envelope["profile"])["titles"])
        item["screening_features"] = {
            "recommended": (card["outcome"] in ("strong", "plausible") and card.get("location_scope") != "excluded"
                            and card.get("primary_work") == "target" and card.get("requirements_fit") in ("met", "gaps")),
            "profile_question": card.get("profile_question"),
        }
    if case.get("decisions") and status == "ok":
        keys, _ = eligibility.location_keys(output["index_facts"])
        search = eligibility.search_keys(graph.settings(case["input"]))
        item["index_location_excluded"] = keys is not None and set(keys).isdisjoint(search)
    if case.get("expected") is not None:
        item["failed_checks"] = fixture_score({**item, "expected": case["expected"]}) or {}
    return item


def compare(comparison, baseline, candidate):
    """Block individual regressions even if another opening offsets one in the totals."""
    # Application status belongs to the frozen decision. Use that same cohort for
    # paired baselines recorded before reports included the stage.
    paired = comparison["summary"]
    if paired.get("candidate", {}).get("applied", {}).get("total"):
        keys = (pair["version"] for pair in comparison["items"] if pair["status"] == "comparable")
        paired["baseline"]["applied"] = application_coverage(
            dict(baseline[key], application_stage=candidate[key].get("application_stage")) for key in keys)
    regressions = {}
    for pair in comparison["changed_cases"]:
        if pair["status"] != "comparable":
            continue
        key = pair["version"]
        before, after = baseline[key], candidate[key]
        if after.get("expected") is not None or after.get("traffic"):
            continue
        label = after.get("label")
        if label == GOOD and before["current"] in VISIBLE_OUTCOMES and after["current"] == "excluded":
            regressions[key] = "good job lost"
        elif label == GOOD and before.get("index_location_excluded") is False and after.get("index_location_excluded"):
            regressions[key] = "good job lost before ranking"
        elif label == BAD and before["current"] == "excluded" and after["current"] in VISIBLE_OUTCOMES:
            regressions[key] = "declined job admitted"
        elif label == FLAG and flagged(before) and not flagged(after):
            regressions[key] = "flag lost"
    if regressions:
        comparison["regressions"] = regressions


def summary(rows):
    quality = screening_quality(rows)
    if any(row.get("repeat", 1) > 1 for row in rows):
        # The runner appends #N to each case ID. Ignore wording changes and compare the decisions.
        runs = {}
        for row in rows:
            if completed(row):
                card = row.get("result") or {}
                decision = (row["current"], row.get("index_location_excluded"),
                            card.get("location_scope"), card.get("screening_criterion"),
                            flagged(row) if row.get("label") == FLAG else None)
                runs.setdefault(row["id"].rsplit("#", 1)[0], set()).add(decision)
        quality["unstable_decisions"] = sorted(key for key, values in runs.items() if len(values) > 1)
    return quality


def screening_quality(rows):
    if rows and rows[0].get("traffic"):
        quality = [row for row in rows if row["quality"]]
        return {"quality_cases": len(quality), "quality_employers": len({row["group"] for row in quality}),
                "quality_completed": sum(row["current"] != "unavailable" for row in quality),
                "missing_inputs": sum(not row["replayable"] for row in rows)}
    if not rows or rows[0].get("expected") is None:
        quality = replay_summary(rows)
        return {**quality, "primary_errors": quality["current_screened_out"] + quality["current_flag_hidden"],
                "secondary_errors": quality["current_unwanted_in_inbox"],
                "primary_denominator": quality["comparable_consider"] + quality["comparable_flag"],
                "secondary_denominator": quality["comparable_skip"]}
    usable = [row for row in rows if row["current"] != "unavailable"]
    failures = {}
    for row in usable:
        if checks := row["failed_checks"]:
            failures[row.get("id") or row["version"]] = checks
    false_drops = sorted(case for case, checks in failures.items() if checks.get("outcome") == "excluded")
    missed_conflicts = sorted(case for case, checks in failures.items() if checks.get("outcome") == "visible")
    return {"false_drops": false_drops, "missed_conflicts": missed_conflicts, "failures": failures,
            "primary_errors": len(false_drops), "secondary_errors": len(missed_conflicts),
            "primary_denominator": len(usable), "secondary_denominator": len(usable),
            "cases_missing_expected_evidence": sum("evidence" in checks for checks in failures.values()),
            "unknowns": {"expected": sum(expected_unknowns(row) for row in rows),
                         "preserved": sum(preserved_unknowns(row) for row in rows)}}


def expected_unknowns(row):
    """Single-profile cases mark a field `unknown`. Incident rows list each setting with its state or unread cause."""
    expected = row["expected"]
    return sum(value == "unknown" for value in expected.values()) + len(expected.get("unknowns", ()))


def preserved_unknowns(row):
    expected, result = row["expected"], row.get("result") or {}
    scalar = sum(value == "unknown" and result.get(field) == "unknown" for field, value in expected.items())
    if not (listed := expected.get("unknowns")) or not result:
        return scalar
    return scalar + len(listed) - len(missing_unknowns(listed, result.get("unknowns")))


def markdown_details(report, _amount, _whole):
    quality = report["quality"]
    lines = []
    if unstable := quality.get("unstable_decisions"):
        lines.extend(["", "Decisions changed across runs for " + ", ".join(unstable)])
    if regressions := report.get("comparison", {}).get("regressions"):
        lines.extend(["", "### Decision regressions", ""])
        lines.extend(f"- {key} — {reason}" for key, reason in regressions.items())
    if "quality_cases" in quality:
        lines.extend(["", f"Quality subset {quality['quality_completed']}/{quality['quality_cases']} completed across "
                      f"{quality['quality_employers']} employers · missing inputs {quality['missing_inputs']}"])
    if "comparable_consider" in quality:
        kept = quality["comparable_consider"] - quality["current_screened_out"]
        removed = quality["comparable_skip"] - quality["current_unwanted_in_inbox"]
        lines.extend(["", f"**Good kept {kept} of {quality['labeled_consider']} · "
                      f"bad removed {removed} of {quality['labeled_skip']}** · "
                      f"unavailable {quality['unavailable_consider']} good, {quality['unavailable_skip']} bad"])
        if checked := quality.get("index_good_checked"):
            lines.append(f"Location filter before ranking kept {checked - quality['index_good_lost']} of {checked} good jobs.")
        if (applied := quality.get("applied")) and applied["total"]:
            lines.append(f"**Applied jobs** · {applied['total']} across {applied['employers']} employers · "
                         f"{applied['checked']} checked · {applied['before_ranking']} passed the location filter · "
                         f"{applied['kept']} passed both the filter and screening.")
        flag = [row for row in report["items"] if row.get("label") == "flag"]
        if flag:
            settled = [row for row in flag if row["current"] == "excluded" and flagged(row)]
            located = sum((row.get("result") or {}).get("screening_criterion") in LOCATION_METRICS for row in settled)
            hidden = sum(row["current"] == "excluded" for row in flag) - len(settled)
            right = sum(map(flagged, flag))
            unavailable = sum(row["current"] == "unavailable" for row in flag)
            lines.extend(["", f"**Flagged correctly {right} of {len(flag)}** (hidden by a location rule for a "
                          f"location decline {located}, by another setting {len(settled) - located}) · "
                          f"shown without a flag "
                          f"{len(flag) - right - hidden - unavailable} · hidden {hidden} · unavailable {unavailable}"])
        by_reason = {}
        for row in report["items"]:
            # Only the decision set records why an opening was declined.
            if row.get("label") == "skip" and (reason := row.get("reason")):
                total, gone = by_reason.get(reason, (0, 0))
                by_reason[reason] = (total + 1, gone + (row["current"] == "excluded"))
        if (ranking := quality.get("ranking")) and ranking["good"]:
            top = " · ".join(f"top {k}: {good} good" for k, good in ranking["top"].items())
            lines.extend(["", f"**Ranking** · applied above declined {ranking['pairwise']} · above hard declined "
                          f"{ranking['pairwise_hard']} · {top} · {ranking['good']} good, {ranking['declined']} declined "
                          f"({ranking['hard_declined']} hard) visible, {ranking['unscored']} unscored"])
        if by_reason:
            lines.extend(["", "| Declined reason | Removed |", "| --- | ---: |"])
            lines.extend(f"| {reason} | {gone} of {total} |" for reason, (total, gone) in sorted(by_reason.items()))
    if "cases_missing_expected_evidence" in quality:
        lines.extend(["", f"Cases missing expected citations {quality['cases_missing_expected_evidence']} · "
                      f"unknowns preserved {quality['unknowns']['preserved']}/{quality['unknowns']['expected']}"])
    if issues := [row for row in report["items"] if row.get("screening_issues") and row["status"] != "ok"]:
        lines.extend(["", "| Incomplete screening | Issues |", "| --- | --- |"])
        lines.extend(f"| `{row['id']}` | {', '.join(row['screening_issues'])} |" for row in issues)
    return lines


def configure(args, recorded):
    if args.max_calls is None and args.dataset and args.dataset.is_file():
        args.max_calls = 120
    if args.mode == "replay" and "providers" not in recorded and not (args.dataset and args.dataset.is_file()):
        raise ValueError("History replay needs recorded provider settings. Supply the original report with --baseline.")


def review_digest(header, rows, workspace):
    """What the owner reviewed on a traffic sample. Cached replies reproduce it though elapsed time and spend change."""
    return digest({
        "workspace": str(workspace),
        "settings": {key: header.get(key) for key in
                     ("target", "dataset_digest", "route", "policy", "models", "overrides", "step_digests", "providers")},
        "items": [{key: row.get(key) for key in
                   ("id", "quality", "status", "current", "result", "screening_features", "screening_issues", "error", "path",
                    "cost_usd", "latency_ms")} for row in rows],
    })


PROMOTION_QUALITY = ("case_count", "primary_before", "primary_after", "secondary_before", "secondary_after")
FEATURE_LOSSES = ("lost_warranted_questions", "lost_supported_recommendations")


def promotion_verdict(evidence, thresholds, challenge_failure):
    """Promote on the owner's adjudicated traffic cohort, with fresh traffic cost and live p95 in place of the
    fixture's. Missing review or measures leave the verdict inconclusive before quality can reject it."""
    quality = evidence["adjudicated_quality"]
    if (evidence.get("feature_review_complete") is not True or evidence.get("challenge_complete") is not True
            or any(not isinstance(evidence.get(key), list) for key in FEATURE_LOSSES)):
        return "inconclusive"
    arms = [{"primary_errors": quality[f"primary_{arm}"], "secondary_errors": quality[f"secondary_{arm}"],
             "cost": evidence.get(f"traffic_cost_{arm}"), "p95": evidence.get(f"live_p95_{arm}"),
             "retained_p95": evidence.get(f"live_retained_p95_{arm}")} for arm in ("before", "after")]
    if not measured(*(arm[key] for arm in arms for key in ("cost", "p95", "retained_p95"))):
        return "inconclusive"
    rejected = (challenge_failure or bool(evidence.get("new_challenge_failures"))
                or any(evidence[key] for key in FEATURE_LOSSES))
    return impact_verdict(*arms, thresholds, case_count=quality["case_count"], new_challenge_failure=rejected)


def gate_verdict(component, *, saved, report, baseline, evidence, before, after, case_count,
                 challenge_failure, review_workspace):
    if report["comparison"].get("regressions"):
        return {"verdict": "reject", "component_verdict": "reject", "reason": "decision_regression"}
    header = report["header"]
    previous_header = saved.get("header", {})
    summary = report["comparison"]["summary"]
    verdict = "inconclusive"
    if evidence is not None:
        # The adjudicated cohort is a separate denominator from the fixture panel.
        quality = evidence.get("adjudicated_quality", {})
        if isinstance(quality, dict) and all(type(quality.get(field)) is int and quality[field] >= 0
                                             for field in PROMOTION_QUALITY):
            if review_workspace is not None:
                before_digest = review_digest(previous_header, baseline.values(), review_workspace)
                digests = {"baseline_review_digest": before_digest,
                           "candidate_review_digest": header.get("review_digest")}
                if (previous_header.get("review_digest") != before_digest
                        or any(evidence.get(key) != value for key, value in digests.items())
                        or quality["case_count"] != summary["candidate"]["quality_completed"]):
                    return {"verdict": "inconclusive", "component_verdict": component,
                            "reason": "promotion_evidence_mismatch"}
            verdict = promotion_verdict(evidence, header["thresholds"], challenge_failure)
            if verdict != "inconclusive" and all(
                "primary_errors" in arm and "secondary_errors" in arm for arm in (before, after)
            ) and exceeds_quality_allowance(before, after, case_count):
                verdict = "reject"
    return {"verdict": verdict, "component_verdict": component}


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

