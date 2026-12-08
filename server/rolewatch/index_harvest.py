"""Harvest public ATS boards from the Common Crawl URL index into the index source registry."""
import argparse
import gzip
import json
import zlib
from collections import Counter, defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from contextvars import copy_context
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request

from . import index_crawl, index_store, source_http
from .boards import ADAPTERS, ats_lead, watchable_board, workday
from .boards.feeds import PUBLIC_FEEDS
from .store import check_worker_stopping, db
from .telemetry import event, failure_reason

CRAWL_LIST = "https://index.commoncrawl.org/collinfo.json"
# The URL index server times out under load, so the harvest reads the index files it serves from.
INDEX_FILES = "https://data.commoncrawl.org/cc-index/collections/{}/indexes/"
INDEX_USER_AGENT = "rolewatch-index (+https://rolewatch.app)"
INDEX_REQUEST_DELAY_SECONDS = 1
INDEX_RETRY_SECONDS = (10, 30, 90, 270)
INDEX_TIMEOUT_SECONDS = 300
VALIDATION_CONCURRENCY = 4  # per ATS kind
HARVEST_CHECK_SECONDS = 6 * 60 * 60
_next_check = 0.0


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
        request = Request(url, headers={"User-Agent": INDEX_USER_AGENT, **dict(headers)})
        try:
            if stream:
                with source_http.OPENER.open(request, timeout=INDEX_TIMEOUT_SECONDS) as response:
                    result = parse(response)
                    # A connection that closes early ends the stream without an error.
                    if response.length:
                        raise ValueError("Index file ended before its declared length")
                    return result
            return parse(source_http.read_response(request, INDEX_TIMEOUT_SECONDS))
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or retry is None:
                raise
        except (OSError, ValueError, EOFError, zlib.error):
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
    lead = ats_lead(url)
    return {"kind": kind, "url": board_url, "name": lead[0]["name"] if lead else urlsplit(url).path.strip("/")}


def _outcome(error):
    if error is None:
        return "validated"
    if isinstance(error, HTTPError) and error.code in (404, 410):
        return "not_found"
    if isinstance(error, ValueError):
        return "invalid"
    return "failed"  # Transient: not recorded, so the next harvest reads the board again.


def _validate(board):
    index_crawl.read_source(board)  # A finished future keeps its result, so drop the listing here.


def harvest(crawl):
    """Find boards in one crawl, validate the unknown ones with one read each, and return counts per kind."""
    boards, host_urls = {}, {}
    for url in captured_urls(crawl, harvest_domains()):
        # One URL per host is enough for tenant_sites, which keeps only Workday hosts, including landing pages.
        host_urls.setdefault(urlsplit(url).hostname, url)
        if (board := candidate_board(url)) and board["kind"] != "workday":
            boards.setdefault(board["url"], board)
    # A Workday tenant's robots.txt lists every career site, including ones the crawl did not capture.
    listed = set()
    for host, sites in workday.tenant_sites(host_urls.values()):
        check_worker_stopping()
        with db(control=True) as conn:
            index_store.renew_harvest(conn, crawl)  # Paced tenant reads can outlast the stale threshold.
        for url in sites:
            listed.add(url)
            boards.setdefault(url, {"kind": "workday", "url": url, "name": host.split(".")[0]})
    with db(control=True) as conn:
        known, rejected = index_store.harvest_skips(conn, crawl)
    report = defaultdict(Counter)
    pending = []
    for board in boards.values():
        counts = report[board["kind"]]
        counts["candidates"] += 1
        if board["url"] in known:
            counts["known"] += 1
        elif board["url"] in rejected:
            counts["rejected_earlier"] += 1
        elif board["url"] in listed:
            # A site Workday lists needs no validation read, which would fetch every posting's detail.
            with db(control=True) as conn:
                counts["new"] += index_store.record_harvested_board(conn, crawl, board, "validated")
            counts["validated"] += 1
        else:
            pending.append(board)
    event("index_harvest_validating", crawl=crawl, candidates=len(boards), reads=len(pending))
    # Most kinds share one API host. Separate pools keep a slow host from holding every thread.
    pools = defaultdict(lambda: ThreadPoolExecutor(max_workers=VALIDATION_CONCURRENCY))
    try:
        reads = {pools[board["kind"]].submit(copy_context().run, _validate, board): board for board in pending}
        for read in as_completed(reads):
            check_worker_stopping()
            board, outcome = reads[read], _outcome(read.exception())
            counts = report[board["kind"]]
            counts[outcome] += 1
            with db(control=True) as conn:
                counts["new"] += index_store.record_harvested_board(conn, crawl, board, outcome)
    finally:
        for pool in pools.values():
            pool.shutdown(wait=False, cancel_futures=True)
        for pool in pools.values():
            pool.shutdown()
    return {kind: dict(counts) for kind, counts in sorted(report.items())}


def run_harvest(crawl):
    """Harvest a crawl unless it is harvested or running. Returns the report, or None when skipped."""
    with db(control=True) as conn:
        if not index_store.claim_harvest(conn, crawl):
            return None
    started = monotonic()
    try:
        report = harvest(crawl)
    except CancelledError:
        raise  # A stopped worker's harvest stays running until another process takes it over.
    except Exception:
        with db(control=True) as conn:
            index_store.finish_harvest(conn, crawl, None)
        raise
    with db(control=True) as conn:
        index_store.finish_harvest(conn, crawl, report)
    totals = sum((Counter(counts) for counts in report.values()), Counter())
    event("index_harvest_completed", crawl=crawl, duration_ms=round((monotonic() - started) * 1000), **totals)
    return report


def newest_crawl():
    return _read(CRAWL_LIST, json.loads)[0]["id"]


def harvest_tick():
    """Harvest the newest crawl once. The worker calls this every few seconds, so it checks a few times a day."""
    global _next_check
    if monotonic() < _next_check:
        return
    _next_check = monotonic() + HARVEST_CHECK_SECONDS
    try:
        run_harvest(newest_crawl())
    except CancelledError:
        return  # A stopped worker's harvest is taken over once its heartbeat is stale.
    except Exception as exc:
        event("index_harvest_failed", level="error", reason=failure_reason(exc))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--crawl", help="Common Crawl crawl ID, such as CC-MAIN-2026-47. Defaults to the newest.")
    crawl = parser.parse_args().crawl or newest_crawl()
    report = run_harvest(crawl)
    if report is None:
        raise SystemExit(f"{crawl} is already harvested or a harvest of it is running.")
    columns = ("candidates", "known", "rejected_earlier", "validated", "new", "not_found", "invalid", "failed")
    print(f"{crawl}\n{'kind':<16}" + "".join(f"{column:>18}" for column in columns))
    for kind, counts in report.items():
        print(f"{kind:<16}" + "".join(f"{counts.get(column, 0):>18}" for column in columns))


if __name__ == "__main__":
    main()
