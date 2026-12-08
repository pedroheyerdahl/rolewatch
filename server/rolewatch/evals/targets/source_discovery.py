"""Measure what a day of source discovery adds to the index at a given budget, against the coverage bench's misses.

A case is one budget over a frozen snapshot: the registry and recent rejections, the bench misses discovery starts
from, and the bench references the index missed. Each case runs a day of discovery live in its own database, reads every
source it added once, and counts the references those first reads hold."""
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from decimal import Decimal

from ... import config, index_crawl, index_store, source_discovery, store
from ...telemetry import failure_reason
from ..scorecard import completed
from .discovery_run import disposable_database
from .index_coverage import _location_agrees, reference_keys

HAS_IMPACT_GATE = False
STEPS = ("source_discovery_planner", "source_discovery_search")
READ_CONCURRENCY = 16


def cases(args):
    if args.mode != "live" or args.max_usd is None or args.dataset is None:
        raise ValueError("source_discovery runs live with --dataset and --max-usd. A reply cache would skip the "
                         "budget's reservations, so every arm pays for its own searches.")
    if not (config.model_configured() and config.exa_configured()):
        raise ValueError("Set the evaluation OPENAI_API_KEY and EXA_API_KEY.")
    snapshot = json.loads(args.dataset.read_text(encoding="utf-8"))
    for budget in snapshot["budgets"]:
        yield {"id": f"budget-{budget}", "group": "budget", "split": "test", "expected": {},
               "input": {"budget_usd": str(budget), "snapshot": snapshot}, "steps": STEPS,
               "providers": ("openai", "exa")}


def _seed(conn, snapshot):
    """The registry as it was, paused so only discovered sources are read, with its rejections and bench misses."""
    conn.cursor().executemany("""INSERT INTO rolewatch_index.sources (kind,url,employer,origin,state)
                                 VALUES (%(kind)s,%(url)s,%(kind)s,'harvest','paused') ON CONFLICT DO NOTHING""",
                              snapshot["registry"])
    conn.cursor().executemany("""INSERT INTO rolewatch_index.harvest_rejections (url,kind,reason,crawl,rejected_at)
                                 VALUES (%(url)s,%(kind)s,%(reason)s,'snapshot',%(rejected_at)s)
                                 ON CONFLICT DO NOTHING""", snapshot["rejections"])
    index_store.save_coverage_scorecard(conn, "user_finds", {"misses": snapshot["misses"]})


def _first_reads(sources):
    postings, failures = [], 0
    with ThreadPoolExecutor(max_workers=READ_CONCURRENCY) as pool:
        reads = [pool.submit(copy_context().run, index_crawl.read_source, dict(source)) for source in sources]
        for read in as_completed(reads):
            try:
                postings.append(read.result())
            except Exception as error:  # A source that fails its first read adds nothing to this measurement.
                failures += 1
                print(f"first read failed: {failure_reason(error)}")
    return postings, failures


def _found(ref, postings):
    keys, _ = reference_keys(ref)
    employer, title = ref["employer"].casefold(), ref["title"].casefold()
    return any(set(keys) & set(store.identity_keys(posting))
               or (posting.get("company", "").casefold() == employer and posting.get("title", "").casefold() == title
                   and _location_agrees(ref["location"], posting.get("location") or ""))
               for posting in postings)


def run(case):
    snapshot, budget = case["input"]["snapshot"], Decimal(case["input"]["budget_usd"])
    with disposable_database():
        with store.db(control=True) as conn:
            _seed(conn, snapshot)
        report = source_discovery.run_day("discovery-eval", budget)
        with store.db(control=True) as conn:
            added = conn.execute("""SELECT id, kind, url, employer AS name, aggregator FROM rolewatch_index.sources
                                    WHERE origin='discovery'""").fetchall()
            spent = conn.execute("SELECT COALESCE(sum(spent_dollars),0) AS dollars FROM rolewatch_control.daily_budgets"
                                 ).fetchone()["dollars"]
        reads, failed = _first_reads(added)
    postings = [posting for read in reads for posting in read]
    found = [ref for ref in snapshot["references"] if _found(ref, postings)]
    by_sample = {}
    for ref in snapshot["references"]:
        cell = by_sample.setdefault(ref["sample"], {"references": 0, "covered": 0})
        cell["references"] += 1
        cell["covered"] += ref in found
    return {"budget_usd": float(budget), "spent_usd": float(spent), "searches": report["searches"]["count"],
            "sources_added": len(added), "first_read_failed": failed,
            "sources_yielding": sum(bool(read) for read in reads), "openings": len(postings),
            "employers": len({posting.get("company", "").casefold() for posting in postings}),
            "misses_covered": by_sample, "added_by_kind": {kind: counts.get("new", 0) for kind, counts in report.items()
                                                           if kind != "searches"}}


def score(_case, output):
    return output


def summary(rows):
    rows = sorted((row for row in rows if completed(row)), key=lambda row: row["budget_usd"])
    arms = [{key: row[key] for key in ("budget_usd", "spent_usd", "searches", "sources_added", "sources_yielding",
                                        "openings", "employers", "misses_covered", "added_by_kind")}
            | {"usd_per_opening": row["spent_usd"] / row["openings"] if row["openings"] else None} for row in rows]
    for smaller, larger in zip(arms, arms[1:]):
        extra = larger["openings"] - smaller["openings"]
        larger["incremental_usd_per_opening"] = (larger["spent_usd"] - smaller["spent_usd"]) / extra if extra > 0 else None
    return {"arms": arms, "primary_errors": 0, "primary_denominator": 0, "secondary_errors": 0,
            "secondary_denominator": 0}


def markdown_details(report, _amount, _whole):
    lines = ["", "| Budget | Spent | Searches | Sources added | Yielding | Openings | Employers | Misses covered | "
                 "$ per opening |", "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |"]
    for arm in report["quality"]["arms"]:
        covered = ", ".join(f"{sample} {cell['covered']}/{cell['references']}"
                            for sample, cell in sorted(arm["misses_covered"].items()))
        per_opening = f"{arm['usd_per_opening']:.4f}" if arm["usd_per_opening"] is not None else "n/a"
        lines.append(f"| {arm['budget_usd']:.2f} | {arm['spent_usd']:.2f} | {arm['searches']} | {arm['sources_added']}"
                     f" | {arm['sources_yielding']} | {arm['openings']} | {arm['employers']} | {covered} | {per_opening} |")
    return lines
