"""Estimate how much of every posted job the shared index holds, from independent reference samples."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from collections import Counter, defaultdict
from datetime import datetime, timedelta, UTC
from decimal import Decimal, InvalidOperation
from functools import partial
from itertools import combinations
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

from ... import index_harvest, index_store, job_search_apis, store
from ...boards import ats_lead, career, jsonld
from ...config import INDEX_WORKSPACE_ID, provider_call_limit
from ...countries import COUNTRIES, country_code
from ...paid_usage import PaidUsageLimit, provider_observer
from ..recordings import PRIVATE_EVALS, CaseCalls, CaseStopped, Recorder, locked_directory, private_path, write_json
from ..scorecard import completed

HAS_IMPACT_GATE = False
SAMPLES = ("user_finds", "licensed", "audit")
UNKNOWN = "unknown"
USER_FINDS_DAYS = 30
# Until then, a board per-user search found joined the index only as source discovery or a migration caught up, often
# a day after the find. Since then a verified find registers its board at once. A find from before then whose board
# the index registered after it could not be in the index, so it does not count. Such finds leave the 30 days by
# 2027-01-09, and this rule with them.
BOARDS_REGISTERED_AT_FIND = datetime(2026, 12, 9, 22, 58, tzinfo=UTC)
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
FRESHNESS_DAYS = 30
SPEND_DAYS = 7
AUDIT_MAX_USD = Decimal("25")
# The idx-6 coverage gate: the latest user_finds scorecard meets the bar.
GATE_MIN_REFERENCES = 500
GATE_RECALL = 0.95
GATE_KIND_MIN_REFERENCES = 50
# Crawls run twice a day, so an older latest scorecard means scoring stopped and says nothing current.
GATE_MAX_AGE = timedelta(days=2)
# Weekly by default. user_finds runs after every crawl.
AUDIT_INTERVAL = timedelta(days=7)
AUDIT_COUNTRIES = ("AT", "AU", "BE", "BR", "CA", "CH", "DE", "ES", "FR", "GB", "IN", "IT", "MX", "NL", "NZ", "PL",
                   "SG", "US", "ZA")
AUDIT_FAMILIES = ("software engineer", "registered nurse", "sales representative", "accountant", "teacher",
                  "warehouse operative", "customer service", "marketing manager")
AUDIT_RESULTS_PER_QUERY = 10
AUDIT_DAYS = 7  # Adzuna results posted within this many days.
AUDIT_STEP = "audit_search"
# A user find counts as found only when the index held the opening open within this long after per-user search found it.
FOUND_WINDOW = timedelta(hours=24)


def _text(value):
    return " ".join(str(value or "").split())


def reference(sample, url, employer, title, location="", country=None, family=None, posted_at=None, found_at=None):
    lead = ats_lead(url)
    return {"sample": sample, "url": url, "employer": _text(employer), "title": _text(title),
            "location": _text(location), "country": country or UNKNOWN, "family": family or UNKNOWN,
            "posted_at": posted_at, "found_at": found_at.isoformat() if found_at else None,
            "source_kind": lead[0]["kind"] if lead else "web"}


def _place(location):
    # The first part of a location is its most specific place, such as the city.
    return location.split(",")[0].strip().casefold()


def reference_keys(ref):
    """Identity keys the index would hold for this opening, plus an employer, title, and place alias."""
    keys = store.identity_keys({"url": ref["url"], "company": ref["employer"], "title": ref["title"]})
    return keys, "et:" + store.digest([ref["employer"].casefold(), ref["title"].casefold(), _place(ref["location"])])


def _location_agrees(reference_location, posting_location):
    place = _place(reference_location)
    # A posting can list several locations, each a comma-separated place.
    return not place or not posting_location or any(
        part.strip().casefold() == place for listed in posting_location.split("|") for part in listed.split(","))


def _open_when_found(match, found_at):
    """Whether the index held the opening open at some point within FOUND_WINDOW after the find."""
    return match["first_seen"] <= found_at + FOUND_WINDOW and (match["closed_at"] is None
                                                                or match["closed_at"] >= found_at)


def lookup_all(conn, refs):
    """Find each reference in the index by identity keys, then by employer, title, and location.

    A reference with a find time counts as found only if any match, such as a repost under a new requisition, was open
    within FOUND_WINDOW of it. One query per match kind serves every reference."""
    keys = [reference_keys(ref)[0] for ref in refs]
    held = conn.execute("""SELECT id,state,first_seen,closed_at,identity_keys FROM rolewatch_index.openings
                           WHERE identity_keys && %s AND state<>'merged' ORDER BY id""",
                        (sorted({key for ref_keys in keys for key in ref_keys}),)).fetchall()
    matches = [[(row, "identity") for row in held if ref_keys and set(row["identity_keys"]) & set(ref_keys)]
               for ref_keys in keys]
    # A find time asks for every opening of the employer and title, since a repost may have been the open one.
    wanted = {(ref["employer"], ref["title"]) for ref, found in zip(refs, matches) if not found or ref.get("found_at")}
    titled = defaultdict(list)
    if wanted:
        employers, titles = zip(*wanted)
        # Return each reference's own employer and title, so the match uses PostgreSQL's lower() on both sides.
        for row in conn.execute("""
            SELECT o.id,o.state,o.first_seen,o.closed_at,v.posting->>'location' AS location,w.e AS employer,w.t AS title
            FROM unnest(%s::text[],%s::text[]) AS w(e,t)
            JOIN rolewatch_index.openings o ON lower(o.employer)=lower(w.e) AND lower(o.title)=lower(w.t)
            JOIN rolewatch_index.posting_versions v ON v.opening_id=o.id AND v.version=o.current_version
            WHERE o.state<>'merged' ORDER BY o.id
        """, (list(employers), list(titles))):
            titled[row["employer"], row["title"]].append(row)
    results = []
    for ref, found in zip(refs, matches):
        if not found or ref.get("found_at"):
            matched = {row["id"] for row, _ in found}
            found += [(row, "employer_title") for row in titled[ref["employer"], ref["title"]]
                      if row["id"] not in matched and _location_agrees(ref["location"], row["location"])]
        if not found:
            results.append({"found": False})
            continue
        if found_at := ref.get("found_at"):
            found = [(row, by) for row, by in found if _open_when_found(row, datetime.fromisoformat(found_at))]
            if not found:
                results.append({"found": False, "reason": "not_open_when_found"})
                continue
        row, matched_by = found[0]
        results.append({"found": True, "matched_by": matched_by, "index_state": row["state"],
                        "openings": [row["id"] for row, _ in found]})
    _read_paths(conn, refs, results)
    return results


# How a Workday opening reached the index: from the daily dataset file, from our own reads, or both.
READ_PATHS = ("file", "reads")


def _read_paths(conn, refs, results):
    """Tag each found Workday reference with the read paths that saw its opening by FOUND_WINDOW after the find.

    A posting our reads saved before read_first_seen existed counts as first seen by our reads when its opening
    opened."""
    wanted = {opening for ref, result in zip(refs, results) if result["found"] and ref.get("source_kind") == "workday"
              for opening in result["openings"]}
    seen = defaultdict(dict)
    for row in conn.execute("""
        SELECT p.opening_id, min(p.feed_first_seen) AS file,
               min(COALESCE(p.read_first_seen, CASE WHEN NOT p.feed_owned THEN o.first_seen END)) AS reads
        FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.sources s ON s.id=p.source_id AND s.kind='workday'
        JOIN rolewatch_index.openings o ON o.id=p.opening_id
        WHERE p.opening_id=ANY(%s) GROUP BY p.opening_id""", (sorted(wanted),)):
        seen[row["opening_id"]] = row
    for ref, result in zip(refs, results):
        openings = result.pop("openings", ())
        if ref.get("source_kind") != "workday" or not result["found"]:
            continue
        until = datetime.fromisoformat(ref["found_at"]) + FOUND_WINDOW if ref.get("found_at") else None
        result["paths"] = [path for path in READ_PATHS
                           if any((at := seen[opening].get(path)) and (until is None or at <= until)
                                  for opening in openings)]


def write_miss(ref):
    path = MISSES_ROOT / ref["sample"] / f"{store.digest(ref['url'])[:24]}.json"
    Recorder.save(path, {key: ref[key] for key in ("employer", "url", "title", "location", "country", "family",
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
    ref = case["input"]
    if "notes" in ref:
        return {**output, "sample": ref["sample"]}
    keys, alias = reference_keys(ref)
    return {**output, **{key: ref[key] for key in ("sample", "country", "family", "source_kind")},
            "match_keys": [*keys, alias]}


def _recall(rows):
    recall = {"found": sum(row["found"] for row in rows), "references": len(rows),
              "recall": sum(row["found"] for row in rows) / len(rows) if rows else None}
    if late := sum(row.get("reason") == "not_open_when_found" for row in rows):
        recall["not_open_when_found"] = late
    return recall


def _by(rows, field):
    groups = defaultdict(list)
    for row in rows:
        groups[row[field]].append(row)
    return {value: _recall(group) for value, group in sorted(groups.items())}


def workday_paths(rows):
    """Workday recall split by read path, every share over the same Workday references."""
    workday = [row for row in rows if row.get("source_kind") == "workday"]
    paths = [set(row.get("paths", ())) for row in workday]
    counts = {"file_only": sum(seen == {"file"} for seen in paths), "reads_only": sum(seen == {"reads"} for seen in paths),
              "both": sum(seen == set(READ_PATHS) for seen in paths), "union": sum(bool(seen) for seen in paths)}
    return {"references": len(workday),
            **{name: {"found": count, "recall": count / len(workday) if workday else None}
               for name, count in counts.items()}}


def capture_recapture(rows):
    """Lincoln-Petersen per cell for each pair of samples that overlap there."""
    cells = defaultdict(lambda: defaultdict(list))
    for row in rows:
        cells[(row["country"],)][row["sample"]].append(row)
        if row["family"] != UNKNOWN:
            cells[(row["country"], row["family"])][row["sample"]].append(row)
    estimates = []
    for cell, samples in sorted(cells.items()):
        for first, second in combinations(sorted(samples), 2):
            # Pair each opening at most once, so two references cannot both recapture one.
            unmatched = list(samples[second])
            overlap = 0
            for row in samples[first]:
                match = next((other for other in unmatched if set(other["match_keys"]) & set(row["match_keys"])), None)
                if match is not None:
                    unmatched.remove(match)
                    overlap += 1
            if not overlap:
                continue
            union = samples[first] + unmatched
            # Each sample is a draw from the cell, so recall on their union estimates the index's share of the total.
            estimates.append({"country": cell[0], "family": cell[1] if len(cell) > 1 else None,
                              "samples": [first, second], "first": len(samples[first]),
                              "second": len(samples[second]), "overlap": overlap,
                              "estimated_total": len(samples[first]) * len(samples[second]) / overlap,
                              "index_share": _recall(union)["recall"]})
    return estimates


def _percentile(values, share):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))] if ordered else None


def index_metrics(conn):
    """Freshness per source kind and spend per crawl, read from the index and its ledger."""
    # Only postings published after their source was registered, so a first crawl's backlog does not count as late.
    rows = conn.execute("""
        SELECT DISTINCT ON (o.id) s.kind, extract(epoch FROM o.first_seen - o.published_at) / 3600 AS hours
        FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_presence p ON p.opening_id=o.id
        JOIN rolewatch_index.sources s ON s.id=p.source_id
        WHERE o.published_at IS NOT NULL AND o.published_at >= s.created_at
          AND o.first_seen > now() - make_interval(days => %s)
        ORDER BY o.id, p.source_id
    """, (FRESHNESS_DAYS,)).fetchall()
    hours = defaultdict(list)
    for row in rows:
        hours[row["kind"]].append(max(0.0, float(row["hours"])))
    # Workday freshness by read path: when the dataset file and our own reads each first saw the posting.
    for row in conn.execute("""
        SELECT DISTINCT ON (o.id) extract(epoch FROM p.feed_first_seen - o.published_at) / 3600 AS file,
               extract(epoch FROM COALESCE(p.read_first_seen, CASE WHEN NOT p.feed_owned THEN o.first_seen END)
                                  - o.published_at) / 3600 AS reads
        FROM rolewatch_index.openings o
        JOIN rolewatch_index.posting_presence p ON p.opening_id=o.id
        JOIN rolewatch_index.sources s ON s.id=p.source_id AND s.kind='workday'
        WHERE o.published_at IS NOT NULL AND o.published_at >= s.created_at
          AND o.first_seen > now() - make_interval(days => %s)
        ORDER BY o.id, p.source_id
    """, (FRESHNESS_DAYS,)):
        for path in READ_PATHS:
            if row[path] is not None:
                hours[f"workday {path}"].append(max(0.0, float(row[path])))
    freshness = {kind: {"openings": len(values), "median_hours": median(values),
                        "p90_hours": _percentile(values, 0.9)} for kind, values in sorted(hours.items())}
    # A slot's boards run and Workday run count as one crawl.
    crawls = conn.execute("""
        SELECT r.slot, (r.slot AT TIME ZONE 'UTC')::date AS day, count(c.source_id) AS source_reads
        FROM rolewatch_index.crawl_runs r LEFT JOIN rolewatch_index.crawl_steps c ON c.run_id=r.id
        WHERE r.state='complete' AND r.source_ids IS NULL AND r.slot > now() - make_interval(days => %s)
        GROUP BY r.slot ORDER BY r.slot
    """, (SPEND_DAYS,)).fetchall()
    dollars = {row["day"]: row["dollars"] for row in conn.execute("""
        SELECT day, sum(COALESCE(estimated_dollars,0) + unreported_dollars) AS dollars
        FROM rolewatch_control.provider_usage WHERE workspace_id=%s GROUP BY day
    """, (INDEX_WORKSPACE_ID,))}
    per_day = defaultdict(int)
    for crawl in crawls:
        per_day[crawl["day"]] += 1
    spend = [{"slot": crawl["slot"].isoformat(), "source_reads": crawl["source_reads"],
              "provider_usd": float(dollars.get(crawl["day"], 0)) / per_day[crawl["day"]]} for crawl in crawls]
    return {"freshness": freshness, "spend": spend}


def scorecard(conn, rows):
    """Recall over the scored references, plus what each sample left unscored.

    A sample's country with records but no reference is named under `unmeasured` in that country's cell, beside
    whatever other samples measured there (recall None if none did)."""
    notes = [row for row in rows if "notes" in row]
    rows = [row for row in rows if "notes" not in row]
    by_country = _by(rows, "country")
    for row in notes:
        for country, records in row["notes"].get("unmeasured_countries", {}).items():
            by_country.setdefault(country, _recall([])).setdefault("unmeasured", {})[row["sample"]] = records
    unscored = {row["sample"]: row["notes"]["unscored_links"] for row in notes if "unscored_links" in row["notes"]}
    return {"recall": _recall(rows),
            "recall_by": {field: _by(rows, field) for field in ("sample", "family", "source_kind")}
            | {"country": dict(sorted(by_country.items()))},
            "workday_paths": workday_paths(rows), "capture_recapture": capture_recapture(rows),
            **({"unscored_links": unscored} if unscored else {}), **index_metrics(conn)}


def summary(rows):
    valid = [row for row in rows if completed(row)]
    with store.db(control=True) as conn:
        card = scorecard(conn, valid)
    scored = [row for row in valid if "notes" not in row]
    return {"primary_errors": sum(not row["found"] for row in scored), "secondary_errors": 0,
            "primary_denominator": len(scored), "secondary_denominator": 0, **card}


def score_references(conn, references):
    """The scorecard the worker stores, with each miss as a lead."""
    found = lookup_all(conn, references)
    rows = [score({"input": ref}, result) for ref, result in zip(references, found)]
    misses = [{"employer": ref["employer"], "url": ref["url"]}
              for ref, result in zip(references, found) if not result["found"]]
    return scorecard(conn, rows) | {"misses": misses}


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


# Samples


def user_finds_references(conn):
    """Openings per-user discovery verified recently, read across workspaces inside a control transaction.

    Only finds since the index's first crawl count, since the index cannot hold what closed before it existed, and
    not finds of a board the index registered only after them (BOARDS_REGISTERED_AT_FIND). Each opening's find time
    is its latest find, when per-user search last saw it open."""
    rows = conn.execute("""
        SELECT j.url, j.title, j.company, j.posting->>'location' AS location, j.posting_published AS posted_at,
               r.created_at AS found_at
        FROM discovery_leads l
        JOIN runs r ON r.workspace_id=l.workspace_id AND r.id=l.run_id
        JOIN jobs j ON j.workspace_id=l.workspace_id AND j.id=l.job_id
        LEFT JOIN rolewatch_index.sources b ON b.url=l.board->>'url'
        WHERE l.state='verified' AND r.created_at > now() - make_interval(days => %s)
          AND r.created_at >= (SELECT min(started_at) FROM rolewatch_index.crawl_runs WHERE source_ids IS NULL)
          AND NOT (r.created_at < %s AND COALESCE(b.created_at > r.created_at, false))
        ORDER BY j.url, r.created_at DESC
    """, (USER_FINDS_DAYS, BOARDS_REGISTERED_AT_FIND)).fetchall()
    references = {}
    for row in rows:
        location = row["location"] or ""
        references.setdefault(row["url"], reference(
            "user_finds", row["url"], row["company"], row["title"], location,
            country=country_code(location.split(",")[-1]) or country_code(location), posted_at=row["posted_at"],
            found_at=row["found_at"]))
    return list(references.values())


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
                                             job.get("location") or "", country=country,
                                             posted_at=job.get("date_posted")))
    covered = Counter(ref["country"] for ref in references.values())
    return list(references.values()), {
        "unscored_links": dict(unscored.most_common()),
        "references_by_country": dict(sorted(covered.items())),
        "unmeasured_countries": {country: count for country, count in sorted(records.items()) if not covered[country]}}


def _audit_url(links):
    """The result's ATS requisition when one of its apply links is one, else its first apply link."""
    links = [link for link in links if link]
    return next((link for link in links if (lead := ats_lead(link)) and lead[1]), links[0] if links else None)


