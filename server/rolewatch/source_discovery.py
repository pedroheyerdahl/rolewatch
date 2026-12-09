"""Grow the index's source registry every day within a dollar budget.

Discovery looks for places that publish jobs, never for jobs. It first looks up the employers the coverage bench
missed, then searches for boards on the supported ATS hosts and for employers' own careers sites, with queries a model
plans from what earlier searches added. Code turns every result into candidate boards and sites, and each candidate is
registered with origin discovery only after one read through its adapter, exactly as a harvest registers it."""
from collections import Counter, defaultdict
from concurrent.futures import CancelledError
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit

from langchain_core.exceptions import ModelRefusalError
from openai import LengthFinishReasonError
from pydantic import BaseModel, Field, ValidationError

from . import exa_client, index_store
from .boards import ats_lead
from .config import INDEX_WORKSPACE_ID, OPENAI_MODEL, exa_configured, model_configured, source_discovery_daily_usd
from .index_harvest import boards_in, candidate_board, harvest_domains, register_boards, site_candidate
from .paid_usage import PaidUsageLimit, daily_budget, invoke_openai, structured_model
from .store import bind_workspace, check_worker_stopping, db
from .telemetry import event, failure_reason

BUDGET = "source_discovery"
# A day of discovery is recorded like a harvest, under this label and the UTC date.
DAY_PREFIX = "discovery-"
CHECK_SECONDS = 10 * 60
PLANNER_MODEL = OPENAI_MODEL
QUERIES_PER_PLAN = 12
RESULTS_PER_QUERY = 100
# Earlier searches the planner sees, newest first, so it repeats what added sources and drops what did not.
PLAN_HISTORY = 150
PLAN_HISTORY_DAYS = 14
# Bench misses come first, because those openings are ones users or the audit already found.
MISS_SAMPLES = ("audit",)
EMPLOYERS_PER_ROUND = 40
EMPLOYER_RESULTS = 10
# An employer whose lookup found nothing waits this many days, doubling with each lookup up to the maximum.
EMPLOYER_BACKOFF_DAYS = (2, 64)
# Job sites the index never reads. They fill employer searches with ads that are not the employer's own.
EXCLUDED_DOMAINS = ("linkedin.com", "indeed.com", "glassdoor.com")
_next_check = 0.0

PROMPT = f"""You plan web searches that find places publishing job openings which a global job index does not read yet.
The index reads boards on applicant tracking systems (ATS) and employers' own careers sites. Every source a search
finds is read twice a day from then on, so a search that finds many new employers is worth far more than one that
finds jobs. Coverage is global: every country, language, industry, occupation, seniority, and employer size counts the
same. Small and mid-sized employers and non-English markets are where the index is thinnest.

You receive the index's sources by kind, recall by country from the latest coverage audit where one exists, and recent
searches with how many results, candidate sources, and new sources each produced.

Return up to {QUERIES_PER_PLAN} new searches. Each has a scope:
- "ats": the search runs only on the ATS hosts the index reads, so the query names the work and place, in the local
  language where that is not English, such as "Pflegefachkraft Stellenangebot München" or "vaga analista financeiro".
- "web": the search runs on the open web, minus the ATS hosts, to find employers' own careers or vacancies pages, such
  as "werken bij logistiek vacatures" or "careers page manufacturing company Ohio".

Write each query as the words a job page itself would contain. Prefer patterns whose earlier searches added new
sources, vary them across countries, occupations, industries, and languages, and drop patterns that added none.
Never repeat an earlier query. Return no searches when no pattern is likely to add sources."""


class SourceQuery(BaseModel):
    query: str = Field(min_length=3, max_length=200)
    scope: Literal["ats", "web"]


class SourcePlan(BaseModel):
    queries: list[SourceQuery] = Field(max_length=QUERIES_PER_PLAN)


def _name_key(name):
    return " ".join(name.casefold().split())


