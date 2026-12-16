"""Find careers sources for requested companies and employers missed by the coverage audit."""
from collections import Counter, defaultdict
from concurrent.futures import CancelledError
from datetime import UTC, datetime
from urllib.parse import urlsplit

from . import exa_client, index_store
from .employer_names import employer_key
from .boards import ats_lead, board_identity
from .boards.common import host_of
from .config import INDEX_WORKSPACE_ID, exa_configured, source_discovery_daily_usd
from .index_harvest import boards_and_sites, candidate_board, register_boards, run_labeled, site_candidate
from .paid_usage import PaidUsageLimit, daily_budget
from .store import bind_workspace, check_worker_stopping, db
from .telemetry import event, failure_reason

BUDGET = "source_discovery"
# A day of discovery is recorded like a harvest, under this label and the UTC date.
DAY_PREFIX = "discovery-"
MISS_SAMPLES = ("audit",)
EMPLOYERS_PER_ROUND = 40
EMPLOYER_RESULTS = 10
# An employer whose lookup found nothing waits this many days, doubling with each lookup up to the maximum.
EMPLOYER_BACKOFF_DAYS = (2, 64)
# Job sites the index never reads. They fill employer searches with ads that are not the employer's own.
EXCLUDED_DOMAINS = ("linkedin.com", "indeed.com", "glassdoor.com")

def search(query):
    """Find a verified employer's careers source from public search leads."""
    payload = {"query": query, "numResults": EMPLOYER_RESULTS, "type": "auto",
               "excludeDomains": list(EXCLUDED_DOMAINS), "contents": {"extras": {"links": 100}}}
    reply = exa_client.post("search", payload, step="source_discovery_search")
    pages = [item for item in reply["results"] if isinstance(item, dict) and isinstance(item.get("url"), str)]
    links = [link for page in pages for link in ((page.get("extras") or {}).get("links") or ())
             if isinstance(link, str)]
    return pages, links


def _candidates(label, employer):
    query = f"{employer} careers"
    pages, links = search(query)
    urls = [page["url"] for page in pages]
    boards, listed = boards_and_sites(label, urls + links, urls)
    return {"query": query, "scope": "employer", "results": len(pages), "boards": boards, "listed": listed}


def _own_source(url):
    """The board or careers site a missed opening's own link names, if any. Reading it costs no search."""
    if board := candidate_board(url):
        return board
    return None if ats_lead(url) else site_candidate(urlsplit(url).hostname)


def _read_by_index(sources):
    """The URLs of the sources the index already reads an employer's own postings from: a board by its URL, a site by
    any job sitemap on its host that is not an aggregator's."""
    with db(control=True) as conn:
        known = index_store.employer_source_urls(conn)
    hosts = {host_of(url) for url in known}  # Without www., since a site's sitemaps may be registered on either.
    return {source["url"] for source in sources
            if board_identity(source["kind"], source["url"]) in known or (source["kind"] == "jsonld" and host_of(source["url"]) in hosts)}


def due_employers():
    """Employers to look up, one each and outside backoff: companies to cover that no registered source names, first, then
    bench misses at employers whose board or site the index does not read."""
    with db(control=True) as conn:
        wanted = index_store.uncovered_companies(conn)
        misses = index_store.coverage_misses(conn, MISS_SAMPLES)
        waiting = index_store.employers_waiting(conn)
    candidates = []
    for key, name in wanted:
        if key not in waiting:
            candidates.append({"key": key, "employer": name, "url": "", "own": None})
    for miss in misses:
        key = employer_key(miss.get("employer"))
        if key and key not in waiting:
            candidates.append({"key": key, "employer": miss["employer"], "url": miss["url"],
                               "own": _own_source(miss["url"])})
    read = _read_by_index(candidate["own"] for candidate in candidates if candidate["own"])
    # Where the index reads a miss's own source, that miss is a crawl failure, not a missing source, so the
    # employer's first other miss stands for it. A company to cover keeps its place and takes the first miss's link.
    employers = {}
    for candidate in candidates:
        if not (candidate["own"] and candidate["own"]["url"] in read):
            kept = employers.setdefault(candidate["key"], candidate)
            if not kept["url"]:
                kept.update(url=candidate["url"], own=candidate["own"])
    return list(employers.values())


