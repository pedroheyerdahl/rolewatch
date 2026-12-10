"""Estimate how much of every posted job the shared index holds, from independent reference samples.

The scoring lives in rolewatch.index_coverage, which the worker runs after every crawl. This target builds a sample by
hand and scores it the same way, and `--gate` prints whether the latest stored scorecard meets the bar."""
import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, UTC
from decimal import Decimal, InvalidOperation
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from ... import index_harvest, store
from ...boards import ats_lead, career, jsonld
from ...index_coverage import (AUDIT_ENGINES, UNKNOWN, audit_engines, audit_references, gate, lookup_all, reference,
                               scorecard, scored, user_finds_references)
from ...paid_usage import provider_observer
from ..recordings import PRIVATE_EVALS, CaseCalls, CaseStopped, Recorder, locked_directory, private_path, write_json
from ..scorecard import completed

HAS_IMPACT_GATE = False
SAMPLES = ("user_finds", "licensed", "audit")
LICENSED_DAYS = 7
LICENSED_ROOT = PRIVATE_EVALS / "licensed"
# Sample build notes the scorecard reports beside recall, and how many unscored hosts its Markdown lists.
SAMPLE_NOTES = ("unmeasured_countries", "unscored_links")
UNSCORED_SHOWN = 15
# Employers' own careers hosts, checked by hand, for employers whose licensed records name a division or clinic and
# carry another company domain. Add one only after opening the site and confirming the employer runs it.
EMPLOYER_CAREERS_HOSTS = ("recrutement.lapostegroupe.com", "jobs.hirslanden.ch")
# Where a sample keeps which employer links its pages showed to be one posting, so a rebuild fetches each page once.
POSTING_CHECKS = Path("checked") / "postings.json"
PAGE_CHECK_WORKERS = 16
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
        # What the sample could not score reaches the scorecard as one notes case, so the report names it.
        if notes := {key: data[key] for key in SAMPLE_NOTES if data.get(key)}:
            yield {"id": f"{data['sample']}:notes", "group": f"notes:{data['sample']}", "split": "test",
                   "input": {"sample": data["sample"], "notes": notes}, "expected": {}, "steps": (), "providers": ()}


def run(case):
    ref = case["input"]
    if "notes" in ref:
        return {"notes": ref["notes"]}
    with store.db(control=True) as conn:
        found = lookup_all(conn, [ref])[0]
    if not found["found"]:
        write_miss(ref)
    return found


def score(case, output):
    if "notes" in case["input"]:
        return {**output, "sample": case["input"]["sample"]}
    return scored(case["input"], output)


def summary(rows):
    valid = [row for row in rows if completed(row)]
    with store.db(control=True) as conn:
        card = scorecard(conn, valid)
    references = [row for row in valid if "notes" not in row]
    return {"primary_errors": sum(not row["found"] for row in references), "secondary_errors": 0,
            "primary_denominator": len(references), "secondary_denominator": 0, **card}


def markdown_details(report, _amount, _whole):
    quality = report["quality"]
    lines = ["", f"Recall {quality['recall']['found']}/{quality['recall']['references']}", "",
             "| Breakdown | Value | Found | References | Recall |", "| --- | --- | ---: | ---: | ---: |"]
    for field, groups in quality["recall_by"].items():
        for value, cell in groups.items():
            recall = "unmeasured" if cell["recall"] is None else f"{cell['recall']:.1%}"
            if cell.get("unmeasured"):
                recall += " (" + ", ".join(f"{sample} unmeasured: {n} records"
                                          for sample, n in cell["unmeasured"].items()) + ")"
            lines.append(f"| {field} | {value} | {cell['found']} | {cell['references']} | {recall} |")
    for sample, hosts in quality.get("unscored_links", {}).items():
        lines.extend(["", f"Unscored {sample} links: {sum(hosts.values())} (recall covers ATS requisitions and open "
                      "employer pages with JobPosting markup only; these are other links)", "",
                      "| Host | Records |", "| --- | ---: |"])
        lines.extend(f"| {host} | {count} |" for host, count in list(hosts.items())[:UNSCORED_SHOWN])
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


def _host_on(host, domains):
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def _host(url):
    """A link's host, or "" for a link too malformed to parse (vendor data)."""
    try:
        return (urlsplit(url).hostname or "").casefold().removeprefix("www.")
    except ValueError:
        return ""