def plan_queries():
    """The source_discovery_planner step: the next searches, minus any already run."""
    with db(control=True) as conn:
        history = index_store.recent_discovery_searches(conn, timedelta(days=PLAN_HISTORY_DAYS), PLAN_HISTORY)
        payload = {"sources_by_kind": index_store.sources_by_kind(conn),
                   "recall_by_country": index_store.recall_by_country(conn),
                   "recent_searches": [dict(row) for row in history]}
    model = structured_model(PLANNER_MODEL, SourcePlan, PROMPT)
    try:
        plan = invoke_openai(model, PROMPT, payload, step="source_discovery_planner")
    except (ModelRefusalError, LengthFinishReasonError, ValidationError) as error:
        event("source_discovery_plan_failed", level="warn", reason=failure_reason(error))
        return []
    seen = {_name_key(row["query"]) for row in history}
    queries = []
    for item in plan.queries:
        if (key := _name_key(item.query)) not in seen:
            seen.add(key)
            queries.append({"query": item.query, "scope": item.scope})
    return queries


def search(query, scope, results):
    """The source_discovery_search step: the boards and sites one search names.

    An ATS search names boards by its result URLs. A web search also names the boards its pages link to, and its
    result hosts as sites to look for job sitemaps on. An employer search covers both, since an employer's careers
    page can be an ATS board or its own site."""
    payload = {"query": query, "numResults": results, "type": "auto"}
    if scope == "ats":
        payload["includeDomains"] = harvest_domains()
    else:
        excluded = EXCLUDED_DOMAINS if scope == "employer" else (*harvest_domains(), *EXCLUDED_DOMAINS)
        payload |= {"excludeDomains": list(excluded), "contents": {"extras": {"links": 100}}}
    reply = exa_client.post("search", payload, step="source_discovery_search")
    pages = [item for item in reply["results"] if isinstance(item, dict) and isinstance(item.get("url"), str)]
    links = [link for page in pages for link in ((page.get("extras") or {}).get("links") or ())
             if isinstance(link, str)]
    return pages, links


def _boards_named(label, urls, site_urls):
    """The boards the URLs name, and the hosts of site_urls off the ATS hosts as sites to look for job sitemaps on."""
    boards, listed = boards_in(urls, label)
    for url in site_urls:
        if not ats_lead(url) and (site := site_candidate(urlsplit(url).hostname)):
            boards.setdefault(site["url"], site)
    return boards, listed


def _candidates(label, query, scope, results):
    pages, links = search(query, scope, results)
    urls = [page["url"] for page in pages]
    boards, listed = _boards_named(label, urls + links, urls if scope != "ats" else ())
    return {"query": query, "scope": scope, "results": len(pages), "boards": boards, "listed": listed}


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
    hosts = {_site_host(url) for url in known}
    return {source["url"] for source in sources
            if source["url"] in known or (source["kind"] == "jsonld" and _site_host(source["url"]) in hosts)}


def _site_host(url):
    """A site's host without www., since a site's sitemaps may be registered on either."""
    return urlsplit(url).hostname.removeprefix("www.")


def due_employers():
    """Employers to look up, one each and outside backoff: preferred employers no registered source names, first, then
    bench misses at employers whose board or site the index does not read."""
    with db(control=True) as conn:
        preferred = index_store.unread_preferred_employers(conn)
        misses = index_store.coverage_misses(conn, MISS_SAMPLES)
        waiting = index_store.employers_waiting(conn)
    candidates = []
    for name in preferred:
        if (key := _name_key(name)) not in waiting:
            candidates.append({"key": key, "employer": name, "url": "", "own": None})
    for miss in misses:
        key = _name_key(miss.get("employer") or "")
        if key and key not in waiting:
            candidates.append({"key": key, "employer": miss["employer"], "url": miss["url"],
                               "own": _own_source(miss["url"])})
    read = _read_by_index(candidate["own"] for candidate in candidates if candidate["own"])
    # Where the index reads a miss's own source, that miss is a crawl failure, not a missing source, so the
    # employer's first other miss stands for it. A preferred employer keeps its place and takes the first miss's link.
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


