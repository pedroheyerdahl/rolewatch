"""Measure what a day of source discovery adds to the index at a given budget, against the coverage bench's misses.

A case uses one budget and a frozen registry, recent rejections, audit misses,
and held-out references. It crawls initial sources before running and crawling
any demand follow-ups within that same budget."""
from collections import Counter
import json
import os
from contextlib import contextmanager
from decimal import Decimal
from ipaddress import ip_address
from threading import BoundedSemaphore, Lock
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from ... import config, discovery_store, index_crawl, index_dedup, migrations, source_discovery, store
from ...criteria import criteria_from, search_setup_error
from ...index_coverage import lookup_all
from ...index_dedup import role_key
from ..scorecard import completed

HAS_IMPACT_GATE = False
# The crawl of discovered sources dedups and embeds what it saves, so those steps' settings shape the result too.
STEPS = ("source_discovery_planner", "source_discovery_search", "source_discovery_agent",
         "site_publisher", "index_dedup", "index_embedding")
_MIGRATION_LOCK = Lock()
# Each case holds its admin session and a pool of up to _POOL_CONNECTIONS, and the CLI runs up to 24 cases at once. Cap
# the databases open together so they fit PostgreSQL's default 100 connections.
_POOL_CONNECTIONS = 8
_OPEN_DATABASES = BoundedSemaphore(100 // (_POOL_CONNECTIONS + 1))


def cases(args):
    if args.mode != "live" or args.max_usd is None or args.dataset is None:
        raise ValueError("source_discovery runs live with --dataset and --max-usd. A reply cache would skip the "
                         "budget's reservations, so every arm pays for its own searches.")
    if not (config.model_configured() and config.exa_configured()):
        raise ValueError("Set OPENAI_API_KEY and EXA_API_KEY.")
    if not os.environ.get("ROLEWATCH_EVAL_DB_URL"):
        raise ValueError("Set ROLEWATCH_EVAL_DB_URL to a local PostgreSQL server that can create databases.")
    snapshot = json.loads(args.dataset.read_text(encoding="utf-8"))
    briefs = snapshot.get("search_briefs", {})
    if any(set(ref.get("matching_briefs", ())) - briefs.keys() for ref in snapshot["references"]):
        raise ValueError("Reference matching_briefs must name a case in search_briefs.")
    if briefs and not snapshot.get("public_titles"):
        raise ValueError("A demand comparison needs public_titles from the index snapshot.")
    for budget in snapshot["budgets"]:
        for strategy in ("employers", "demand") if briefs else ("employers",):
            yield {"id": f"{strategy}-{budget}", "group": "budget", "split": "test", "expected": {},
                   "input": {"budget_usd": str(budget), "snapshot": snapshot, "strategy": strategy}, "steps": STEPS,
                   "providers": ("openai", "exa")}


@contextmanager
def disposable_database():
    with _OPEN_DATABASES:
        yield from _disposable_database()


def _disposable_database():
    admin_url = os.environ["ROLEWATCH_EVAL_DB_URL"]
    database_name = f"rolewatch_eval_{uuid4().hex}"
    name = sql.Identifier(database_name)
    with psycopg.connect(admin_url, autocommit=True) as admin:
        if (address := admin.info.hostaddr) and not ip_address(address).is_loopback:
            raise ValueError("Source discovery requires a dedicated local PostgreSQL server.")
        # Baseline migration can grant a cluster-wide role even in a temporary database.
        if admin.execute("""SELECT 1 FROM pg_roles
            WHERE rolname='rolewatch_workspace' AND NOT pg_has_role(session_user, oid, 'SET')
        """).fetchone():
            raise ValueError("Source discovery cannot grant access to an existing workspace role. "
                             "Use a dedicated local PostgreSQL server.")
        admin.execute(sql.SQL("CREATE DATABASE {}").format(name))
        try:
            url = make_conninfo(admin_url, dbname=database_name, options="-c jit=off")
            with (store.connection_pool(max_size=_POOL_CONNECTIONS, conninfo=url) as pool,
                  store.bind_connection_pool(pool), store.bind_workspace(config.LOCAL_WORKSPACE_ID)):
                # Migrations can create the workspace role shared by every database on this server.
                with _MIGRATION_LOCK:
                    migrations.migrate(provision_local=True)
                yield
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(name))


