"""Build the private posting-facts sample and measure the screening funnel on a restored database.

    python -m rolewatch.evals.posting_facts_sample --build ../data/evals/posting-facts-v2 --size 200 --seed 1
    python -m rolewatch.evals.posting_facts_sample --report --since 2026-12-02 --build ../data/evals/posting-facts-v2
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
from ..boards import structured_source_facts
from ..boards.application import application_target, read_form as read_application_form
from ..config import OPENAI_MODEL
from ..countries import COUNTRIES, country_code
from ..criteria import BELOW_MINIMUM_REASON, quoted_pay_below_minimum
from ..graph import ARRANGEMENT_CONFLICT_REASON
from ..paid_usage import OPENAI_TOKEN_RATES
from ..screening_facts import published_cap
from .recordings import Recorder, private_path, write_atomic

SAMPLE_VERSION = "posting-facts-sample-v2"
# The reader that saved each case's form. Block 6b scores only samples its own reader produced.
FORM_READER = "read_form"
EMPLOYER_CAP = 3
REVIEW_ROWS = 60
REPORT_MIN_ASSESSMENTS = 500
REPORT = Path(__file__).resolve().parents[3] / "docs" / "ai-workflow-rollout" / "results" / "5b.md"
MEASURED = "## Funnel measurements"
ALL_MODES = {"remote", "hybrid", "onsite"}

# Current postings: still on a watched board, with a board payload and a finished screening of the version the job
# holds now. A refresh that changed the posting moves current_version before its screening completes, so a job in
# that window is left out rather than paired with the verdict on its previous version.
CURRENT_POSTINGS = """
SELECT j.workspace_id::text AS workspace, j.id AS job_id, j.company, j.title, j.url, j.posting - 'raw' AS posting,
       j.posting->'raw' AS raw, split_part(j.posting->>'key', ':', 1) AS kind, a.version, a.result
FROM jobs j
JOIN assessments a ON a.workspace_id=j.workspace_id AND a.version=j.current_version AND a.state='complete'
WHERE j.duplicate_of IS NULL AND jsonb_typeof(j.posting->'raw')='object'
  AND a.result->>'outcome' IN ('strong','plausible','needs_review','excluded')
  AND EXISTS (SELECT 1 FROM job_sources s WHERE s.workspace_id=j.workspace_id AND s.job_id=j.id AND s.on_board)
  AND (%(workspaces)s::uuid[] IS NULL OR j.workspace_id=ANY(%(workspaces)s::uuid[]))
