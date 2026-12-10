"""Estimate how much of every posted job the shared index holds, from independent reference samples.

The scoring lives in rolewatch.index_coverage, which the worker runs after every crawl. This target builds a sample by
hand and scores it the same way, and `--gate` prints whether the latest stored scorecard meets the bar."""
import argparse
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import partial
from pathlib import Path

from ... import store
from ...index_coverage import (AUDIT_ENGINES, audit_engines, audit_references, gate, lookup_all, reference, scorecard,
                               scored, user_finds_references)


from ...paid_usage import provider_observer
from ..recordings import PRIVATE_EVALS, CaseCalls, CaseStopped, Recorder, locked_directory, private_path, write_json
from ..scorecard import completed

HAS_IMPACT_GATE = False
SAMPLES = ("user_finds", "licensed", "audit")
LICENSED_DAYS = 7
LICENSED_ROOT = PRIVATE_EVALS / "licensed"
MISSES_ROOT = PRIVATE_EVALS / "index-misses"
AUDIT_MAX_USD = Decimal("25")


def write_miss(ref):
    path = MISSES_ROOT / ref["sample"] / f"{store.digest(ref['url'])[:24]}.json"
    write_json(path, {key: ref[key] for key in ("employer", "url", "title", "location", "country", "family",
                                                     "sample", "source_kind")})


def cases(args):
    if args.dataset is None:
        raise ValueError("index_coverage requires --dataset: a cases.json or a directory of sample directories.")
    paths = [args.dataset] if args.dataset.is_file() else sorted(args.dataset.glob("*/cases.json"))
    if not paths:
        raise ValueError(f"No cases.json under {args.dataset}.")
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        for ref in data["references"]:
            if ref["sample"] not in SAMPLES:
                raise ValueError(f"Unknown sample {ref['sample']!r} in {path}.")
            yield {"id": f"{ref['sample']}:{store.digest(ref['url'])[:16]}", "group": ref["employer"].casefold(),
                   "split": "test", "input": ref, "expected": {}, "steps": (), "providers": ()}


def run(case):
    ref = case["input"]
    with store.db(control=True) as conn:
        found = lookup_all(conn, [ref])[0]
    if not found["found"]:
        write_miss(ref)
    return found


def score(case, output):
    return scored(case["input"], output)


def summary(rows):
    valid = [row for row in rows if completed(row)]
    with store.db(control=True) as conn:
        card = scorecard(conn, valid)
    return {"primary_errors": sum(not row["found"] for row in valid), "secondary_errors": 0,
            "primary_denominator": len(valid), "secondary_denominator": 0, **card}


def markdown_details(report, _amount, _whole):
    quality = report["quality"]
    lines = ["", f"Recall {quality['recall']['found']}/{quality['recall']['references']}", "",
             "| Breakdown | Value | Found | References | Recall |", "| --- | --- | ---: | ---: | ---: |"]
    for field, groups in quality["recall_by"].items():
        for value, cell in groups.items():
            lines.append(f"| {field} | {value} | {cell['found']} | {cell['references']} | {cell['recall']:.1%} |")
    paths = quality["workday_paths"]
    lines.extend(["", f"Workday by read path, of {paths['references']} references", "",
                  "| Path | Found | Recall |", "| --- | ---: | ---: |"])
    lines.extend(f"| {name} | {cell['found']} | {cell['recall']:.1%} |" for name, cell in paths.items()
                 if name != "references" and cell["recall"] is not None)
    lines.extend(["", "| Country | Family | Samples | Overlap | Estimated total | Index share |",
                  "| --- | --- | --- | ---: | ---: | ---: |"])
    for cell in quality["capture_recapture"]:
        lines.append(f"| {cell['country']} | {cell['family'] or 'all'} | {' × '.join(cell['samples'])} | "
                     f"{cell['overlap']} | {cell['estimated_total']:,.0f} | {cell['index_share']:.1%} |")
    lines.extend(["", "| Source kind | Openings | Median hours | p90 hours |", "| --- | ---: | ---: | ---: |"])
    for kind, cell in quality["freshness"].items():
        lines.append(f"| {kind} | {cell['openings']} | {cell['median_hours']:.1f} | {cell['p90_hours']:.1f} |")
    return lines


