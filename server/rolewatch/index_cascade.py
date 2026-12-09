"""Dispatch index candidates through title triage and screening, with an isolated shadow path."""
import os
from collections import Counter
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from contextvars import copy_context
from decimal import Decimal
from itertools import batched
from threading import Lock
from time import monotonic

from psycopg.types.json import Jsonb

from . import graph, index_match, index_store, screening_runs, store
from .config import INDEX_WORKSPACE_ID
from .criteria import stage_brief
from .paid_usage import PaidUsageLimit, bind_provider_claim_check, daily_budget, provider_cost_observer
from .telemetry import context, event, failure_reason

INDEX_SHADOW_BUDGET = "index_shadow"
INDEX_SHADOW_DAILY_USD = Decimal("15")
INDEX_SHADOW_DAILY_SCREENINGS = 1000
INDEX_SHADOW_CONCURRENCY = 4
SHADOW_WORKER_LOCK = 111942
SCREENING_ROUTE = "funnel"


def match_mode():
    mode = os.getenv("INDEX_MATCH_MODE", "off")
    if mode not in ("off", "shadow", "live"):
        raise ValueError("INDEX_MATCH_MODE must be off, shadow, or live")
    return mode


def candidate_limit():
    limit = int(os.getenv("MATCH_CANDIDATES", str(index_match.MATCH_CANDIDATES)))
    if limit < 1:
        raise ValueError("MATCH_CANDIDATES must be positive")
    return limit


def title_triage_enabled():
    setting = os.getenv("INDEX_TITLE_TRIAGE", "1")
    if setting not in ("0", "1"):
        raise ValueError("INDEX_TITLE_TRIAGE must be 0 or 1")
    return setting == "1"


@contextmanager
def measure():
    spend, unreported = Counter(), Counter()
    lock = Lock()
    started = monotonic()

    def observe(provider, cost, upper_bound):
        provider = provider.removeprefix(f"{INDEX_SHADOW_BUDGET}:")
        with lock:
            if cost is not None:
                spend[provider] += float(cost)
            if upper_bound:
                unreported[provider] += float(upper_bound)

    token = provider_cost_observer.set(observe)
    result = {}
    try:
        yield result
    finally:
        provider_cost_observer.reset(token)
        result.update(spend_usd=dict(spend), unreported_usd_upper_bound=dict(unreported),
                      latency_ms=round((monotonic() - started) * 1000))


def queue_shadow(conn, run_id, profile):
    conn.execute("""INSERT INTO index_matches(run_id,discovery) VALUES (%s,%s)
                    ON CONFLICT (workspace_id,run_id) DO NOTHING""",
                 (run_id, Jsonb({"context": profile_context(profile)})))


def record_discovery(conn, run_id, metrics):
    conn.execute("UPDATE index_matches SET discovery=discovery || %s WHERE run_id=%s", (Jsonb(metrics), run_id))


def record_discovery_screening(conn, task, metrics):
    conn.execute("""UPDATE index_matches m SET discovery_screening=discovery_screening || %s
        WHERE m.run_id=%s AND EXISTS (SELECT FROM discovery_leads l WHERE l.run_id=m.run_id AND l.job_id=%s
                                      AND l.state IN ('verified','known'))""",
                 (Jsonb([metrics]), task["run_id"], task["job_id"]))


@contextmanager
def record_shadow_metrics():
    try:
        with store.db() as conn:
            yield conn
    except Exception as error:
        event("index_shadow_metrics_failed", level="warn", reason=failure_reason(error))


def profile_context(profile):
    return store.assessment_version({}, store.screening_profile(profile), store.POLICY)


def _profile():
    with store.db() as conn:
        profile = store.profile_data(conn)
        blocked = [row["name"] for row in conn.execute("SELECT name FROM employer_exclusions")]
    return profile, graph.settings({"profile": {**profile, "blocked_employers": blocked}})


def _candidates(workspace, profile, settings, limit, *, evidence=None, positives=(), shadow=False):
    brief = stage_brief(store.criteria_from(profile), "index_match")
    evidence = {} if evidence is None else evidence
    with store.bind_workspace(INDEX_WORKSPACE_ID) if shadow else nullcontext():
        ids = index_match.match(workspace, brief, settings, evidence=evidence, positives=positives, limit=limit, snapshot=shadow)
    versions = evidence.pop("versions")
    with store.db(control=True) as conn:
        return index_store.match_postings(conn, [(opening, versions[opening]) for opening in ids])