ORDER BY j.workspace_id, j.id
"""

# Each posting's latest finished screening in the window, with the posting and settings saved as its input. The
# input holds no board payload, and the version hashes everything but the payload, so the job's payload is the
# screened one only while that version is still current.
SCREENED = """
SELECT DISTINCT ON (a.workspace_id, a.job_id)
       a.workspace_id::text AS workspace, a.input->'posting' AS posting,
       CASE WHEN a.version=j.current_version THEN j.posting->'raw' END AS raw,
       split_part(a.input#>>'{posting,key}', ':', 1) AS kind, a.result, a.input#>'{profile,criteria}' AS criteria,
       ARRAY(SELECT e.name FROM employer_exclusions e WHERE e.workspace_id=a.workspace_id) AS blocked
FROM assessments a
JOIN runs r ON r.workspace_id=a.workspace_id AND r.id=a.run_id
JOIN jobs j ON j.workspace_id=a.workspace_id AND j.id=a.job_id
WHERE a.state='complete' AND r.created_at >= %(since)s AND jsonb_typeof(j.posting->'raw')='object'
  AND j.duplicate_of IS NULL AND a.result->>'outcome' IN ('strong','plausible','needs_review','excluded')
ORDER BY a.workspace_id, a.job_id, r.created_at DESC, a.version DESC
"""


# Sample


def normalized(text):
    return " ".join((text or "").casefold().split())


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
                employer = normalized(row["company"])
                if employers[employer] < EMPLOYER_CAP:
                    employers[employer] += 1
                    chosen.append(row)
                    break
            if len(chosen) == size:
                break
    return chosen


def read_form(url):
    """The form in the incident set's shape, optional questions included, so application_facts scores it as it
    scores the incident set's forms."""
    form = read_application_form(url)
    if form.state != "read":
        return {"state": "unread", "cause": form.state, "url": form.url}
    return {"state": "read", "url": form.url, "questions": [
        {"text": question.label, "required": question.required, "options": question.options}
        for question in form.questions]}


def form_text(form):
    return "\n".join(f"{question['text']} ({'required' if question['required'] else 'optional'})"
                     + (f": {' | '.join(question['options'])}" if question["options"] else "")
                     for question in form.get("questions", ()))


def source_facts(row):
    """The board facts saved with the posting, read the way store.py reads them."""
    return row["posting"].get("source_facts") or structured_source_facts(row["kind"], row["raw"] or {})


def board_modes(row):
    """Posting-wide modes. A Workday mode scoped to the primary worksite says nothing about the other locations,
    so production ignores the board mode then (graph.remote_only_arrangement), and so does this."""
    workplace = source_facts(row).get("workplace", [])
    if any(item.get("scope") for item in workplace):
        return set()
    modes = {item["value"] for item in workplace if item.get("value")}
    return modes | ({row["posting"]["workplace"]} if row["posting"].get("workplace") else set())


def offered_modes(row):
    board = board_modes(row)
    location = row["result"].get("work_location") or {}
    return sorted(board | ({location["arrangement"]} if location.get("arrangement") else set()))


def remote_hiring_area(row):
    labels = [item["value"].get("label") or item["value"].get("country")
              for item in source_facts(row).get("applicant_locations", [])]
    if area := "; ".join(label for label in labels if label):
        return area
    return "; ".join(COUNTRIES["names"][code] for code in sorted(description_countries(description_location(row))))


def review_sheet(cases):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=(
        "case_id", "board_kind", "title", "url", "production_outcome", "production_location_evidence",
        "form_questions", "modes_offered", "remote_hiring_area", "authorization_country", "confirmed", "notes"))
    writer.writeheader()
    for case in cases[:REVIEW_ROWS]:
        result = case["production_result"]
        evidence = (result.get("work_location") or {}).get("evidence") or result.get("remote_evidence") or {}
        row = {
            "case_id": case["id"], "board_kind": case["board_kind"], "title": case["title"], "url": case["url"],
            "production_outcome": result["outcome"], "production_location_evidence": evidence.get("quote", ""),
            "form_questions": form_text(case["form"]) if case["form"]["state"] == "read" else case["form"]["cause"],
            "modes_offered": " | ".join(case["prefill"]["modes_offered"]),
            "remote_hiring_area": case["prefill"]["remote_hiring_area"],
            "authorization_country": case["prefill"]["authorization_country"], "confirmed": "", "notes": "",
        }
        # Posting and form text are untrusted. Keep formula-like cells as text in spreadsheet apps.
        writer.writerow({field: "'" + value if value and value.lstrip().startswith(("=", "+", "-", "@")) else value
                         for field, value in row.items()})
    return buffer.getvalue()


def build(conn, destination, *, workspaces, size, seed):
    destination = private_path(destination)
    sample_path, review_path = destination / "sample.json", destination / "review.csv"
    if sample_path.exists() or review_path.exists():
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
            "posting": row["posting"], "board_payload": row["raw"],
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
    Recorder.save(sample_path, {"version": SAMPLE_VERSION, "reader": FORM_READER, "seed": seed, "size": size,
                                "built_at": datetime.now(timezone.utc).isoformat(),
                                "summary": summary, "cases": cases}, replace=False)
    write_atomic(review_path, lambda file: file.write(review_sheet(cases)), replace=False)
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