def _google_jobs(country, family):
    serp = job_search_apis.serpapi_search({"q": family, "gl": country.lower(), "hl": "en",
                                           "location": COUNTRIES["names"][country]}, step=AUDIT_STEP)
    for job in serp.get("jobs_results") or []:
        yield (_audit_url([option.get("link") for option in job.get("apply_options") or []]),
               job.get("company_name"), job.get("title"), job.get("location"))


def _adzuna(country, family):
    reply = job_search_apis.adzuna_search(country, {"what": family, "results_per_page": AUDIT_RESULTS_PER_QUERY,
                                                    "max_days_old": AUDIT_DAYS}, step=AUDIT_STEP)
    for job in reply.get("results") or []:
        location = job.get("location") or {}
        area = location.get("area") or []
        # A five-level area is a neighbourhood, which leads display_name. Postings name its town.
        yield (job.get("redirect_url"), (job.get("company") or {}).get("display_name"), job.get("title"),
               area[3] if len(area) > 4 else location.get("display_name"))


# Each engine queries every cell of the panel. Adzuna serves exactly the AUDIT_COUNTRIES.
AUDIT_ENGINES = {"serpapi": (job_search_apis.serpapi_configured, _google_jobs),
                 "adzuna": (job_search_apis.adzuna_configured, _adzuna)}