def _seed(conn, snapshot):
    """Seed the registry, audit misses, and the saved search parameters from the frozen case."""
    for name, saved in snapshot.get("search_briefs", {}).items():
        criteria = criteria_from({"criteria": saved})
        if search_setup_error(criteria) or not criteria["titles"]:
            raise ValueError(f"Incomplete search brief {name}.")
        workspace_id = uuid4()
        conn.execute("""INSERT INTO rolewatch_control.workspaces (id,auth_subject,last_activity_at)
                        VALUES (%s,%s,now())""", (workspace_id, str(workspace_id)))
        conn.execute("INSERT INTO profile (workspace_id,data) VALUES (%s,%s)",
                     (workspace_id, Jsonb({"criteria": criteria})))
    conn.cursor().executemany("""INSERT INTO rolewatch_index.sources (kind,url,employer,origin,aggregator)
                                 VALUES (%(kind)s,%(url)s,%(kind)s,'harvest',%(aggregator)s) ON CONFLICT DO NOTHING""",
                              [{"aggregator": False} | row for row in snapshot["registry"]])
    conn.cursor().executemany("""INSERT INTO rolewatch_index.harvest_rejections (url,kind,reason,crawl,rejected_at)
                                 VALUES (%(url)s,%(kind)s,%(reason)s,'snapshot',%(rejected_at)s)
                                 ON CONFLICT DO NOTHING""", snapshot["rejections"])
    discovery_store.save_coverage_scorecard(conn, "audit", {"misses": snapshot["misses"]})


def _crawl(source_ids):
    """One crawl of the discovered sources through the worker's own path, its claim owner included, then the
    deduplication and embedding passes the worker runs on its own schedule, so openings and spend are counted as the index saves them."""
    if not source_ids:
        return {}
    run, totals = index_crawl.crawl_subset(source_ids=source_ids)
    if totals is None:
        raise RuntimeError(f"The crawl of the discovered sources failed (run {run['id']}).")
    return totals | index_dedup.dedup_new_openings(lambda: None) | {"embedded": index_crawl.embed_tick()}


def _exact_sources(conn, *, followup=False):
    return {row["source_id"] for row in conn.execute("""SELECT DISTINCT e.source_id
        FROM rolewatch_index.discovery_exact_postings e
        JOIN rolewatch_index.discovery_searches q ON q.id=e.search_id
        WHERE (q.parent_search_id IS NOT NULL)=%s""", (followup,))}


def run(case):
    snapshot, budget = case["input"]["snapshot"], Decimal(case["input"]["budget_usd"])
    strategy = case["input"].get("strategy", "demand")
    public_roles = {role_key(title) for title in snapshot.get("public_titles", ())} - {""}
    with disposable_database():
        with store.db(control=True) as conn:
            _seed(conn, snapshot)
        report = source_discovery.run_day("discovery-eval", budget, include_demand=strategy == "demand",
                                          public_roles=public_roles)
        with store.db(control=True) as conn:
            added = [row["id"] for row in conn.execute(
                "SELECT id FROM rolewatch_index.sources WHERE origin='discovery' AND state='active'")]
            exact = _exact_sources(conn)
        totals = Counter(_crawl(sorted(set(added) | exact)))
        if strategy == "demand":
            second = source_discovery.resume_day("discovery-eval", budget, public_roles=public_roles)
            with store.db(control=True) as conn:
                extra = [row["id"] for row in conn.execute(
                    """SELECT id FROM rolewatch_index.sources WHERE origin='discovery' AND state='active'
                       AND NOT (id=ANY(%s::bigint[]))""", (added,))]
                exact = _exact_sources(conn, followup=True)
            totals.update(_crawl(sorted(set(extra) | exact)))
            added.extend(extra)
            for kind, counts in second.items():
                report[kind] = dict(Counter(report.get(kind, {})) + Counter(counts))
        with store.db(control=True) as conn:
            # Discovery's own budget, and every paid call of the arm, including its dedup and embeddings.
            spent = conn.execute("""SELECT
                    (SELECT COALESCE(sum(spent_dollars),0) FROM rolewatch_control.daily_budgets
                     WHERE budget=%s) AS discovery,
                    (SELECT COALESCE(sum(COALESCE(estimated_dollars,0) + unreported_dollars),0)
                     FROM rolewatch_control.provider_usage) AS total""", (source_discovery.BUDGET,)).fetchone()
            saved = conn.execute("""SELECT count(*) AS openings, count(DISTINCT employer_key) AS employers,
                                           (SELECT count(*) FROM rolewatch_index.leads) AS leads,
                                           (SELECT count(*) FROM rolewatch_index.crawl_steps WHERE new_openings>0)
                                               AS yielding
                                    FROM rolewatch_index.openings WHERE state='open'""").fetchone()
            # The index here is a day old, so a find from earlier in the bench window counts if discovery now holds it.
            found = lookup_all(conn, [ref | {"found_at": None} for ref in snapshot["references"]],
                               include_openings=True)
    by_sample = {}
    demand_openings, demand_briefs = set(), set()
    for ref, result in zip(snapshot["references"], found):
        cell = by_sample.setdefault(ref["sample"], {"references": 0, "covered": 0})
        cell["references"] += 1
        cell["covered"] += result["found"]
        if (result.get("index_state") == "open" and result.get("matched_by") == "identity"
                and (matching := ref.get("matching_briefs"))):
            demand_openings.add(result["openings"][0])
            demand_briefs.update(matching)
    return {"strategy": strategy, "budget_usd": float(budget), "spent_usd": float(spent["total"]),
            "discovery_usd": float(spent["discovery"]),
            "searches": report.get("searches", {}).get("count", 0), "sources_added": len(added),
            "sources_failed": totals.get("failed_sources", 0), "sources_yielding": saved["yielding"],
            "openings": saved["openings"], "leads": saved["leads"], "employers": saved["employers"],
            "misses_covered": by_sample, "demand_openings": len(demand_openings),
            "demand_briefs_reached": len(demand_briefs), "added_by_kind": {kind: counts.get("new", 0) for kind, counts in report.items()
                                                           if kind != "searches"}}