def board_facts(row):
    """Board facts from the saved screening input. Only the language needs the board payload."""
    facts = source_facts(row)
    # Like graph.applicant_country_conflict, a hiring area is stated only when every row names a country.
    countries = [country_code(item["value"].get("country")) or country_code(item["value"].get("label"))
                 for item in facts.get("applicant_locations", []) if isinstance(item["value"], dict)]
    language = (row["raw"] or {}).get("language")
    return {
        "employer": bool((row["posting"].get("company") or "").strip()),
        "language": language.get("code") if isinstance(language, dict) else None,
        # version_posting saves posting_employment(raw) in the input.
        "employment_types": row["posting"].get("board_employment"),
        "pay": row["posting"].get("salary_cap") is not None,
        "work_options.mode": board_modes(row),
        "work_options.worksites": bool(facts.get("worksites")),
        "work_options.hiring_area": set(countries) if countries and all(countries) else set(),
    }


def board_exclusion(row, facts):
    """The criterion board fields alone would exclude on, under the posting's saved settings, or None."""
    criteria, employer = row["criteria"] or {}, normalized(row["posting"].get("company"))
    if employer and employer in {normalized(name) for name in row["blocked"]}:
        return "blocked_employers"
    excluded_languages = set(criteria.get("excluded_posting_languages") or ())
    if facts["language"] and facts["language"].split("-")[0] in excluded_languages:
        return "excluded_posting_languages"
    wanted_types = set(criteria.get("employment_types") or ())
    if facts["employment_types"] and wanted_types and not wanted_types & set(facts["employment_types"]["types"]):
        return "employment_types"
    posting = row["posting"]
    if quoted_pay_below_minimum(published_cap(posting, criteria.get("pay_currency")),
                               criteria.get("salary_minimum"), posting.get("salary")):
        return "salary_minimum"
    if facts["work_options.mode"] and not facts["work_options.mode"] & allowed_modes(criteria):
        return "work_arrangements"
    # Section 2.2: a stated hiring area must include the residence. Saved permissions count only for an area
    # implied by an authorization question, which board fields never state.
    residence = criteria.get("residence")
    if facts["work_options.hiring_area"] and residence and residence not in facts["work_options.hiring_area"]:
        return "residence"
    return None


def description_location(row):
    """The work location production read from a quote in the description, when it cited one."""
    location = row["result"].get("work_location") or {}
    quote = normalized((location.get("evidence") or {}).get("quote"))
    if location.get("arrangement") and quote and quote in normalized(row["posting"].get("description")):
        return location
    return {}


def description_countries(location):
    """Hiring countries from a grounded remote location, when every place is a country."""
    countries = [country_code(place) for place in location.get("places") or ()]
    return set(countries) if location.get("arrangement") == "remote" and countries and all(countries) else set()


def form_stage(result):
    """Whether production cited the application form for its exclusion."""
    urls = {item.get("source_url") or "" for item in result.get("evidence") or [] if isinstance(item, dict)}
    # The form reader's URLs: Ashby .../application, Lever .../apply, Greenhouse ...?questions=true.
    return any(url.endswith(("/application", "/apply", "questions=true")) for url in urls)


FIT_CRITERIA = {"skills", "avoid_required_duties", "missing_skills", "qualifications"}


def funnel_stage(result, board):
    """The earliest funnel stage that could end this posting: the proposed board rule for every posting, whatever
    production decided, then the stage of what production found."""
    if board:
        return "board"
    if result["outcome"] != "excluded":
        return "published"
    criterion = production_criterion(result)
    if criterion in FIT_CRITERIA or criterion == "unattributed":
        return "fit"
    if form_stage(result):
        return "application"
    if criterion == "employer_locations":
        return "research"
    return "description"


def dollars(result):
    # Every screening model call is OPENAI_MODEL; the recorded tokens are those calls whatever screening_model
    # names. Jev's own cost is not priced. Cached input is not recorded, so all input is full rate.
    rates = OPENAI_TOKEN_RATES[OPENAI_MODEL.split(":")[-1]]
    return (Decimal(result.get("input_tokens") or 0) * rates[0]
            + Decimal(result.get("output_tokens") or 0) * rates[3]) / 1_000_000