def audit_engines(*, scheduled=False):
    """Keyed engines. Scheduled spend also needs a daily ceiling, since reserve_call checks no limit without one."""
    return [name for name, (configured, _) in AUDIT_ENGINES.items()
            if configured() and (not scheduled or provider_call_limit(name) is not None)]


def audit_references(engines):
    """Job search results, one query per country, occupation family and engine, matched on employer, title, and location."""
    references, aliases, cells, capped = {}, {}, [], set()
    for country in AUDIT_COUNTRIES:
        for family in AUDIT_FAMILIES:
            for engine in engines:
                if engine in capped:
                    continue
                cell = {"country": country, "family": family, "engine": engine}
                added = 0
                try:
                    results = list(AUDIT_ENGINES[engine][1](country, family))
                except job_search_apis.JobSearchError as error:
                    cells.append({**cell, "references": 0, "error": str(error)})
                    continue
                except PaidUsageLimit as error:
                    # Only this engine stops. Its error cell marks the stored scorecard incomplete.
                    cells.append({**cell, "references": 0, "error": str(error)})
                    capped.add(engine)
                    continue
                for url, employer, title, location in results[:AUDIT_RESULTS_PER_QUERY]:
                    if not (url and employer and title) or url in references:
                        continue
                    # shortcut: an aggregator repost counts as a reference; resolve to the original once the page reader can.
                    ref = reference("audit", url, employer, title, location or "", country=country, family=family)
                    # Two engines can list one opening. Count it once, or the sample would recapture itself.
                    # One engine's listings with different URLs stay distinct.
                    if aliases.setdefault((country, reference_keys(ref)[1]), engine) != engine:
                        continue
                    references[url] = ref
                    added += 1
                cells.append({**cell, "references": added})
    return list(references.values()), cells


