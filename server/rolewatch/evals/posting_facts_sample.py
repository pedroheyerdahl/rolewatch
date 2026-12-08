"""Build the private posting-facts sample and measure the screening funnel on a restored database.

    python -m rolewatch.evals.posting_facts_sample --build ../data/evals/posting-facts --size 200 --seed 1
    python -m rolewatch.evals.posting_facts_sample --report --since 2026-12-02 --build ../data/evals/posting-facts
"""
import argparse
import csv
import io
import json
import random
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path

from .. import store
from ..boards import posting_employment, structured_source_facts
from ..boards.application import application_source, application_target
from ..countries import COUNTRIES, country_code
from ..graph import ARRANGEMENT_CONFLICT_REASON
from ..criteria import BELOW_MINIMUM_REASON
from ..paid_usage import OPENAI_TOKEN_RATES
from .recordings import Recorder, private_path

SAMPLE_VERSION = "posting-facts-sample-v1"
EMPLOYER_CAP = 3
REVIEW_ROWS = 60
REPORT_MIN_ASSESSMENTS = 500
REPORT = Path(__file__).resolve().parents[3] / "docs" / "ai-workflow-rollout" / "results" / "5b.md"
MEASURED = "## Funnel measurements"
ALL_MODES = {"remote", "hybrid", "onsite"}

# Current postings: still on a watched board, with a board payload and a finished production screening.
CURRENT_POSTINGS = """
SELECT DISTINCT ON (j.workspace_id, j.id)
       j.workspace_id::text AS workspace, j.id AS job_id, j.company, j.title, j.url, j.posting,
       split_part(j.posting->>'key', ':', 1) AS kind, a.version, a.result
FROM jobs j
JOIN assessments a ON a.workspace_id=j.workspace_id AND a.job_id=j.id AND a.state='complete'
JOIN runs r ON r.workspace_id=a.workspace_id AND r.id=a.run_id
WHERE j.duplicate_of IS NULL AND jsonb_typeof(j.posting->'raw')='object'
  AND a.result->>'outcome' IN ('strong','plausible','needs_review','excluded')
  AND EXISTS (SELECT 1 FROM job_sources s WHERE s.workspace_id=j.workspace_id AND s.job_id=j.id AND s.on_board)
  AND (%(workspaces)s::uuid[] IS NULL OR j.workspace_id=ANY(%(workspaces)s::uuid[]))
ORDER BY j.workspace_id, j.id, r.created_at DESC, a.version DESC
"""

# Each posting's latest finished screening in the window, with the settings it was screened against.
SCREENED = """
SELECT DISTINCT ON (a.workspace_id, a.job_id)
       a.workspace_id::text AS workspace, j.posting, split_part(j.posting->>'key', ':', 1) AS kind, a.result,
       a.input#>'{profile,criteria}' AS criteria,
       ARRAY(SELECT e.name FROM employer_exclusions e WHERE e.workspace_id=a.workspace_id) AS blocked
FROM assessments a
JOIN runs r ON r.workspace_id=a.workspace_id AND r.id=a.run_id
JOIN jobs j ON j.workspace_id=a.workspace_id AND j.id=a.job_id
WHERE a.state='complete' AND r.created_at >= %(since)s AND jsonb_typeof(j.posting->'raw')='object'
  AND a.result->>'outcome' IN ('strong','plausible','needs_review','excluded')
ORDER BY a.workspace_id, a.job_id, r.created_at DESC, a.version DESC
"""


# Sample


def draw(rows, *, size, seed):
    """Round-robin over (board kind, workspace) strata, at most EMPLOYER_CAP postings per employer."""
    rows = sorted(rows, key=lambda row: (row["workspace"], row["job_id"]))
    random.Random(seed).shuffle(rows)
    strata = defaultdict(list)
    for row in rows:
        strata[(row["kind"], row["workspace"])].append(row)
    queues = [strata[key] for key in sorted(strata)]
    employers, chosen = Counter(), []
    while len(chosen) < size and any(queues):
        for queue in queues:
            while queue:
                row = queue.pop(0)
                employer = " ".join(row["company"].casefold().split())
                if employers[employer] < EMPLOYER_CAP:
                    employers[employer] += 1
                    chosen.append(row)
                    break
            if len(chosen) == size:
                break
    return chosen


def read_form(url):
    if not (target := application_target(url)):
        return {"state": "unread", "cause": "no_reader"}
    form = application_source(target)
    if form is None:
        return {"state": "read", "text": ""}
    if form["kind"] != "application_form":
        return {"state": "unread", "cause": "read_failed", "url": form["url"]}
    return {"state": "read", "url": form["url"], "text": form["text"]}