def share(count, total):
    return f"{count / total:.1%} ({count:,}/{total:,})" if total else "n/a"


def percent(count, total):
    return f"{count / total:.0%}" if total else "n/a"


def measure(rows):
    totals = Counter()
    excluded_by = Counter()
    unknown_location = Counter()
    supply, contradictions, board_mode_exclusions = defaultdict(Counter), Counter(), Counter()
    newly_excluded = Counter()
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
        supply[kind]["payload"] += row["raw"] is not None
        for field, value in facts.items():
            supply[kind][field] += bool(value)
        modes, hiring_area = facts["work_options.mode"], facts["work_options.hiring_area"]
        location = description_location(row) if modes or hiring_area else {}
        mode = location.get("arrangement")
        if modes and mode:
            contradictions[(kind, "mode", "compared")] += 1
            contradictions[(kind, "mode", "contradicted")] += mode not in modes
        if hiring_area and (countries := description_countries(location)):
            contradictions[(kind, "hiring_area", "compared")] += 1
            contradictions[(kind, "hiring_area", "contradicted")] += not countries & hiring_area
        if modes and not modes & (saved_modes := allowed_modes(row["criteria"] or {})):
            # Production ends many of these before it reads the description, so only postings with a cited
            # description location can show a contradiction.
            board_mode_exclusions["board_excludes"] += 1
            board_mode_exclusions["compared"] += mode is not None
            contradicted = mode in saved_modes
            board_mode_exclusions["description_allows"] += contradicted
            board_mode_exclusions["description_allows_kept"] += contradicted and not excluded
        board = board_exclusion(row, facts)
        stages[funnel_stage(result, board)] += 1
        if board and not excluded:
            newly_excluded[board] += 1
        readers["reader"] += application_target(row["posting"].get("application_url") or row["posting"]["url"]) is not None
        bucket = cost["excluded" if excluded else "kept"]
        bucket["postings"] += 1
        bucket["calls"] += result.get("model_calls") or 0
        bucket["input"] += result.get("input_tokens") or 0
        bucket["output"] += result.get("output_tokens") or 0
        bucket["usd"] += dollars(result)
    return {"totals": totals, "excluded_by": excluded_by, "unknown_location": unknown_location, "supply": supply,
            "contradictions": contradictions, "board_mode_exclusions": board_mode_exclusions,
            "newly_excluded": newly_excluded, "stages": stages,
            "readers": readers, "cost": cost}


# shortcut: a keyword proxy for forms that ask a location question, until block 7 reads form facts in screening.
LOCATION_QUESTION = re.compile(r"authori[sz]|sponsor|visa|citizen|resid|relocat", re.IGNORECASE)