def build(sample, engines=None):
    """Return the sample's references and build notes."""
    if sample == "user_finds":
        with store.db(control=True) as conn:
            return user_finds_references(conn), {}
    if sample == "licensed":
        return licensed_references()
    engines = audit_engines() if engines is None else engines
    if not engines:
        raise ValueError("Set SERPAPI_API_KEY, or ADZUNA_APP_ID and ADZUNA_APP_KEY.")
    references, cells = audit_references(engines)
    # A failed search leaves its cell unmeasured, so the panel is complete only when every cell answered.
    complete = not any("error" in cell for cell in cells)
    per_country = defaultdict(int)
    for cell in cells:
        per_country[cell["country"]] += cell["references"]
    return references, {"complete": complete, "engines": engines, "cells": cells,
                        "references_by_country": dict(sorted(per_country.items()))}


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


# Worker schedule


def after_crawl(run_id):
    """Score user finds after each crawl, and the audit panel when it is due and an engine is keyed and capped."""
    with store.db(control=True) as conn:
        references = user_finds_references(conn)
        index_store.save_coverage_scorecard(conn, "user_finds", score_references(conn, references), run_id)
        last = index_store.last_coverage_scorecard(conn, "audit")
    due = last is None or last["created_at"] <= datetime.now(UTC) - AUDIT_INTERVAL
    if not due or not (engines := audit_engines(scheduled=True)):
        return
    with store.bind_workspace(INDEX_WORKSPACE_ID):
        references, notes = build("audit", engines)
    if all("error" in cell for cell in notes["cells"]):
        return  # Nothing was measured, so the next crawl retries.
    with store.db(control=True) as conn:
        index_store.save_coverage_scorecard(conn, "audit", score_references(conn, references) | notes, run_id)