def licensed_references(root=LICENSED_ROOT):
    """TheirStack job records first seen within LICENSED_DAYS of the newest record in the purchase."""
    jobs = []
    for path in sorted(root.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        jobs.extend(data["data"] if isinstance(data, dict) else data)
    if not jobs:
        raise ValueError(f"Place the licensed sample's JSON pages under {root}.")
    seen = [datetime.fromisoformat(job["discovered_at"]) for job in jobs]
    cutoff = max(seen) - timedelta(days=LICENSED_DAYS)
    references = {}
    for job, discovered in zip(jobs, seen):
        url = job.get("final_url") or job.get("url")
        if discovered < cutoff or not url or not job.get("company") or not job.get("job_title"):
            continue
        references.setdefault(url, reference("licensed", url, job["company"], job["job_title"],
                                             job.get("location") or "", country=job.get("country_code")))
    return list(references.values())


def build(sample):
    """Return the sample's references and build notes."""
    if sample == "user_finds":
        with store.db(control=True) as conn:
            return user_finds_references(conn), {}
    if sample == "licensed":
        return licensed_references(), {}
    if not (engines := audit_engines()):
        raise ValueError("Set SERPAPI_API_KEY, or ADZUNA_APP_ID and ADZUNA_APP_KEY.")
    return audit_references(engines)


def write_sample(sample, destination, cache, *, max_usd, max_calls=None):
    destination, cache = private_path(destination), private_path(cache)
    if destination.is_relative_to(cache) or cache.is_relative_to(destination):
        raise ValueError("Keep the reply cache outside the sample directory.")
    recorder = Recorder("cache", cache, max_usd=max_usd, max_calls=max_calls, private=True)
    calls = CaseCalls(f"index_coverage:{sample}")
    with locked_directory(destination):
        if any(destination.iterdir()):
            raise ValueError("The destination already exists and is not empty. Use a new sample path.")
        with recorder.capture(tuple(AUDIT_ENGINES)):
            token = provider_observer.set(partial(recorder.observe, calls))
            try:
                references, notes = build(sample)
            finally:
                provider_observer.reset(token)
        # Publish inside the locked directory. The atomic write never leaves a partial cases.json.
        write_json(destination / "cases.json", {"sample": sample, "built_at": datetime.now(timezone.utc).isoformat(),
                                                "references": references, **notes}, rows=True)
    return {"sample": sample, "references": len(references), "provider_calls": len(calls.calls),
            "spent_usd": float(recorder.spent + recorder.unreported), **notes}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build one index coverage sample under data/evals/, or check the gate.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--build", nargs=2, metavar=("SAMPLE", "DIR"))
    mode.add_argument("--gate", action="store_true", help="Print whether the latest coverage scorecard meets the bar.")
    parser.add_argument("--cache", type=Path, default=PRIVATE_EVALS / "index-coverage-cache", metavar="DIR")
    parser.add_argument("--max-usd", default=str(AUDIT_MAX_USD))
    parser.add_argument("--max-calls", type=int)
    args = parser.parse_args(argv)
    if args.gate:
        with store.db(control=True) as conn:
            print(json.dumps(gate(conn), indent=2))
        return
    sample, destination = args.build
    if sample not in SAMPLES:
        parser.error(f"Choose a sample from {', '.join(SAMPLES)}.")
    try:
        max_usd = Decimal(args.max_usd)
    except InvalidOperation:
        parser.error("--max-usd must be a dollar amount.")
    if not max_usd.is_finite() or not 0 <= max_usd <= AUDIT_MAX_USD:
        parser.error(f"--max-usd must be between 0 and {AUDIT_MAX_USD}.")
    try:
        print(json.dumps(write_sample(sample, Path(destination), args.cache, max_usd=max_usd,
                                      max_calls=args.max_calls), indent=2))
    except (OSError, ValueError, CaseStopped) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