def _triage(titles, profile, title_filter, *, shadow=False):
    if not titles or not title_triage_enabled():
        return set(), set(), {}
    brief = {field: sorted(values, key=str.casefold)
             for field, values in stage_brief(store.criteria_from(profile), "title_triage").items()}
    if not any(brief.values()):
        return set(), set(), {}
    with store.db() as conn:
        saved = conn.execute("SELECT cache FROM index_match_title_triage").fetchone()
    source = {"title_triage": saved["cache"] if saved else None}
    with store.bind_workspace(INDEX_WORKSPACE_ID) if shadow else nullcontext():
        dropped = title_filter(source, brief)(titles)
    known = (source["title_triage"] or {}).get("titles", {})
    # Board reads distinguish budget deferrals from failed batches, both without a saved decision.
    deferred = dropped - known.keys()
    with store.db() as conn:
        conn.execute("""INSERT INTO index_match_title_triage(cache) VALUES (%s)
                        ON CONFLICT (workspace_id) DO UPDATE SET cache=EXCLUDED.cache""",
                     (Jsonb(source["title_triage"]),))
    return dropped - deferred, deferred, source.get("title_triage_usage", {})


def live_run(run, title_filter):
    profile, settings = _profile()
    candidates = _candidates(run["workspace_id"], profile, settings, candidate_limit())
    snapshot = store.screening_profile(profile)
    versions = {
        row["id"]: store.assessment_version(
            store.screening_posting(store.normalize_screening_posting(row["posting"])), snapshot, store.POLICY,
        ) for row in candidates
    }
    with store.db() as conn:
        reusable = {row["version"]: row for row in conn.execute("""
            SELECT a.version,a.job_id,j.identity_keys,
                   ARRAY(SELECT x.opening_id FROM index_job_openings x
                         WHERE (x.workspace_id,x.job_id)=(j.workspace_id,j.id)) AS openings
            FROM assessments a JOIN jobs j ON (j.workspace_id,j.id,j.current_version)=(a.workspace_id,a.job_id,a.version)
            WHERE a.version=ANY(%s) AND a.state IN ('complete','review','queued','running')
              AND j.duplicate_of IS NULL AND j.status='Not applied yet'
        """, (list(versions.values()),))}
    due = [row for row in candidates if versions[row["id"]] not in reusable]
    dropped, deferred, _ = _triage([row["posting"]["title"] for row in due], profile, title_filter)
    for batch in batched(candidates, 25):
        with store.db() as conn:
            store.check_run_cancelled(conn, run["id"], lock=True)
            profile = store.profile_data(conn, lock=True)
            same_context = store.screening_profile(profile) == snapshot
            links, seen, queued = [], 0, 0
            for row in batch:
                posting = row["posting"]
                aliases = {key for key in row["identity_keys"] if not key.startswith("feed-lead:")}
                known = reusable.get(versions[row["id"]]) if same_context else None
                # A previously linked identity can be counted as seen without refreshing the job.
                if known and row["id"] in known["openings"] and aliases.issubset(known["identity_keys"] or ()):
                    store.record_run_posting(conn, run["id"], known["job_id"], "reused")
                    seen += 1
                    continue
                if known is None and posting["title"] in dropped | deferred:
                    continue
                job_id, inserted, _ = store.ingest_posting(conn, posting, profile, run["id"], aliases=aliases)
                if job_id:
                    links.append((job_id, row["id"]))
                    seen += 1
                    queued += inserted
            if links:
                with conn.cursor() as cursor:
                    cursor.executemany("""INSERT INTO index_job_openings(job_id,opening_id) VALUES (%s,%s)
                                          ON CONFLICT DO NOTHING""", links)
            if seen:
                screening_runs.record_run_progress(conn, run["id"], seen=seen, new_versions=queued, inbox_changed=bool(links))


def _history(conn, candidates, digest):
    if not candidates:
        return {}
    return {row["opening_id"]: row["outcome"] for row in conn.execute("""
        SELECT s.opening_id,s.outcome FROM index_match_screenings s
        JOIN unnest(%s::bigint[],%s::text[]) wanted(opening_id,version) USING (opening_id,version)
        WHERE s.context_digest=%s
    """, ([row["id"] for row in candidates], [row["version"] for row in candidates], digest))}


