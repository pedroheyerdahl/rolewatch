"""Harvest public ATS boards from the Common Crawl URL index, and JobPosting sites from Web Data Commons, into the
index source registry."""
import argparse
import csv
import gzip
import io
import json
import traceback
import zlib
from collections import Counter, defaultdict, deque
from concurrent.futures import FIRST_COMPLETED, CancelledError, ThreadPoolExecutor, wait
from contextvars import copy_context
from datetime import UTC, datetime
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit

from . import index_sources, index_store, site_publisher, source_http
from .boards import ADAPTERS, ats_lead, board_identity, board_name, jsonld, validate_source, watchable_board, workday
from .boards.common import host_of, public_url, registrable_domain
from .boards.feeds import PUBLIC_FEEDS
from .collector import collect
from .paid_usage import PaidUsageLimit
from .store import check_worker_stopping, db, worker_stopping
from .telemetry import event

CRAWL_LIST = "https://index.commoncrawl.org/collinfo.json"
# The URL index server times out under load, so the harvest reads the index files it serves from.
INDEX_FILES = "https://data.commoncrawl.org/cc-index/collections/{}/indexes/"
# Web Data Commons extracts schema.org data from one Common Crawl a year and lists the domains per class.
WDC_DOMAINS = ("https://data.dws.informatik.uni-mannheim.de/structureddata/{}/quads/classspecific/JobPosting/"
               "JobPosting_domain_stats.csv")
WDC_PREFIX = "WDC-"
# Job sites the crawler never reads, under any country domain.
# Feeds already index the public employment services, so their own sites are not crawled as employers.
# pragatishilclasses.org reposts other sites' jobs under its own name, on pages of ads, so no check of its markup finds it.
OUT_OF_SCOPE_SITES = frozenset({"linkedin", "indeed", "glassdoor", "arbetsformedlingen", "jobtechdev", "leforem",
                                "pragatishilclasses"})
INDEX_REQUEST_DELAY_SECONDS = 1
INDEX_RETRY_SECONDS = (10, 30, 90, 270)
INDEX_TIMEOUT_SECONDS = 300
VALIDATION_CONCURRENCY = 4  # per ATS kind
SITE_VALIDATION_CONCURRENCY = 16  # JobPosting sites, each on its own host
# Host pacing for validation reads, kept across batches so a host's backoff holds until it ends.
_validation_slots = source_http.HostSlots()


def harvest_domains():
    """Public posting hosts of every harvested adapter. Read at call time, so a new adapter needs no edit here."""
    return list(dict.fromkeys([
        *PUBLIC_FEEDS,
        *(domain for adapter in ADAPTERS.values() for domain in adapter.search_domains),
    ]))


def _read(url, parse, *, headers=(), stream=False):
    """Read and parse one index file. A reply cut short or answered 5xx is read again."""
    for retry in (*INDEX_RETRY_SECONDS, None):
        sleep(INDEX_REQUEST_DELAY_SECONDS)
        request = source_http.build_request(url, "*/*", headers=headers)
        try:
            if stream:
                with source_http.open_response(request, INDEX_TIMEOUT_SECONDS) as response:
                    result = parse(response)
                    source_http.check_complete(response)
                    return result
            return parse(source_http.read_response(request, INDEX_TIMEOUT_SECONDS))
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or retry is None:
                raise
        except (OSError, ValueError, EOFError, zlib.error):  # gzip raises the last two on a cut or garbled file.
            if retry is None:
                raise
        sleep(retry)


def _surt(domain):
    return ",".join(reversed(domain.split(".")))


def _may_hold(first, after, prefixes):
    # A block holds the sorted keys from its first key up to the next block's first key.
    return any(first < prefix + "\x7f" and (after is None or after > prefix) for prefix in prefixes)


def _index_blocks(crawl, prefixes):
    """Find the compressed index blocks that can hold a capture under a prefix, from the crawl's cluster.idx."""
    def scan(lines):
        blocks, block = [], None
        for line in lines:
            # SURT key and timestamp, index file, offset, length, block number
            key, file, offset, length = line.decode().split("\t")[:4]
            key = key.split(" ")[0]
            if block and _may_hold(block[0], key, prefixes):
                blocks.append(block[1:])
            block = key, file, int(offset), int(length)
        if block and _may_hold(block[0], None, prefixes):
            blocks.append(block[1:])
        return blocks
    return _read(INDEX_FILES.format(crawl) + "cluster.idx", scan, stream=True)