def source_facts(row):
    """The board facts saved with the posting, read the way store.py reads them."""
    return row["posting"].get("source_facts") or structured_source_facts(row["kind"], row["posting"]["raw"])


def board_modes(row):
    modes = {item["value"] for item in source_facts(row).get("workplace", []) if item.get("value")}
    return modes | ({row["posting"]["workplace"]} if row["posting"].get("workplace") else set())


def offered_modes(row):
    board = board_modes(row)
    location = row["result"].get("work_location") or {}
    return sorted(board | ({location["arrangement"]} if location.get("arrangement") else set()))


def remote_hiring_area(row):
    labels = [item["value"].get("label") or item["value"].get("country")
              for item in source_facts(row).get("applicant_locations", [])]
    return "; ".join(label for label in labels if label)


def review_sheet(cases):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=(
        "case_id", "board_kind", "title", "url", "production_outcome", "production_location_evidence",
        "form_questions", "modes_offered", "remote_hiring_area", "authorization_country", "confirmed", "notes"))
    writer.writeheader()
    for case in cases[:REVIEW_ROWS]:
        result = case["production_result"]
        evidence = (result.get("work_location") or {}).get("evidence") or result.get("remote_evidence") or {}
        writer.writerow({
            "case_id": case["id"], "board_kind": case["board_kind"], "title": case["title"], "url": case["url"],
            "production_outcome": result["outcome"], "production_location_evidence": evidence.get("quote", ""),
            "form_questions": case["form"].get("text", case["form"].get("cause", "")),
            "modes_offered": " | ".join(case["prefill"]["modes_offered"]),
            "remote_hiring_area": case["prefill"]["remote_hiring_area"],
            "authorization_country": case["prefill"]["authorization_country"], "confirmed": "", "notes": "",
        })
    return buffer.getvalue()


def build(conn, destination, *, workspaces, size, seed):
    destination = private_path(destination)
    if (destination / "sample.json").exists():
        raise ValueError("A sample already exists at this destination. Choose a new --build directory.")
    rows = list(conn.execute(CURRENT_POSTINGS, {"workspaces": workspaces or None}))
    if len(rows) < 150:
        raise ValueError(f"Only {len(rows)} current postings have a saved board payload. The block needs 150.")
    cases = []
    for row in draw(rows, size=size, seed=seed):
        result = row["result"]
        cases.append({
            "id": row["version"][:16], "workspace": row["workspace"], "job_id": row["job_id"],
            "board_kind": row["kind"], "title": row["title"], "employer": row["company"], "url": row["url"],
            "posting": {key: value for key, value in row["posting"].items() if key != "raw"},
            "board_payload": row["posting"]["raw"],
            "form": read_form(row["posting"].get("application_url") or row["url"]),
            "production_result": result,
            # Production saves no authorization country, so that column starts empty.
            "prefill": {"modes_offered": offered_modes(row), "remote_hiring_area": remote_hiring_area(row),
                        "authorization_country": ""},
        })
    summary = {"current_postings": len(rows), "drawn": len(cases),
               "by_board_kind": dict(Counter(case["board_kind"] for case in cases)),
               "workspaces": len({case["workspace"] for case in cases}),
               "forms": dict(Counter(case["form"].get("cause", "read") for case in cases))}
    Recorder.save(destination / "sample.json", {"version": SAMPLE_VERSION, "seed": seed, "size": size,
                                                "built_at": datetime.now(timezone.utc).isoformat(),
                                                "summary": summary, "cases": cases}, replace=False)
    (destination / "review.csv").write_text(review_sheet(cases), encoding="utf-8")
    return summary


# Funnel report


LOCATION_REASONS = {
    ARRANGEMENT_CONFLICT_REASON: "work_arrangements",
    "The employer lists this opening as office-based or hybrid.": "work_arrangements",
    "The posting rules out work from your country of residence in your selected arrangements.": "residence",
    "The posting rules out work from your country of residence.": "residence",
    "The posting rules out remote work from your country of residence.": "residence",
    "The posting is primarily in a language you chose to exclude.": "excluded_posting_languages",
    "The employer is based outside your selected headquarters locations.": "employer_locations",
    "The opening requires local payroll in your country of residence.": "exclude_local_payroll",
    "A mandatory qualification conflicts with your saved experience.": "qualifications",
    BELOW_MINIMUM_REASON: "salary_minimum",
}
REQUIREMENT_CRITERIA = {"employment_type": "employment_types", "work_authorization": "authorized",
                        "candidate_language": "languages", "local_payroll": "exclude_local_payroll"}