def run_round(label, searches, report):
    """Run the searches in order, validate every candidate they name, and record what each search added. A source two
    searches name is credited to the first.

    Returns how many searches ran or failed for good, and why discovery stops: True when the budget or a daily limit
    is reached, the search error when Exa refuses further searches for now, else False."""
    done, attempted, stop, halted = [], 0, False, None
    for query, scope, results in searches:
        check_worker_stopping()
        try:
            done.append(_candidates(label, query, scope, results))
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
    """One day's discovery: employer lookups first, then planned searches, until the budget or the plan runs out.

    Exa refusing searches for now ends the day as failed, so a later check resumes it within the remaining budget."""
    report = defaultdict(Counter)
    employers = due_employers()
    for start in range(0, len(employers), EMPLOYERS_PER_ROUND):
        batch = employers[start:start + EMPLOYERS_PER_ROUND]
        # The board or site a miss's own link names is read first, since that is free. Only employers it does not
        # resolve cost a search for their careers page.
        urls = [employer["url"] for employer in batch if employer["url"]]
        _register(label, *_boards_named(label, urls, urls), report)
        read = _read_by_index(employer["own"] for employer in batch if employer["own"])
        unresolved = [employer for employer in batch if not (employer["own"] and employer["own"]["url"] in read)]
        searched, stop = run_round(label, [(f"{employer['employer']} careers", "employer", EMPLOYER_RESULTS)
                                           for employer in unresolved], report)
        with db(control=True) as conn:
            index_store.record_employer_lookups(
                conn, [employer for employer in batch if employer not in unresolved] + unresolved[:searched],
                EMPLOYER_BACKOFF_DAYS)
        if isinstance(stop, Exception):
            raise stop
        if stop:
            return report
    while True:
        try:
            queries = plan_queries()
        except PaidUsageLimit as error:
            event("source_discovery_stopped", reason=error.reason)
            return report
        if not queries:
            return report
        stop = run_round(label, [(item["query"], item["scope"], RESULTS_PER_QUERY) for item in queries], report)[1]
        if isinstance(stop, Exception):
            raise stop
        if stop:
            return report


def run_day(label, dollars):
    """Run a day's discovery unless it finished or another worker runs it. Returns the report, or None when skipped."""
    with db(control=True) as conn:
        if not index_store.claim_harvest(conn, label):
            return None
    started = monotonic()
    try:
        with bind_workspace(INDEX_WORKSPACE_ID), daily_budget(BUDGET, dollars):
            report = {kind: dict(counts) for kind, counts in sorted(discover(label).items())}
    except CancelledError:
        raise  # A stopped worker's day is taken over once its heartbeat is stale.
    except Exception:
        with db(control=True) as conn:
            index_store.finish_harvest(conn, label, None)
        raise
    with db(control=True) as conn:
        index_store.finish_harvest(conn, label, report)
    totals = sum((Counter(counts) for kind, counts in report.items() if kind != "searches"), Counter())
    event("source_discovery_completed", day=label, duration_ms=round((monotonic() - started) * 1000),
          searches=report.get("searches", {}).get("count", 0), **totals)
    return report


def discovery_tick():
    """Run today's discovery once. The worker calls this every few seconds, so it checks every few minutes, and a day
    that failed or stopped early resumes within the day's remaining budget."""
    global _next_check
    if monotonic() < _next_check:
        return
    _next_check = monotonic() + CHECK_SECONDS
    dollars = source_discovery_daily_usd()
    if not dollars or not (model_configured() and exa_configured()):
        return
    try:
        run_day(f"{DAY_PREFIX}{datetime.now(UTC).date().isoformat()}", dollars)
    except CancelledError:
        return
    except exa_client.ExaError as error:
        event("source_discovery_paused", level="warn", reason=failure_reason(error))
    except Exception as error:
        event("source_discovery_failed", level="error", reason=failure_reason(error))
