"""Score the facts the description step reads, per fact, with agreement across repeated runs.

The incident set states the expected description claims for the fields each case lists. The private fact
sample from block 5b has confirmed references for three fields only: the modes offered, the remote option's
hiring area, and the authorization country.
"""
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

from ... import description_facts
from ...posting_facts import merge
from ..posting_facts_sample import SAMPLE_VERSION
from ..scorecard import completed
from .profile_panel import case_input, read_panel, text_key

STEP = description_facts.STEP
STEPS = (description_facts.LOCATION_STEP, STEP)
DEFAULT_DATASET = "tests/fixtures/posting_facts_eval.json"
GROUP_FIELDS = {name: group.fields for name, group in description_facts.GROUPS.items()}
FIELDS = tuple(field for fields in GROUP_FIELDS.values() for field in fields)
STATEMENTS = {"mandatory_duties", "required_skills", "preferred_skills", "primary_work"}
SAMPLE_FIELDS = ("modes", "remote_hiring_area", "authorization_country")
SAMPLE_GROUPS = {"work_options": ("modes", "remote_hiring_area"), "application_requirements": ("authorization_country",)}
AUTHORIZATION_KINDS = {"work_authorization", "citizenship", "sponsorship_declined"}
CONFIRMED = {"yes", "y", "x", "true", "1", "confirmed"}


def configure(args, recorded):
    """Refuse repeats over a shared reply cache, which serves every run of a case the same reply."""
    shared = args.mode == "cache" or recorded.get("shared_replies", recorded.get("mode") == "cache")
    if args.repeat > 1 and shared:
        raise ValueError("Run agreement needs one reply per run. Repeat with --record or a live run, not a reply cache.")


def cases(args):
    path = Path(args.dataset) if args.dataset else None
    if path is not None and path.is_dir():
        yield from sample_cases(args, path)
        return
    data, panel = read_panel(args, DEFAULT_DATASET)
    for row in data["cases"]:
        posting = row["posting"]
        expected = {field: [claim["value"] for claim in fact.get("claims", []) if claim["source"] == "description"]
                    for field, fact in row["expected_facts"].items() if field in FIELDS}
        quotes = {field: [claim["quote"] for claim in fact.get("claims", []) if claim["source"] == "description"]
                  for field, fact in row["expected_facts"].items() if field in STATEMENTS}
        # A panel can limit the read to the steps it labels, such as the location read alone.
        case = case_input(row, panel, tuple(data.get("steps", STEPS)),
                          {"title": posting["title"], "description": posting["description"]},
                          {"facts": expected, "quotes": quotes})
        # A panel built from production text is private, so the runner keeps its reports and recordings under data/evals/.
        yield case | {"private": True} if data.get("private") else case


def places(text):
    """A review cell read the way the step's places are, so a reference and a claim compare alike."""
    text = text.strip()
    if not text:
        return None
    if text.casefold() == "anywhere":
        return "anywhere"
    parts = [part for part in text.replace(";", ",").split(",") if part.strip()]
    if not (codes := description_facts.place_countries(parts)):
        raise ValueError(f"Use country or region names or codes in the review sheet: {text!r}")
    return sorted(codes)


def sample_cases(args, directory):
    """Confirmed review rows of the private fact sample. Unconfirmed rows are not references."""
    if args.workspace is not None or args.current_brief:
        raise ValueError("The fact sample is frozen. Omit --workspace and --current-brief.")
    sample = json.loads((directory / "sample.json").read_text(encoding="utf-8"))
    if sample.get("version") != SAMPLE_VERSION:
        raise ValueError(f"{directory} holds {sample.get('version')}. Build a {SAMPLE_VERSION} sample.")
    postings = {case["id"]: case for case in sample["cases"]}
    with (directory / "review.csv").open(encoding="utf-8", newline="") as file:
        rows = [row for row in csv.DictReader(file) if row["confirmed"].strip().casefold() in CONFIRMED]
    for row in rows:
        case = postings[row["case_id"]]
        expected = {
            "modes": sorted({mode.strip() for mode in row["modes_offered"].split("|") if mode.strip()}),
            "remote_hiring_area": places(row["remote_hiring_area"]),
            "authorization_country": places(row["authorization_country"]),
        }
        yield {"id": case["id"], "group": text_key(case["employer"]), "split": "sample", "traffic": True,
               "workspace": case["workspace"], "input": {"title": case["title"],
                                                        "description": case["posting"]["description"]},
               "expected": {"sample": expected}, "steps": STEPS, "providers": ("openai",)}


def run(case):
    reads = [description_facts.read(case["input"], step) for step in case["steps"]]
    return merge(*(facts for facts, _ in reads)), sum((dropped for _, dropped in reads), Counter())


def key(field, value):
    """A comparable form of one claim value, from the fixture or from the step's output."""
    if field == "work_options":
        area = value["hiring_area"]
        value = {"mode": value["mode"], "hiring_area": area if area in (None, "anywhere") else sorted(area),
                 "located_utc_range": [float(hour) for hour in value["located_utc_range"]]
                 if value["located_utc_range"] else None}
    elif field == "pay":
        value = {name: float(value[name]) if value[name] is not None else None for name in ("minimum", "maximum")} | {
            "currency": value["currency"], "period": value["period"],
            "market": sorted(value["market"]) if value["market"] is not None else None}
    elif field == "required_languages":
        return text_key(value["text"])
    return json.dumps(value, sort_keys=True)


def produced(facts):
    return {field: [claim.model_dump(mode="json") for claim in getattr(facts, field).claims] for field in FIELDS}


def overlaps(first, second):
    first, second = text_key(first), text_key(second)
    return first in second or second in first