def production_criterion(result):
    """Name the saved setting a production exclusion applied, from the fields screening records."""
    if criterion := LOCATION_REASONS.get(result.get("reason")):
        return criterion
    if result.get("pay_fit") == "below_minimum":
        return "salary_minimum"
    if criterion := REQUIREMENT_CRITERIA.get(result.get("screening_criterion")):
        return criterion
    if conflict := result.get("preference_conflict"):
        return "missing_skills" if conflict.get("kind") == "missing_skill" else "avoid_required_duties"
    if result.get("primary_work") == "other":
        return "skills"
    return "unattributed"


def allowed_modes(criteria):
    return set(criteria.get("work_arrangements") or ALL_MODES)


def residence_name(criteria):
    return COUNTRIES["names"].get(criteria.get("residence") or "", "")


def board_facts(row):
    facts, raw = source_facts(row), row["posting"]["raw"]
    countries = set()
    for item in facts.get("applicant_locations", []):
        value = item["value"]
        countries.add(country_code(value.get("country")) or country_code(value.get("label")) or value.get("label"))
    language = raw.get("language")
    return {
        "employer": bool((row["posting"].get("company") or "").strip()),
        "language": isinstance(language, dict) and bool(language.get("code")),
        "employment_types": posting_employment(raw),
        "pay": row["posting"].get("salary_cap") is not None,
        "work_options.mode": board_modes(row),
        "work_options.worksites": bool(facts.get("worksites")),
        "work_options.hiring_area": countries,
    }


def board_exclusion(row, facts):
    """The criterion board fields alone would exclude on, under the posting's saved settings, or None."""
    criteria, employer = row["criteria"] or {}, " ".join((row["posting"].get("company") or "").casefold().split())
    if employer and employer in {" ".join(name.casefold().split()) for name in row["blocked"]}:
        return "blocked_employers"
    excluded_languages = set(criteria.get("excluded_posting_languages") or ())
    if facts["language"] and row["posting"]["raw"]["language"]["code"].split("-")[0] in excluded_languages:
        return "excluded_posting_languages"
    wanted_types = set(criteria.get("employment_types") or ())
    if facts["employment_types"] and wanted_types and not wanted_types & set(facts["employment_types"]["types"]):
        return "employment_types"
    if facts["work_options.mode"] and not facts["work_options.mode"] & allowed_modes(criteria):
        return "work_arrangements"
    residence = criteria.get("residence")
    allowed = {residence, *(criteria.get("authorized") or ())}
    if facts["work_options.hiring_area"] and residence and not facts["work_options.hiring_area"] & allowed:
        return "residence"
    return None


def normalized(text):
    return " ".join((text or "").casefold().split())


def description_mode(row):
    """The mode production read from a quote in the description, when it cited one."""
    location = row["result"].get("work_location") or {}
    quote = normalized((location.get("evidence") or {}).get("quote"))
    if location.get("arrangement") and quote and quote in normalized(row["posting"].get("description")):
        return location["arrangement"]
    return None


def form_stage(result, posting):
    """Whether production cited the application form for its exclusion."""
    urls = {item.get("source_url") or "" for item in result.get("evidence") or [] if isinstance(item, dict)}
    # The form reader's URLs: Ashby .../application, Lever .../apply, Greenhouse ...?questions=true.
    return any(url.endswith(("/application", "/apply", "questions=true")) for url in urls)


FIT_CRITERIA = {"skills", "avoid_required_duties", "missing_skills", "qualifications"}


def funnel_stage(row, facts):
    """The earliest funnel stage that could end this posting, from what production found."""
    result = row["result"]
    if result["outcome"] != "excluded":
        return "published"
    if board_exclusion(row, facts):
        return "board"
    criterion = production_criterion(result)
    if criterion in FIT_CRITERIA or criterion == "unattributed":
        return "fit"
    if form_stage(result, row["posting"]):
        return "application"
    if criterion == "employer_locations":
        return "research"
    return "description"


def dollars(result):
    rates = OPENAI_TOKEN_RATES.get((result.get("screening_model") or "openai:gpt-6-luna").split(":")[-1])
    if not rates:
        return None
    # Cached input is not recorded per assessment, so every input token is priced at the full rate.
    return (Decimal(result.get("input_tokens") or 0) * rates[0]
            + Decimal(result.get("output_tokens") or 0) * rates[3]) / 1_000_000


def share(count, total):
    return f"{count / total:.1%} ({count:,}/{total:,})" if total else "n/a"