def _reserve_screenings(conn, run_id, count):
    today = store.SCREENING_DAY
    used = conn.execute(f"""SELECT COALESCE(sum(screening_attempts),0) AS n
                            FROM index_matches WHERE screening_day={today}""").fetchone()["n"]
    allowed = min(count, max(0, INDEX_SHADOW_DAILY_SCREENINGS - used))
    conn.execute(f"""UPDATE index_matches SET screening_attempts=
                       CASE WHEN screening_day={today} THEN screening_attempts ELSE 0 END + %s,
                       screening_day={today} WHERE run_id=%s""", (allowed, run_id))
    return allowed


def _dry_screen(screening_graph, row, profile):
    store.check_worker_stopping()
    profile_input = store.screening_envelope(store.normalize_screening_posting(row["posting"]), profile)
    # A shadow read can reuse existing facts. It never changes the facts available to live screening.
    attempt = graph.ScreeningAttempt(
        final=False,
        saved_facts=graph.FactStore(store.saved_posting_facts, lambda *_: None, lambda *_: nullcontext()),
    )
    with store.bind_workspace(INDEX_WORKSPACE_ID), measure() as metrics:
        try:
            output = screening_graph.invoke({"input": profile_input}, context=attempt)
        except CancelledError:
            raise
        except Exception as error:
            event("index_shadow_screen_failed", reason=failure_reason(error), level="warn")
            return row, None, metrics
    if any(issue.startswith("budget_") for issue in attempt.issues):
        return row, None, metrics
    return row, output["result"]["outcome"], metrics