def failures(scorecard):
    """Why a user_finds scorecard misses the coverage bar. An empty list means it holds."""
    recall = scorecard["recall"]
    if recall["references"] < GATE_MIN_REFERENCES:
        return [f"only {recall['references']} verified openings, need {GATE_MIN_REFERENCES}"]
    failed = [f"total {recall['recall']:.1%}"] if recall["recall"] < GATE_RECALL else []
    return failed + [f"{kind} {cell['recall']:.1%} of {cell['references']}"
                     for kind, cell in scorecard["recall_by"]["source_kind"].items()
                     if cell["references"] >= GATE_KIND_MIN_REFERENCES and cell["recall"] < GATE_RECALL]


def gate(conn):
    """The latest user_finds scorecard and what fails the bar in it."""
    latest = conn.execute("""SELECT created_at,scorecard FROM rolewatch_index.coverage_scorecards
                             WHERE sample='user_finds' ORDER BY created_at DESC LIMIT 1""").fetchone()
    if latest is None:
        return {"holds": False, "scored_at": None, "failures": ["no scorecard"]}
    failed = failures(latest["scorecard"])
    if latest["created_at"] < datetime.now(UTC) - GATE_MAX_AGE:
        failed.insert(0, f"scored {latest['created_at']:%Y-%m-%d %H:%M} UTC, older than {GATE_MAX_AGE.days} days")
    return {"holds": not failed, "scored_at": latest["created_at"].isoformat(), "recall": latest["scorecard"]["recall"],
            "failures": failed}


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