def measure(rows):
    totals = Counter()
    excluded_by = Counter()
    unknown_location = Counter()
    supply, contradictions, board_mode_exclusions = defaultdict(Counter), Counter(), Counter()
    stages, cost = Counter(), defaultdict(lambda: {"postings": 0, "calls": 0, "input": 0, "output": 0,
                                                    "usd": Decimal(0)})
    readers = Counter()
    for row in rows:
        result, kind = row["result"], row["kind"]
        facts = board_facts(row)
        excluded = result["outcome"] == "excluded"
        totals["screened"] += 1
        totals["excluded"] += excluded
        if excluded:
            stage = result.get("screening_stage") or "unrecorded"
            model = "model call" if (result.get("model_calls") or 0) > 0 else "no model call"
            excluded_by[(production_criterion(result), stage, model)] += 1
        else:
            totals["visible"] += 1
            unknown_location["unknown"] += result.get("location_scope") in (None, "unknown")
        supply[kind]["postings"] += 1
        for field, value in facts.items():
            supply[kind][field] += bool(value)
        if facts["work_options.mode"] and (mode := description_mode(row)):
            contradictions["compared"] += 1
            contradictions["contradicted"] += mode not in facts["work_options.mode"]
        if facts["work_options.mode"] and not facts["work_options.mode"] & allowed_modes(row["criteria"] or {}):
            board_mode_exclusions["board_excludes"] += 1
            contradicted = description_mode(row) in allowed_modes(row["criteria"] or {})
            board_mode_exclusions["description_allows"] += contradicted
            board_mode_exclusions["description_allows_kept"] += contradicted and not excluded
            board_mode_exclusions["kept_visible"] += not excluded
        stages[funnel_stage(row, facts)] += 1
        readers["reader"] += application_target(row["posting"].get("application_url") or row["posting"]["url"]) is not None
        bucket = cost["excluded" if excluded else "kept"]
        bucket["postings"] += 1
        bucket["calls"] += result.get("model_calls") or 0
        bucket["input"] += result.get("input_tokens") or 0
        bucket["output"] += result.get("output_tokens") or 0
        bucket["usd"] += dollars(result) or 0
    return {"totals": totals, "excluded_by": excluded_by, "unknown_location": unknown_location, "supply": supply,
            "contradictions": contradictions, "board_mode_exclusions": board_mode_exclusions, "stages": stages,
            "readers": readers, "cost": cost}


# shortcut: a keyword proxy for forms that ask a location question, until 6b classifies form questions.
LOCATION_QUESTION = re.compile(r"authori[sz]|sponsor|visa|citizen|resid|relocat", re.IGNORECASE)


def form_reads(sample):
    reads = defaultdict(Counter)
    for case in sample["cases"]:
        form = case["form"]
        if form.get("cause") == "no_reader":
            continue
        counts = reads[case["board_kind"]]
        counts[form.get("cause", "read")] += 1
        if LOCATION_QUESTION.search(form.get("text", "")):
            counts["asks_location"] += 1
            counts["asks_location_kept"] += case["production_result"]["outcome"] != "excluded"
    return reads


FIELDS = ("employer", "language", "employment_types", "pay", "work_options.mode", "work_options.worksites",
          "work_options.hiring_area")
STAGE_ORDER = ("board", "application", "description", "research", "fit", "published")


def render(scope, data):
    totals = data["totals"]
    lines = [f"### {scope}", "",
             f"{totals['screened']:,} screened postings, {share(totals['excluded'], totals['screened'])} excluded.", "",
             "**Excluded by criterion and production stage**", "",
             "| Criterion | Production stage | Model | Share of screened |", "|---|---|---|---|"]
    for (criterion, stage, model), count in data["excluded_by"].most_common():
        lines.append(f"| {criterion} | {stage} | {model} | {share(count, totals['screened'])} |")
    lines += ["", f"Visible postings whose location scope is unknown: "
                  f"{share(data['unknown_location']['unknown'], totals['visible'])}.", "",
              "**Board fields that supply each fact, by board kind**", "",
              "| Board kind | Postings | " + " | ".join(f"`{field}`" for field in FIELDS) + " |",
              "|---|---|" + "---|" * len(FIELDS)]
    for kind, counts in sorted(data["supply"].items(), key=lambda item: -item[1]["postings"]):
        cells = " | ".join(f"{counts[field] / counts['postings']:.0%}" for field in FIELDS)
        lines.append(f"| {kind} | {counts['postings']:,} | {cells} |")
    contradictions, exclusions = data["contradictions"], data["board_mode_exclusions"]
    lines += ["", f"Board mode contradicted by a description quote production cited: "
                  f"{share(contradictions['contradicted'], contradictions['compared'])} of postings where both exist. "
                  f"Of the postings a board mode would exclude, the description offers a saved mode in "
                  f"{share(exclusions['description_allows'], exclusions['board_excludes'])}. Production kept "
                  f"{share(exclusions['kept_visible'], exclusions['board_excludes'])} visible, "
                  f"{exclusions['description_allows_kept']:,} of them with that description quote.", "",
              f"Postings on a board with a form reader: {share(data['readers']['reader'], totals['screened'])}.", "",
              "**Cost of screening today, per posting**", "",
              "| Outcome | Postings | Model calls | Input tokens | Output tokens | Model cost (upper bound) |",
              "|---|---|---|---|---|---|"]
    for outcome in ("excluded", "kept"):
        bucket = data["cost"][outcome]
        n = bucket["postings"] or 1
        lines.append(f"| {outcome} | {bucket['postings']:,} | {bucket['calls'] / n:.2f} | {bucket['input'] / n:,.0f} | "
                     f"{bucket['output'] / n:,.0f} | ${bucket['usd'] / n:.4f} |")
    lines += ["", "**Where the funnel would end each posting**", "", "| Stage | Share of screened |", "|---|---|"]
    lines += [f"| {stage} | {share(data['stages'][stage], totals['screened'])} |" for stage in STAGE_ORDER]
    return lines + [""]