def score(_case, output):
    return output


def summary(rows):
    rows = sorted((row for row in rows if completed(row)), key=lambda row: (row["budget_usd"], row.get("strategy", "")))
    arms = []
    previous = {}
    for row in rows:
        count, spent = row.get("demand_openings"), row["spent_usd"]
        arm = {key: row.get(key) for key in ("strategy", "budget_usd", "spent_usd", "discovery_usd", "searches",
                                            "sources_added", "sources_yielding", "openings", "leads", "employers",
                                            "misses_covered", "demand_openings", "demand_briefs_reached", "added_by_kind")}
        arm["usd_per_opening"] = spent / row["openings"] if row["openings"] else None
        arm["demand_openings_per_usd"] = count / spent if count is not None and spent else None
        if (smaller := previous.get(arm["strategy"])) and (extra := arm["openings"] - smaller["openings"]) > 0:
            arm["incremental_usd_per_opening"] = (spent - smaller["spent_usd"]) / extra
        previous[arm["strategy"]] = arm
        arms.append(arm)
    return {"arms": arms, "primary_errors": 0, "primary_denominator": 0, "secondary_errors": 0,
            "secondary_denominator": 0}


def markdown_details(report, _amount, _whole):
    lines = ["", "| Strategy | Budget | Spent (discovery) | Searches | Sources added | Yielding | Openings | Leads | Employers | Misses covered | "
                 "$ per opening | Relevant openings | Briefs reached | Relevant openings per $ |",
                 "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: |"]
    for arm in report["quality"]["arms"]:
        covered = ", ".join(f"{sample} {cell['covered']}/{cell['references']}"
                            for sample, cell in sorted(arm["misses_covered"].items()))
        per_opening = f"{arm['usd_per_opening']:.4f}" if arm["usd_per_opening"] is not None else "n/a"
        rate = arm["demand_openings_per_usd"]
        rate_text = f"{rate:.2f}" if rate is not None else "n/a"
        lines.append(f"| {arm['strategy'] or 'historical'} | {arm['budget_usd']:.2f} | {arm['spent_usd']:.2f} ({arm['discovery_usd']:.2f}) | {arm['searches']} | {arm['sources_added']}"
                     f" | {arm['sources_yielding']} | {arm['openings']} | {arm['leads']} | {arm['employers']} | {covered} | {per_opening} | "
                     f"{arm['demand_openings']} | {arm['demand_briefs_reached']} | {rate_text} |")
    return lines