def captured_urls(crawl, domains):
    """Yield every URL one crawl captured on the domains and their subdomains, as HTTPS."""
    prefixes = [_surt(domain) for domain in domains]
    bounds = tuple(prefix + end for prefix in prefixes for end in (")", ","))

    def captures(body):
        lines = gzip.decompress(body).decode().splitlines()
        # Each line is a SURT key, a timestamp, and the capture as JSON.
        return [json.loads(line.split(" ", 2)[2])["url"] for line in lines if line.startswith(bounds)]

    for file, offset, length in _index_blocks(crawl, prefixes):
        check_worker_stopping()
        block = _read(INDEX_FILES.format(crawl) + file, captures,
                      headers={"Range": f"bytes={offset}-{offset + length - 1}"})
        for url in block:
            yield "https://" + url.split("://", 1)[-1]


def candidate_board(url):
    """Resolve a captured job or board URL to a supported board, through the same path users' links take."""
    try:
        kind, board_url = watchable_board(url)
    except ValueError:
        return None
    return {"kind": kind, "url": board_url, "name": board_name(kind, board_url, url)}


def wdc_domains(release):
    """The domains a Web Data Commons release found publishing JobPosting markup."""
    def domains(body):
        rows = csv.reader(io.StringIO(body.decode("utf-8")), delimiter="\t")
        next(rows, None)
        return [row[0].strip().lower() for row in rows if row and row[0].strip()]
    return _read(WDC_DOMAINS.format(release), domains)


def site_candidate(host):
    """A host to look for JobPosting sitemaps on, unless an adapter or an out-of-scope site owns it."""
    url = public_url(f"https://{host}")
    host = urlsplit(url).hostname if url else None  # Lowercase ASCII, as a source URL needs.
    if not host or any(host == domain or host.endswith("." + domain) for domain in harvest_domains()):
        return None
    domain = registrable_domain(url)
    if not domain or domain.split(".")[0] in OUT_OF_SCOPE_SITES:  # A public suffix alone is no site.
        return None
    return {"kind": "jsonld", "url": url.rstrip("/"), "name": host}


def _outcome(error):
    if error is None:
        return "validated"
    if isinstance(error, HTTPError) and error.code in (404, 410):
        return "not_found"
    if isinstance(error, jsonld.SiteBlocked):
        return "blocked"
    if isinstance(error, jsonld.PageWithoutPosting):
        return "unverified_lead"
    if isinstance(error, ValueError):
        return "invalid"
    return "failed"  # Transient: read again at the end of this harvest.


def _validate(board):
    if board["kind"] == "jsonld":
        # A site is validated by finding its job sitemaps, which become its sources.
        # A new sitemap of a registered site keeps the site's verdict.
        known = board.get("site_aggregator")
        sources = []
        for source in jsonld.discover(board["name"], site_publisher.reposts if known is None else lambda *_: known,
                                      job_leads=board.get("job_leads", ())):
            try:
                sources.append({**source, "url": validate_source("jsonld", source["url"])})
            except ValueError:
                continue
        if not sources:
            raise ValueError(f"{board['name']} lists no job sitemap the crawler can register")
        board["sources"] = sources
    elif (adapter := ADAPTERS[board["kind"]]).detail_targets:
        # A detail board's listing names its openings. A full read would fetch every opening's page.
        adapter.detail_targets({**board, "url": validate_source(board["kind"], board["url"])}, {}, exact_only=False)
    else:
        collect(board)  # A finished future keeps its result, so drop the listing here.


def _read_outcome(board):
    """Validate a board and return its outcome. A failure's frames are cleared now: they hold sitemap bodies in
    reference cycles that only a full collection frees, and the worker runs those rarely."""
    try:
        _validate(board)
    except (CancelledError, PaidUsageLimit):
        raise  # A spent ceiling fails the run, which resumes here once calls are allowed again.
    except Exception as error:
        outcome, failure = _outcome(error), error
        while failure is not None:
            traceback.clear_frames(failure.__traceback__)
            failure = failure.__context__
        return outcome
    return "validated"