def _register(label, boards, listed, report):
    counts, added = register_boards(label, boards, listed, "discovery")
    for kind, values in counts.items():
        report[kind].update(values)
    return added


def run_round(label, employers, report):
    """Run the searches in order, validate every candidate they name, and record what each search added. A source two
    searches name is credited to the first.

    Returns how many searches ran or failed for good, and why discovery stops: True when the budget or a daily limit
    is reached, the search error when Exa refuses further searches for now, else False."""
    done, attempted, stop, halted = [], 0, False, None
    for employer in employers:
        check_worker_stopping()
        try:
            done.append(_candidates(label, employer["employer"]))
            attempted += 1
        except exa_client.ExaError as error:
            if isinstance(limit := error.__cause__, PaidUsageLimit):
                event("source_discovery_stopped", reason=limit.reason)
                stop = True
                break
            if error.stop:
                # A rate limit or a key or credit problem. The day fails after this round and resumes at a later check.
                halted = error
                break
            event("source_discovery_search_failed", level="warn", reason=failure_reason(error))
            attempted += 1
    boards, listed = {}, set()
    for item in done:
        boards |= item["boards"]
        listed |= item["listed"]
    added = _register(label, boards, listed, report)
    with db(control=True) as conn:
        # Popping a board's count credits it to the first search that named it.
        index_store.record_discovery_searches(conn, [
            {"query": item["query"], "scope": item["scope"], "results": item["results"],
             "candidates": len(item["boards"]), "new_sources": sum(added.pop(url, 0) for url in item["boards"])}
            for item in done])
    report["searches"]["count"] += len(done)
    return attempted, halted or stop


def discover(label):
    """One day's discovery: resolve requested employers and audit misses within the budget.

    Exa refusing searches for now ends the day as failed, so a later check resumes it within the remaining budget."""
    report = defaultdict(Counter)
    employers = due_employers()
    for start in range(0, len(employers), EMPLOYERS_PER_ROUND):
        batch = employers[start:start + EMPLOYERS_PER_ROUND]
        # The board or site a miss's own link names is read first, since that is free. Only employers it does not
        # resolve cost a search for their careers page.
        urls = [employer["url"] for employer in batch if employer["url"]]
        _register(label, *boards_and_sites(label, urls, urls), report)
        read = _read_by_index(employer["own"] for employer in batch if employer["own"])
        unresolved = [employer for employer in batch if not (employer["own"] and employer["own"]["url"] in read)]
        searched, stop = run_round(label, unresolved, report)
        with db(control=True) as conn:
            index_store.record_employer_lookups(
                conn, [employer for employer in batch if employer not in unresolved] + unresolved[:searched],
                EMPLOYER_BACKOFF_DAYS)
        if isinstance(stop, Exception):
            raise stop
        if stop:
            return report
    return report


def run_day(label, dollars):
    """Run a day's discovery unless it finished or another worker runs it. Returns the report, or None when skipped."""
    def work():
        with bind_workspace(INDEX_WORKSPACE_ID), daily_budget(BUDGET, dollars):
            return {kind: dict(counts) for kind, counts in sorted(discover(label).items())}

    return run_labeled(label, work, "source_discovery_completed", lambda report: {
        "searches": report.get("searches", {}).get("count", 0)}, day=label)


def discovery_tick():
    """Resume today's discovery within the day's remaining budget."""
    dollars = source_discovery_daily_usd()
    if not dollars or not exa_configured():
        return
    try:
        run_day(f"{DAY_PREFIX}{datetime.now(UTC).date().isoformat()}", dollars)
    except CancelledError:
        return
    except exa_client.ExaError as error:
        event("source_discovery_paused", level="warn", reason=failure_reason(error))
    except Exception as error:
        event("source_discovery_failed", level="error", reason=failure_reason(error))