def _screen_candidates(workspace, run_id, screening_graph, pending, profile, digest):
    completed = {}
    with ThreadPoolExecutor(max_workers=INDEX_SHADOW_CONCURRENCY) as pool:
        for batch in batched(pending, INDEX_SHADOW_CONCURRENCY):
            store.check_worker_stopping()
            with store.bind_workspace(workspace), store.db() as conn:
                if store.workspace_blocked(conn):
                    break
                allowed = _reserve_screenings(conn, run_id, len(batch))
            if not allowed:
                break
            tasks = [pool.submit(copy_context().run, _dry_screen, screening_graph, row, profile)
                     for row in batch[:allowed]]
            for future in tasks:
                row, outcome, metrics = future.result()
                completed[row["id"]] = {"outcome": outcome, **metrics}
            with store.bind_workspace(workspace), store.db() as conn, conn.cursor() as cur:
                cur.executemany("""INSERT INTO index_match_screenings(opening_id,version,context_digest,outcome)
                    VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                                [(row["id"], row["version"], digest, completed[row["id"]]["outcome"])
                                 for row in batch[:allowed] if completed[row["id"]]["outcome"] is not None])
    return completed


def _paths(found, mapped, candidates, examined):
    kept = set(candidates)
    both, ranked_out, check_dropped, absent = [], [], [], []
    for row in found:
        job = row["id"]
        indexed = mapped.get(job, ())
        if kept.intersection(indexed):
            both.append(job)
        elif not indexed:
            absent.append(job)
        elif any(str(opening) in examined for opening in indexed):
            check_dropped.append(job)
        else:
            ranked_out.append(job)
    return {"discovery_jobs": [row["id"] for row in found], "both": both,
            "discovery_only": {"ranked_out": ranked_out, "dropped_by_check": check_dropped, "not_in_index": absent},
            "index_only": sorted(kept - {opening for ids in mapped.values() for opening in ids})}


def shadow_run(workspace, run_id, discovery, title_filter, screening_graph):
    profile, settings = _profile()
    digest = profile_context(profile)
    if discovery["context"] != digest:
        return {"route": SCREENING_ROUTE, "state": "profile_changed"}
    found = discovery.pop("found")
    with store.db() as conn:
        mapped = index_store.discovery_openings(conn, found)
    positives = {opening for row in found if row["visible"] for opening in mapped.get(row["id"], ())}
    limit = candidate_limit()
    evidence = {}
    with measure() as matching:
        candidates = _candidates(workspace, profile, settings, limit, evidence=evidence,
                                 positives={opening for ids in mapped.values() for opening in ids}, shadow=True)
    with store.db() as conn:
        cached = _history(conn, candidates, digest)
        repeat = conn.execute("""SELECT EXISTS (SELECT FROM index_match_screenings
                                 WHERE context_digest=%s) AS repeat""", (digest,)).fetchone()["repeat"]
    due = [row for row in candidates if row["id"] not in cached]
    with measure() as triage:
        dropped, deferred, usage = _triage([row["posting"]["title"] for row in due], profile, title_filter, shadow=True)
    pending = [row for row in due if row["posting"]["title"] not in dropped | deferred]
    screening_started = monotonic()
    completed = _screen_candidates(workspace, run_id, screening_graph, pending, profile, digest)
    screening_ms = round((monotonic() - screening_started) * 1000)
    outcomes = []
    for row in candidates:
        opening = row["id"]
        info = {"opening_id": opening, "version": row["version"]}
        if opening in completed:
            info.update(completed[opening], stage="screened" if completed[opening]["outcome"] else "screening_failed")
        elif opening in cached:
            info.update(outcome=cached[opening], stage="reused")
        elif row["posting"]["title"] in dropped:
            info["stage"] = "title_dropped"
        elif row["posting"]["title"] in deferred:
            info["stage"] = "title_deferred"
        else:
            info["stage"] = "screening_deferred"
        outcomes.append(info)
    return {
        "route": SCREENING_ROUTE, "state": "complete", "cut": limit, "repeat": repeat,
        **evidence, "positives": sorted(positives), "candidates": outcomes,
        "paths": _paths(found, mapped, [row["id"] for row in candidates],
                        evidence["check_drops"]),
        "matching": matching, "screening_ms": screening_ms,
        "title_triage": {**triage, "usage": usage, "enabled": title_triage_enabled()},
        "discovery": {**discovery, "visible": sum(row["visible"] for row in found),
                      "assessed": sum(row["assessed"] for row in found)},
    }


def shadow_tick(title_filter, screening_graph):
    """Process one completed full search without occupying a collection or assessment slot."""
    if match_mode() != "shadow":
        return
    with store.db(control=True) as conn:
        conn.autocommit = True
        try:
            if conn.execute("SELECT pg_try_advisory_lock(%s) AS locked", (SHADOW_WORKER_LOCK,)).fetchone()["locked"]:
                try:
                    _run_next_shadow(conn, title_filter, screening_graph)
                finally:
                    conn.execute("SELECT pg_advisory_unlock(%s)", (SHADOW_WORKER_LOCK,))
        finally:
            conn.autocommit = False


def _run_next_shadow(conn, title_filter, screening_graph):
    run = conn.execute("""SELECT m.workspace_id,m.run_id,m.discovery,m.discovery_screening FROM index_matches m
        JOIN runs r ON (r.workspace_id,r.id)=(m.workspace_id,m.run_id)
        JOIN rolewatch_control.workspaces w ON w.id=m.workspace_id
        WHERE m.report IS NULL AND m.discovery ?& ARRAY['latency_ms','found'] AND r.state IN ('complete','partial') AND w.blocked_at IS NULL
        ORDER BY m.created_at LIMIT 1""").fetchone()
    if not run:
        return
    workspace, run_id = run["workspace_id"], run["run_id"]
    guard = graph.screening_call_guard.set(None)
    try:
        with (store.bind_workspace(workspace), bind_provider_claim_check(None),
              daily_budget(INDEX_SHADOW_BUDGET, INDEX_SHADOW_DAILY_USD, isolated=True),
              context(workspace_id=str(workspace), run_id=str(run_id))):
            discovery = run["discovery"] | {"screening": run["discovery_screening"]}
            report = shadow_run(workspace, run_id, discovery, title_filter, screening_graph)
    except CancelledError:
        return
    except PaidUsageLimit as error:
        if error.reason == f"budget_{INDEX_SHADOW_BUDGET}":
            return
        report = {"route": SCREENING_ROUTE, "state": "failed", "reason": error.reason}
    except Exception as error:
        event("index_shadow_failed", level="warn", reason=failure_reason(error))
        report = {"route": SCREENING_ROUTE, "state": "failed", "reason": failure_reason(error)}
    finally:
        graph.screening_call_guard.reset(guard)
    ranked = report.pop("ranked_openings", None)
    with store.bind_workspace(workspace), store.db() as scoped:
        scoped.execute("UPDATE index_matches SET report=%s,ranked_openings=%s WHERE run_id=%s",
                       (Jsonb(report), ranked, run_id))