def boards_in(urls, label, *, tenants=None):
    """The supported boards the URLs name, and the Workday career sites their tenants list, which need no read."""
    boards, host_urls = {}, {}
    for url in urls:
        # One URL per host is enough for tenant_sites, which keeps only Workday hosts, including landing pages.
        host_urls.setdefault(urlsplit(url).hostname, url)
        if (board := candidate_board(url)) and board["kind"] != "workday":
            boards.setdefault(board["url"], board)
    # A Workday tenant's robots.txt lists every career site, including ones the URLs do not name.
    listed = set()
    tenants = {} if tenants is None else tenants
    for host, sites in workday.tenant_sites(url for host, url in host_urls.items() if host not in tenants):
        check_worker_stopping()
        with db(control=True) as conn:
            index_sources.renew_harvest(conn, label)  # Paced tenant reads can outlast the stale threshold.
        tenants[host] = sites
    for host in host_urls:
        for url in tenants.get(host, ()):
            listed.add(url)
            boards.setdefault(url, {"kind": "workday", "url": url, "name": host.split(".")[0]})
    return boards, listed


def boards_and_sites(label, urls, site_urls, *, tenants=None):
    """The boards the URLs name and the Workday sites their tenants list, plus the hosts of site_urls off the ATS hosts
    as sites to look for job sitemaps on."""
    boards, listed = boards_in(urls, label, tenants=tenants)
    for url in site_urls:
        if not ats_lead(url) and (site := site_candidate(urlsplit(url).hostname)):
            boards.setdefault(site["url"], site)
    return boards, listed


def harvest(crawl):
    """Find boards and sites in one crawl, validate the unknown ones with one read each, and return counts per kind.

    A Web Data Commons release, named WDC-YYYY-12, is harvested for JobPosting sites only."""
    if crawl.startswith(WDC_PREFIX):
        urls, site_urls = [], [f"https://{host}" for host in wdc_domains(crawl.removeprefix(WDC_PREFIX))]
    else:
        urls = captured_urls(crawl, harvest_domains())
        # Postings that harvested boards publish on employers' own careers hosts point at sites to look at.
        with db(control=True) as conn:
            site_urls = [row["url"] for row in index_store.posting_hosts(conn)]
    counts, _ = register_boards(crawl, *boards_and_sites(crawl, urls, site_urls), "harvest")
    return counts


def _validation_pass(pending, pools):
    """Read each kind at its own pace, holding at most one future per worker."""
    reads = {}

    def submit(kind, board):
        reads[pools[kind].submit(copy_context().run, _read_outcome, board)] = board

    check_worker_stopping()
    for kind, waiting in pending.items():
        workers = SITE_VALIDATION_CONCURRENCY if kind == "jsonld" else VALIDATION_CONCURRENCY
        if kind not in pools:
            pools[kind] = ThreadPoolExecutor(max_workers=workers)
        for _ in range(min(len(waiting), workers)):
            submit(kind, waiting.popleft())
    while reads:
        for read in wait(reads, return_when=FIRST_COMPLETED).done:
            check_worker_stopping()
            board, outcome = reads.pop(read), read.result()
            kind = board["kind"]
            if pending[kind]:
                submit(kind, pending[kind].popleft())
            yield board, outcome