def report(conn, *, since, sample=None):
    rows = list(conn.execute(SCREENED, {"since": since}))
    by_workspace = defaultdict(list)
    for row in rows:
        by_workspace[row["workspace"]].append(row)
    large = sorted((ws for ws, items in by_workspace.items() if len(items) >= REPORT_MIN_ASSESSMENTS),
                   key=lambda ws: -len(by_workspace[ws]))
    sections = render(f"All workspaces ({len(by_workspace)})", measure(rows))
    for index, workspace in enumerate(large, 1):
        sections += render(f"Workspace {index} ({share(len(by_workspace[workspace]), len(rows))} of screened postings)",
                           measure(by_workspace[workspace]))
    if sample:
        sections += ["### Form reads in the private sample", "",
                     "| Board kind | Read | Read failed | Asks a location question | Of those, kept visible |",
                     "|---|---|---|---|---|"]
        for kind, counts in sorted(form_reads(sample).items()):
            sections.append(f"| {kind} | {counts['read']} | {counts['read_failed']} | {counts['asks_location']} | "
                            f"{counts['asks_location_kept']} |")
        sections.append("")
    return {"postings": len(rows), "workspaces": len(by_workspace), "large_workspaces": len(large),
            "markdown": "\n".join(sections)}


def write_report(markdown, *, since):
    """Replace the measured section of results/5b.md and keep the written analysis above it."""
    analysis = REPORT.read_text(encoding="utf-8").split(MEASURED, 1)[0] if REPORT.exists() else "# 5b. Cases and funnel data\n\n"
    REPORT.write_text(f"{analysis}{MEASURED}\n\nGenerated by `python -m rolewatch.evals.posting_facts_sample --report "
                      f"--since {since.isoformat()}`. Each posting counts once, with its latest finished screening "
                      f"from a run on or after {since.isoformat()}.\n\n{markdown}", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the private posting-facts sample or the 5b funnel report.")
    parser.add_argument("--build", type=Path, metavar="DIR", help="Sample directory under data/evals/.")
    parser.add_argument("--report", action="store_true", help="Print the funnel measurements as Markdown.")
    parser.add_argument("--workspace", action="append", default=[], metavar="UUID",
                        help="Draw only from this workspace. Repeat for several. Default: every workspace.")
    parser.add_argument("--size", type=int, default=200)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--since", type=date.fromisoformat, help="Report on screenings from runs on or after this day (UTC).")
    args = parser.parse_args(argv)
    try:
        with store.db(control=True, read_snapshot=True) as conn:
            if args.report:
                if not args.since:
                    parser.error("--report needs --since.")
                sample_path = args.build and private_path(args.build) / "sample.json"
                sample = json.loads(sample_path.read_text(encoding="utf-8")) if sample_path and sample_path.exists() else None
                since = datetime.combine(args.since, time(), timezone.utc)
                measured = report(conn, since=since, sample=sample)
                write_report(measured["markdown"], since=args.since)
                print(json.dumps({key: value for key, value in measured.items() if key != "markdown"}))
            elif args.build:
                print(json.dumps(build(conn, args.build, workspaces=args.workspace, size=args.size, seed=args.seed),
                                 indent=2))
            else:
                parser.error("Choose --build DIR or --report.")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