def field_errors(field, references, quotes, claims):
    """Missed and wrong facts for one field. Statements are matched by quote, other facts by value."""
    if field in STATEMENTS:
        missed = sum(not any(overlaps(quote, claim["quote"]) for claim in claims) for quote in quotes)
        # The reference lists the deciding statements, so only a statement where it states none is wrong.
        return missed, 0 if references else len(claims)
    wanted = {key(field, value) for value in references}
    got = {key(field, claim["value"]) for claim in claims}
    return len(wanted - got), len(got - wanted)


def sample_facts(facts):
    remote = [claim.value.hiring_area for claim in facts.work_options.claims if claim.value.mode == "remote"]
    stated = [area for area in remote if area is not None]
    countries = sorted({claim.value.country for claim in facts.application_requirements.claims
                        if claim.value.kind in AUTHORIZATION_KINDS and claim.value.country})
    return {"modes": sorted({claim.value.mode for claim in facts.work_options.claims}),
            "remote_hiring_area": "anywhere" if "anywhere" in stated
            else sorted({code for area in stated for code in area}) or None,
            "authorization_country": countries or None}


def score_sample(expected, facts):
    found = sample_facts(facts)
    missed = {"modes": len(set(expected["modes"]) - set(found["modes"])),
              **{name: int(expected[name] is not None and found[name] is None) for name in SAMPLE_FIELDS[1:]}}
    wrong = {"modes": len(set(found["modes"]) - set(expected["modes"])),
             **{name: int(found[name] is not None and found[name] != expected[name]) for name in SAMPLE_FIELDS[1:]}}
    references = {"modes": len(expected["modes"]),
                  **{name: int(expected[name] is not None) for name in SAMPLE_FIELDS[1:]}}
    return found, missed, wrong, references


def score(case, output):
    facts, dropped = output
    claims = produced(facts)
    if "sample" in case["expected"]:
        found, missed, wrong, references = score_sample(case["expected"]["sample"], facts)
    else:
        expected = case["expected"]
        missed, wrong, references = {}, {}, {}
        for field, values in expected["facts"].items():
            quotes = expected["quotes"].get(field, [])
            missed[field], wrong[field] = field_errors(field, values, quotes, claims[field])
            references[field] = len(quotes) if field in STATEMENTS else len(values)
        found = {field: sorted(text_key(claim["quote"]) if field in STATEMENTS else str(key(field, claim["value"]))
                               for claim in items) for field, items in claims.items()}
    failed = {check: total for check, counts in (("missed_fact", missed), ("wrong_fact", wrong))
              if (total := sum(counts.values()))}
    return {"facts": found, "references": references, "missed": missed, "wrong": wrong,
            "dropped_quotes": dict(dropped), "failed_checks": failed}


def agreement(rows):
    """Share of cases whose repeated runs returned the same facts, per group. Needs --repeat 3."""
    runs = defaultdict(list)
    for row in rows:
        if completed(row):
            runs[row["id"].partition("#")[0]].append(row["facts"])
    repeated = {case: facts for case, facts in runs.items() if len(facts) > 1}
    if not repeated:
        return {}
    groups = SAMPLE_GROUPS if any("modes" in facts[0] for facts in repeated.values()) else GROUP_FIELDS
    result = {}
    for group, fields in groups.items():
        differing = sorted(case for case, facts in repeated.items()
                           if any(run.get(field) != facts[0].get(field) for run in facts for field in fields))
        result[group] = {"cases": len(repeated), "agreeing": len(repeated) - len(differing),
                         "share": (len(repeated) - len(differing)) / len(repeated), "differing": differing}
    return result


def summary(rows):
    done = [row for row in rows if completed(row)]
    totals = {name: Counter() for name in ("missed", "wrong", "references", "dropped_quotes")}
    for row in done:
        for name, counter in totals.items():
            counter.update(row[name])
    fields = sorted(set().union(*totals.values()))
    tokens = {field: sum(row["usage"][field] or 0 for row in done) / len(done) if done else None
              for field in ("input_tokens", "output_tokens")}
    missed, wrong = sum(totals["missed"].values()), sum(totals["wrong"].values())
    return {"by_field": {field: {name: totals[name][field] for name in totals} for field in fields},
            "agreement": agreement(rows), "tokens_per_posting": tokens,
            "cases_with_wrong_fact": [row["id"] for row in done if sum(row["wrong"].values())],
            "cases_with_missed_fact": [row["id"] for row in done if sum(row["missed"].values())],
            "dropped_quotes": sum(totals["dropped_quotes"].values()),
            "primary_errors": wrong, "primary_denominator": sum(totals["references"].values()),
            "secondary_errors": missed, "secondary_denominator": sum(totals["references"].values())}


def markdown_details(report, amount, whole):
    quality = report["quality"]
    lines = ["", "| Fact | References | Missed | Wrong | Quotes dropped |", "| --- | ---: | ---: | ---: | ---: |"]
    for field, counts in quality["by_field"].items():
        lines.append(f"| `{field}` | {counts['references']} | {counts['missed']} | {counts['wrong']} | "
                     f"{counts['dropped_quotes']} |")
    if quality["agreement"]:
        lines.extend(["", "| Group | Cases | Agreeing | Share | Differing cases |", "| --- | ---: | ---: | ---: | --- |"])
        for group, stats in quality["agreement"].items():
            lines.append(f"| `{group}` | {stats['cases']} | {stats['agreeing']} | {stats['share']:.0%} | "
                         f"{', '.join(f'`{case}`' for case in stats['differing']) or '—'} |")
    tokens = quality["tokens_per_posting"]
    lines.extend(["", f"Tokens per posting: {whole(tokens['input_tokens'])} in, {whole(tokens['output_tokens'])} out · "
                  f"cost per posting {amount(report['cost']['usd_per_item'])}"])
    return lines
