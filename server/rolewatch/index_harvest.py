"""Harvest public ATS boards from the Common Crawl URL index into the index source registry."""
import argparse
import json
from collections import Counter, defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from contextvars import copy_context
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request

from . import index_crawl, index_store, source_http
from .boards import ADAPTERS, ats_lead, watchable_board
from .boards.feeds import PUBLIC_FEEDS
from .store import check_worker_stopping, db
from .telemetry import event, failure_reason

CDX_SERVER = "https://index.commoncrawl.org"
CDX_USER_AGENT = "rolewatch-index (+https://rolewatch.app)"
# Common Crawl asks clients to query its index server slowly, and it answers 502 to 504 under load.
CDX_REQUEST_DELAY_SECONDS = 2
CDX_RETRY_SECONDS = (10, 30, 90, 270)
CDX_TIMEOUT_SECONDS = 120
VALIDATION_CONCURRENCY = 8
HARVEST_CHECK_SECONDS = 6 * 60 * 60
# idx-2d discovers Workday tenants from the same index. A validation read here fetches every
# posting's detail through the throttled production egress.
UNHARVESTED_KINDS = frozenset({"workday"})

_next_check = 0.0


def harvest_domains():
    """Public posting hosts of every harvested adapter. Read at call time, so a new adapter needs no edit here."""
    return list(dict.fromkeys([
        *(host for host, (kind, _, _) in PUBLIC_FEEDS.items() if kind not in UNHARVESTED_KINDS),
        *(domain for kind, adapter in ADAPTERS.items() if kind not in UNHARVESTED_KINDS
          for domain in adapter.search_domains),
    ]))


def _ndjson(body):
    return [json.loads(line) for line in body.splitlines()]


def _cdx_get(url, parse=json.loads):
    """Read and parse one index server reply. The server sometimes cuts a reply short, so a bad reply is retried."""
    for retry in (*CDX_RETRY_SECONDS, None):
        sleep(CDX_REQUEST_DELAY_SECONDS)
        try:
            return parse(source_http.read_response(Request(url, headers={"User-Agent": CDX_USER_AGENT}),
                                                   CDX_TIMEOUT_SECONDS))
        except HTTPError as error:
            if error.code == 404:
                return parse(b"")  # No captures.
            if error.code not in (429, 500, 502, 503, 504) or retry is None:
                raise
        except (OSError, ValueError):
            if retry is None:
                raise
        sleep(retry)


def cdx_urls(crawl, domain):
    """Yield every URL one crawl captured on a domain and its subdomains, as HTTPS."""
    api = f"{CDX_SERVER}/{crawl}-index?"
    query = {"url": domain, "matchType": "domain", "output": "json", "fl": "url"}
    pages = _cdx_get(api + urlencode({**query, "showNumPages": "true"}), lambda body: json.loads(body or b"{}"))
    for page in range(pages.get("pages", 0)):
        check_worker_stopping()
        for capture in _cdx_get(api + urlencode({**query, "page": page}), _ndjson):
            yield "https://" + capture["url"].split("://", 1)[-1]


def candidate_board(url):
    """Resolve a captured job or board URL to a supported board, through the same path users' links take."""
    try:
        kind, board_url = watchable_board(url)
    except ValueError:
        return None
    if kind in UNHARVESTED_KINDS:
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


def harvest(crawl):
    """Find boards in one crawl, validate the unknown ones with one read each, and return counts per kind."""
    boards = {}
    for domain in harvest_domains():
        for url in cdx_urls(crawl, domain):
            if board := candidate_board(url):
                boards.setdefault(board["url"], board)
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
        else:
            pending.append(board)
    pool = ThreadPoolExecutor(max_workers=VALIDATION_CONCURRENCY)
    try:
        reads = {pool.submit(copy_context().run, index_crawl.read_source, board): board for board in pending}
        for read in as_completed(reads):
            check_worker_stopping()
            board, outcome = reads[read], _outcome(read.exception())
            counts = report[board["kind"]]
            counts[outcome] += 1
            if outcome != "failed":
                with db(control=True) as conn:
                    rejection = None if outcome == "validated" else outcome
                    counts["new"] += index_store.record_harvested_board(conn, crawl, board, rejection)
    finally:
        pool.shutdown(cancel_futures=True)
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
    return _cdx_get(f"{CDX_SERVER}/collinfo.json")[0]["id"]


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