def _requisition(url):
    return bool((lead := ats_lead(url)) and lead[1])


def _employer_link(url, employer_domain):
    """Whether a link is on the employer's own site: an ATS, the employer's domain, or a careers host in
    EMPLOYER_CAREERS_HOSTS. Anything else (a job board, a government job bank, a recruiter) reposts the opening."""
    if not (host := _host(url)):
        return False
    domain = [employer_domain.casefold().removeprefix("www.")] if employer_domain else []
    return bool(ats_lead(url)) or _host_on(host, [*index_harvest.harvest_domains(), *EMPLOYER_CAREERS_HOSTS, *domain])


def _page_posting(url):
    """The page's one schema.org JobPosting, kept as its deadline ({"validThrough": ...}), or False when the page
    carries none, several, or is gone (404/410). An unreachable page raises OSError (or ValueError for a link urllib
    can't send), so the caller can leave it unscored. A page without the markup is not read any other way, so the
    licensed sample measures ATS postings and structured-data postings only."""
    postings = career.page_job_postings(url) or []
    return len(postings) == 1 and {"validThrough": postings[0].get("validThrough")}


def _posting_checks(urls, root):
    """{url: posting deadline or False} for employer links without an ATS requisition, from the sample's cache,
    fetching each unchecked page once. A page that could not be read is left out, and is not cached, so the next
    build retries it. The deadline is cached rather than an open/closed answer, so a later build sees it pass."""
    path = root / POSTING_CHECKS
    checks = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    unchecked = sorted(set(urls) - checks.keys())

    def check(url):
        try:
            return url, _page_posting(url)
        except (OSError, ValueError):
            return url, None

    with ThreadPoolExecutor(PAGE_CHECK_WORKERS) as pool:
        fetched = {url: named for url, named in pool.map(check, unchecked) if named is not None}
    if fetched:
        checks |= fetched
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, dict(sorted(checks.items())))
    return checks


def licensed_references(root=LICENSED_ROOT):
    """Open TheirStack records first seen within LICENSED_DAYS of the newest one, that link to the employer's posting:
    an ATS requisition, or a page on the employer's site that carries one schema.org JobPosting whose validThrough
    has not passed (the index's own expiry rule).

    Other links (job boards, careers home pages, signup pages, expired, gone or unreachable pages, and employer pages
    without JobPosting markup) are not scored; the notes count them by host, so a large unscored host is visible. A country with
    open records but no reference is unmeasured, not covered: buy a sample for that country (idx-2b)."""
    jobs = []
    for path in sorted(root.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        jobs.extend(data["data"] if isinstance(data, dict) else data)
    if not jobs:
        raise ValueError(f"Place the licensed sample's JSON pages under {root}.")
    seen = [datetime.fromisoformat(job["discovered_at"]) for job in jobs]
    cutoff = max(seen) - timedelta(days=LICENSED_DAYS)
    rows = []
    for job, discovered in zip(jobs, seen):
        if discovered < cutoff or job.get("closed_at") or not job.get("company") or not job.get("job_title"):
            continue
        url = job.get("final_url") or job.get("url") or ""
        domain = job.get("company_domain") or (job.get("company_object") or {}).get("domain")
        rows.append((job, url, _employer_link(url, domain)))
    checks = _posting_checks([url for _, url, own in rows if own and not _requisition(url)], root)
    references, unscored, records = {}, Counter(), Counter()
    for job, url, own in rows:
        country = job.get("country_code") or UNKNOWN
        records[country] += 1
        posting = checks.get(url)
        if not (own and (_requisition(url) or (posting and not jsonld.expired(posting)))):
            unscored[_host(url) or "no link"] += 1
            continue
        references.setdefault(url, reference("licensed", url, job["company"], job["job_title"],
                                             job.get("location") or "", country=country))
    covered = Counter(ref["country"] for ref in references.values())
    return list(references.values()), {
        "unscored_links": dict(unscored.most_common()),
        "references_by_country": dict(sorted(covered.items())),
        "unmeasured_countries": {country: count for country, count in sorted(records.items()) if not covered[country]}}


def build(sample):
    """Return the sample's references and build notes."""
    if sample == "user_finds":
        with store.db(control=True) as conn:
            return user_finds_references(conn), {}
    if sample == "licensed":
        return licensed_references()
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
        write_json(destination / "cases.json", {"sample": sample, "built_at": datetime.now(UTC).isoformat(),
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