def register_boards(label, boards, listed, origin):
    """Validate and register the named sources. Return counts and boards whose reads can be retried.

    Every outcome is saved, so a run the worker restarts skips what it already decided."""
    with db(control=True) as conn:
        known, rejected, decided = index_sources.harvest_skips(conn, label)
        publishers = index_sources.site_publishers(conn)
    report = defaultdict(Counter)

    def record(board, outcome):
        counts = report[board["kind"]]
        counts[outcome] += 1
        with db(control=True) as conn:
            counts["new"] += len(index_sources.record_harvested_board(conn, label, board, outcome, origin))

    pending = defaultdict(deque)
    retryable = [board for board in boards.values() if decided.get(board["url"]) == "failed"]
    for board in boards.values():
        counts = report[board["kind"]]
        counts["candidates"] += 1
        if board["url"] in decided:
            counts["decided_earlier"] += 1
        # A known site is validated again, so a job sitemap it added since is registered too.
        elif board_identity(board["kind"], board["url"]) in known:
            counts["known"] += 1
        elif board["url"] in rejected:
            counts["rejected_earlier"] += 1
        elif board["url"] in listed:
            # A site Workday lists needs no validation read, which would fetch every posting's detail.
            record(board, "validated")
        else:
            board["site_aggregator"] = publishers.get(host_of(board["url"]))
            pending[board["kind"]].append(board)
    event("index_harvest_validating", crawl=label, candidates=len(boards), reads=sum(map(len, pending.values())))
    # Most kinds share one API host. Separate pools keep a slow host from holding every thread.
    pools = {}
    # Pool threads copy both as they start a read. A stopped read is never recorded, so the next run reads it.
    slots = source_http.request_slot.set(_validation_slots)
    stop = source_http.stop_reads.set(worker_stopping)

    try:
        # A transient failure is read once more after the others, since a Web Data Commons release is harvested once.
        for attempt in (1, 2):
            retry = defaultdict(deque)
            for board, outcome in _validation_pass(pending, pools):
                if outcome == "failed":
                    if attempt == 1:
                        retry[board["kind"]].append(board)
                        continue
                    retryable.append(board)
                record(board, outcome)
            pending = retry
    finally:
        for executor in pools.values():
            executor.shutdown(wait=False, cancel_futures=True)
        for executor in pools.values():
            executor.shutdown()
        source_http.stop_reads.reset(stop)
        source_http.request_slot.reset(slots)
    return {kind: dict(counts) for kind, counts in sorted(report.items())}, retryable


def run_labeled(label, work, event_name, extra=lambda report: {}, **fields):
    """Run one labeled harvest or discovery day unless it finished or another worker runs it.

    Returns work()'s report, or None when skipped, and records it under the label for the next check."""
    with db(control=True) as conn:
        if not index_sources.claim_harvest(conn, label):
            return None
    started = monotonic()
    try:
        report = work()
    except CancelledError:
        raise  # A stopped worker's run stays running until another process takes it over.
    except Exception:
        with db(control=True) as conn:
            index_sources.finish_harvest(conn, label, None)
        raise
    with db(control=True) as conn:
        index_sources.finish_harvest(conn, label, report)
    totals = sum((Counter(counts) for kind, counts in report.items() if kind != "searches"), Counter())
    event(event_name, duration_ms=round((monotonic() - started) * 1000), **fields, **extra(report), **totals)
    return report


def run_harvest(crawl):
    """Harvest a crawl unless it is harvested or running. Returns the report, or None when skipped."""
    return run_labeled(crawl, lambda: harvest(crawl), "index_harvest_completed", crawl=crawl)


def newest_crawl():
    return _read(CRAWL_LIST, json.loads)[0]["id"]


def newest_wdc_release():
    """Web Data Commons names each yearly release for its December crawl."""
    for year in range(datetime.now(UTC).year, 2023, -1):
        try:
            _read(WDC_DOMAINS.format(f"{year}-12"), len, headers={"Range": "bytes=0-0"})
        except HTTPError as error:
            if error.code in (403, 404):  # The server answers 403 for a release it has not published.
                continue
            raise
        return f"{WDC_PREFIX}{year}-12"
    raise ValueError("No Web Data Commons release lists JobPosting domains")


def harvest_newest(newest):
    """Harvest the crawl or release `newest()` names once. A stopped worker's harvest stays running until another
    process takes it over once its heartbeat is stale."""
    run_harvest(newest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--crawl", help="Common Crawl crawl ID, such as CC-MAIN-2026-47, or Web Data Commons release, "
                                        "such as WDC-2024-12. Defaults to the newest crawl.")
    crawl = parser.parse_args().crawl or newest_crawl()
    report = run_harvest(crawl)
    if report is None:
        raise SystemExit(f"{crawl} is already harvested or a harvest of it is running.")
    columns = ("candidates", "decided_earlier", "known", "rejected_earlier", "validated", "new", "not_found", "blocked", "invalid",
               "failed")
    print(f"{crawl}\n{'kind':<16}" + "".join(f"{column:>18}" for column in columns))
    for kind, counts in report.items():
        print(f"{kind:<16}" + "".join(f"{counts.get(column, 0):>18}" for column in columns))


if __name__ == "__main__":
    main()