def form_reads(sample):
    """Form reads per board kind. On the same postings, whether the form asks a location question and whether the
    description states a location production cited."""
    reads = defaultdict(Counter)
    for case in sample["cases"]:
        form = case["form"]
        if form.get("cause") == "no_reader":
            continue
        counts = reads[case["board_kind"]]
        counts[form.get("cause", "read")] += 1
        if form["state"] != "read":
            continue
        asks = bool(LOCATION_QUESTION.search(form_text(form)))
        described = bool(description_location({"result": case["production_result"], "posting": case["posting"]}))
        counts["asks_location"] += asks
        counts["asks_location_kept"] += asks and case["production_result"]["outcome"] != "excluded"
        counts["both" if asks and described else "form_only" if asks else "description_only" if described
               else "neither"] += 1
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
              "Read from each screening's saved input. `language` is only in the board payload, which is the "
              "screened one while the job holds that version, so its share counts postings with that payload.", "",
              "| Board kind | Postings | With payload | " + " | ".join(f"`{field}`" for field in FIELDS) + " |",
              "|---|---|---|" + "---|" * len(FIELDS)]
    for kind, counts in sorted(data["supply"].items(), key=lambda item: -item[1]["postings"]):
        cells = " | ".join(
            percent(counts[field], counts["payload" if field == "language" else "postings"]) for field in FIELDS)
        lines.append(f"| {kind} | {counts['postings']:,} | {counts['payload']:,} | {cells} |")
    contradictions, exclusions, newly = data["contradictions"], data["board_mode_exclusions"], data["newly_excluded"]
    board_excludes, compared, allows = (exclusions[key] for key in ("board_excludes", "compared", "description_allows"))
    lines += ["", "**Board fact contradicted by a description quote production cited, where both exist**", "",
              "| Board kind | `work_options.mode` | `work_options.hiring_area` |", "|---|---|---|"]
    for kind in sorted({key[0] for key in contradictions}) + [None]:
        cells = [share(sum(n for (k, f, c), n in contradictions.items() if f == field and c == "contradicted"
                           and kind in (None, k)),
                       sum(n for (k, f, c), n in contradictions.items() if f == field and c == "compared"
                           and kind in (None, k)))
                 for field in ("mode", "hiring_area")]
        lines.append(f"| {kind or 'all'} | {cells[0]} | {cells[1]} |")
    lines += ["", "Employer, language, employment type and pay have no cited description quote to compare with.", "",
              f"A board mode would exclude {board_excludes:,} postings. {share(compared, board_excludes)} have a "
              f"location citation from the description. Where both exist, the description offers a saved mode in "
              f"{share(allows, compared)}. Over every "
              f"board-mode exclusion that is {share(allows, board_excludes)}, an observed lower bound. Production kept "
              f"{exclusions['description_allows_kept']:,} of the contradicted postings visible.", "",
              f"The board rule would exclude {share(sum(newly.values()), totals['visible'])} of the postings "
              "production kept visible"
              + "".join(f"; {criterion} {count:,}" for criterion, count in newly.most_common()) + ".", "",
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
                     "Questions include optional ones. The last four columns split the read forms by whether the "
                     "form asks about authorization, sponsorship, citizenship, residence, or relocation, and whether "
                     "the same posting's description states a location production cited.", "",
                     "| Board kind | Read | Read failed | Asks a location question | Of those, kept visible | "
                     "Form only | Description only | Both | Neither |",
                     "|---|---|---|---|---|---|---|---|---|"]
        for kind, counts in sorted(form_reads(sample).items()):
            sections.append(f"| {kind} | {counts['read']} | {counts['read_failed']} | {counts['asks_location']} | "
                            f"{counts['asks_location_kept']} | {counts['form_only']} | {counts['description_only']} | "
                            f"{counts['both']} | {counts['neither']} |")
        sections.append("")
    return {"postings": len(rows), "workspaces": len(by_workspace), "large_workspaces": len(large),
            "markdown": "\n".join(sections)}


def write_report(markdown, *, since, sample=None):
    """Replace the measured section of results/5b.md and keep the written analysis above it."""
    analysis = REPORT.read_text(encoding="utf-8").split(MEASURED, 1)[0] if REPORT.exists() else "# 5b. Cases and funnel data\n\n"
    build = f" --build {sample}" if sample else ""
    REPORT.write_text(f"{analysis}{MEASURED}\n\nGenerated by `python -m rolewatch.evals.posting_facts_sample --report "
                      f"--since {since.isoformat()}{build}`. Each posting counts once, with its latest finished screening "
                      f"from a run on or after {since.isoformat()}.\n\n{markdown}", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the private posting-facts sample or the 5b funnel report.")
    parser.add_argument("--build", type=Path, metavar="DIR", help="Sample directory under data/evals/.")
    parser.add_argument("--report", action="store_true", help="Rewrite the measured section of results/5b.md. With --build, add the sample's form reads.")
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
                if sample and sample["version"] != SAMPLE_VERSION:
                    parser.error(f"{sample_path} holds {sample['version']}. Build a {SAMPLE_VERSION} sample in a new "
                                 f"directory.")
                since = datetime.combine(args.since, time(), timezone.utc)
                measured = report(conn, since=since, sample=sample)
                write_report(measured["markdown"], since=args.since, sample=sample and args.build)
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
