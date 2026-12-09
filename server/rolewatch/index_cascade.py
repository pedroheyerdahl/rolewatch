"""Dispatch index candidates through title triage and screening, with an isolated shadow path."""
import os
from collections import Counter
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from contextvars import copy_context
from decimal import Decimal
from functools import partial
from itertools import batched
from threading import Lock
from time import monotonic

from psycopg import Error as DatabaseError
from psycopg.types.json import Jsonb

from . import graph, index_match, index_store, screening_runs, store
from .config import INDEX_WORKSPACE_ID
from .criteria import stage_brief
from .paid_usage import (PaidUsageLimit, bind_provider_claim_check, provider_budget, provider_cost_observer,
                         stop_total_budget, total_budget_stopped)
from .telemetry import OPENAI_QUOTA_ERROR, context, event, failure_reason

INDEX_SHADOW_BUDGET = "index_shadow"
INDEX_SHADOW_TOTAL_USD = Decimal("15")
SHADOW_CAP = f"budget_{INDEX_SHADOW_BUDGET}"
INDEX_SHADOW_DAILY_SCREENINGS = 1000
INDEX_SHADOW_CONCURRENCY = 4
SHADOW_WORKER_LOCK = 111942
SCREENING_ROUTE = "funnel"


class ProfileChanged(RuntimeError):
    pass


def _assessment_version(posting, snapshot):
    material = store.screening_posting(store.normalize_screening_posting(posting))
    return store.assessment_version(material, snapshot, store.POLICY)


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


def queue_shadow(conn, run_id):
    conn.execute("""INSERT INTO index_matches(run_id,discovery) VALUES (%s,%s)
                    ON CONFLICT (workspace_id,run_id) DO NOTHING""",
                 (run_id, Jsonb({"context": profile_context(store.profile_data(conn))})))


def record_discovery(conn, run_id, metrics):
    conn.execute("UPDATE index_matches SET discovery=discovery || %s WHERE run_id=%s", (Jsonb(metrics), run_id))


def record_discovery_screening(conn, task, metrics):
    conn.execute("""UPDATE index_matches m SET discovery_screening=discovery_screening || %s
        WHERE m.run_id=%s AND EXISTS (SELECT FROM discovery_leads l WHERE l.run_id=m.run_id AND l.job_id=%s
                                      AND l.state IN ('verified','known'))""",
                 (Jsonb([metrics]), task["run_id"], task["job_id"]))


def record_shadow_metrics(write, *args):
    try:
        with store.db() as conn:
            write(conn, *args)
    except Exception as error:
        event("index_shadow_metrics_failed", level="warn", reason=failure_reason(error))


def profile_context(profile):
    return store.assessment_version({}, store.screening_profile(profile), store.POLICY)


def _profile():
    with store.db() as conn:
        profile = store.profile_data(conn)
        blocked = [row["name"] for row in conn.execute("SELECT name FROM employer_exclusions")]
    return profile, graph.settings({"profile": {**profile, "blocked_employers": blocked}})


def _candidates(workspace, profile, settings, limit, *, evidence=None, discovery=None):
    brief = stage_brief(store.criteria_from(profile), "index_match")
    evidence = {} if evidence is None else evidence
    with store.bind_workspace(INDEX_WORKSPACE_ID) if discovery is not None else nullcontext():
        index_match.match(workspace, brief, settings, evidence=evidence, limit=limit, discovery=discovery)
    return evidence.pop("postings")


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
    return dropped - deferred, deferred, source.get("title_triage_usage", {}) | {
        "deferred_reason": source.get("triage_deferred"),
        "billing_blocked": source.get("triage_billing_blocked", False),
    }


def live_run(run, title_filter):
    profile, settings = _profile()
    candidates = _candidates(run["workspace_id"], profile, settings, candidate_limit())
    snapshot = store.screening_profile(profile)
    triage_brief = stage_brief(store.criteria_from(profile), "title_triage")
    versions = {
        row["id"]: _assessment_version(row["posting"], snapshot) for row in candidates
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
    dropped, deferred, usage = _triage([row["posting"]["title"] for row in due], profile, title_filter)
    refs = [(row["id"], row["version"]) for row in candidates]
    with store.db(control=True) as index:
        current = index_store.match_postings(index, refs, lock=True)
        with store.db() as conn:
            store.check_run_cancelled(conn, run["id"], lock=True)
            repaired = index_store.repair_split_links(
                conn, [row["id"] for row in current], [store.posting_id(row["posting"]) for row in current],
            )
        for batch in batched(current, 25):
            with store.db() as conn:
                store.check_run_cancelled(conn, run["id"], lock=True)
                profile = store.profile_data(conn, lock=True)
                if (store.screening_profile(profile) != snapshot
                        or stage_brief(store.criteria_from(profile), "title_triage") != triage_brief):
                    raise ProfileChanged
                links, seen, queued = [], 0, 0
                for row in batch:
                    posting = row["posting"]
                    aliases = set(row["identity_keys"])
                    known = reusable.get(versions[row["id"]])
                    # A previously linked identity can be counted as seen without refreshing the job.
                    if (known and known["job_id"] not in repaired and row["id"] in known["openings"]
                            and aliases.issubset(known["identity_keys"] or ())):
                        store.record_run_posting(conn, run["id"], known["job_id"], "reused")
                        seen += 1
                        continue
                    if known is None and posting["title"] in dropped | deferred:
                        continue
                    job_id, inserted, _ = store.ingest_posting(conn, posting, profile, run["id"], aliases=aliases, opening_id=row["id"])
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

    issue = OPENAI_QUOTA_ERROR if usage.get("billing_blocked") else usage.get("deferred_reason")
    if issue or len(current) != len(candidates):
        with store.db() as conn:
            store.check_run_cancelled(conn, run["id"], lock=True)
            screening_runs.save_run_step(conn, run["id"], "index_match", "Index matching", state="partial",
                                         category=issue or "posting_changed")


def _history(conn, versions):
    if not versions:
        return {}
    return {row["opening_id"]: row for row in conn.execute("""
        SELECT s.opening_id,s.outcome,s.run_id,s.metrics FROM index_match_screenings s
        JOIN unnest(%s::bigint[],%s::text[]) wanted(opening_id,assessment_version) USING (opening_id,assessment_version)
    """, (list(versions), list(versions.values())))}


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
    attempt = graph.saved_screening_attempt(final=False, defer_on_limit=True)
    with store.bind_workspace(INDEX_WORKSPACE_ID), measure() as metrics:
        try:
            output = screening_graph.invoke({"input": profile_input}, context=attempt)
        except (CancelledError, DatabaseError, store.WorkspaceBlocked):
            raise
        except PaidUsageLimit as error:
            return row, {"stage": "screening_deferred", "reason": error.reason}, metrics
        except Exception as error:
            event("index_shadow_screen_failed", reason=failure_reason(error), level="warn")
            return row, {"stage": "screening_failed"}, metrics
    if cap := next((issue for issue in attempt.issues if issue.startswith(SHADOW_CAP)), None):
        return row, {"stage": "screening_deferred", "reason": cap}, metrics
    return row, {"stage": "screened", "outcome": output["result"]["outcome"]}, metrics


def _add_metrics(previous, current):
    return {
        "latency_ms": previous.get("latency_ms", 0) + current["latency_ms"],
        **{key: dict(Counter(previous.get(key, {})) + Counter(current.get(key, {})))
           for key in ("spend_usd", "unreported_usd_upper_bound")},
    }


def _screen_candidates(run_id, screening_graph, pending, profile, outcomes):
    with ThreadPoolExecutor(max_workers=INDEX_SHADOW_CONCURRENCY) as pool:
        for batch in batched(pending, INDEX_SHADOW_CONCURRENCY):
            store.check_worker_stopping()
            with store.db() as conn:
                if store.workspace_blocked(conn):
                    raise store.WorkspaceBlocked
                allowed = _reserve_screenings(conn, run_id, len(batch))
            if not allowed:
                break
            tasks = [pool.submit(copy_context().run, _dry_screen, screening_graph, row, profile)
                     for row in batch[:allowed]]
            saved, deferred, database_error = [], False, None
            for future in tasks:
                try:
                    row, result, metrics = future.result()
                except DatabaseError as error:
                    database_error = error
                    continue
                outcome = outcomes[row["id"]]
                merged_metrics = _add_metrics(outcome, metrics)
                outcome.update(result, **merged_metrics)
                deferred |= result["stage"] == "screening_deferred"
                if result["stage"] == "screened":
                    saved.append((row["id"], outcome["assessment_version"], result["outcome"], run_id, Jsonb(merged_metrics)))
            if saved:
                with store.db() as conn, conn.cursor() as cur:
                    cur.executemany("""INSERT INTO index_match_screenings(opening_id,assessment_version,outcome,run_id,metrics)
                        VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", saved)
            if database_error is not None:
                raise database_error
            if deferred:
                break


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


def _prepare_shadow(workspace, discovery, profile, settings, digest):
    limit = candidate_limit()
    evidence = {}
    with measure() as matching:
        candidates = _candidates(workspace, profile, settings, limit, evidence=evidence, discovery=discovery)
    found = discovery.pop("found")
    discovery.pop("decided")
    decided = set(evidence.pop("decided_openings"))
    mapped = evidence.pop("discovery_openings")
    already_decided = {row["id"] for row in found
                       if mapped.get(row["id"]) and decided.issuperset(mapped[row["id"]])}
    found = [row for row in found if row["id"] not in already_decided]
    mapped = {job: [opening for opening in openings if opening not in decided] for job, openings in mapped.items()}
    positives = {opening for row in found if row["visible"] for opening in mapped.get(row["id"], ())}
    snapshot = store.screening_profile(profile)
    versions = {row["id"]: _assessment_version(row["posting"], snapshot) for row in candidates}
    with store.db() as conn:
        repeat = conn.execute("""SELECT EXISTS (SELECT FROM index_matches
                                 WHERE discovery->>'context'=%s AND report->>'state'='complete') AS repeat""",
                              (digest,)).fetchone()["repeat"]
    outcomes = []
    for row in candidates:
        opening = row["id"]
        outcomes.append({"opening_id": opening, "version": row["version"],
                         "assessment_version": versions[opening], "stage": "title_deferred"})
    return {
        "route": SCREENING_ROUTE, "cut": limit, "repeat": repeat,
        **evidence, "positives": sorted(positives), "candidates": outcomes,
        "paths": _paths(found, mapped, [row["id"] for row in candidates], evidence["check_drops"])
                 | {"already_decided": sorted(already_decided)},
        "matching": matching,
        "discovery": {**discovery, "visible": sum(row["visible"] for row in found),
                      "assessed": sum(row["assessed"] for row in found)},
    }, candidates


def shadow_run(workspace, run_id, discovery, title_filter, screening_graph, previous):
    profile, settings = _profile()
    digest = profile_context(profile)
    if discovery["context"] != digest:
        return (previous or {"route": SCREENING_ROUTE}) | {"state": "profile_changed"}
    if previous and "candidates" in previous:
        report = previous
        refs = [(row["opening_id"], row["version"]) for row in report["candidates"]
                if row["stage"] in ("title_deferred", "screening_deferred")]
        with store.db(control=True) as conn:
            candidates = index_store.match_postings(conn, refs)
    else:
        report, candidates = _prepare_shadow(workspace, discovery, profile, settings, digest)
    outcomes = {row["opening_id"]: row for row in report["candidates"]}
    deferred_stages = ("title_deferred", "screening_deferred")
    with store.db() as conn:
        saved = _history(conn, {opening: outcome["assessment_version"] for opening, outcome in outcomes.items()
                                if outcome["stage"] in deferred_stages})
    available = {row["id"] for row in candidates}
    for opening, outcome in outcomes.items():
        if kept := saved.get(opening):
            outcome.pop("reason", None)
            same_run = kept["run_id"] == run_id
            outcome.update(outcome=kept["outcome"], stage="screened" if same_run else "reused")
            if same_run:
                outcome.update(kept["metrics"])
                report["screening_interrupted"] = True
        elif opening not in available and outcome["stage"] in deferred_stages:
            outcome["stage"] = "posting_changed"

    due = [row for row in candidates if outcomes[row["id"]]["stage"] == "title_deferred"]
    with measure() as triage:
        dropped, deferred, usage = _triage([row["posting"]["title"] for row in due], profile, title_filter, shadow=True)
    for row in due:
        title, outcome = row["posting"]["title"], outcomes[row["id"]]
        if title in dropped:
            outcome["stage"] = "title_dropped"
        elif title not in deferred:
            outcome["stage"] = "screening_deferred"
    if due or "title_triage" not in report:
        old_triage = report.get("title_triage", {})
        old_usage = old_triage.get("usage", {})
        usage_totals = {key: value + old_usage.get(key, 0) for key, value in usage.items() if isinstance(value, int)}
        report["title_triage"] = _add_metrics(old_triage, triage) | {
            "usage": dict(old_usage, **usage_totals), "enabled": title_triage_enabled(),
        }

    pending = [row for row in candidates if outcomes[row["id"]]["stage"] == "screening_deferred"]
    screening_started = monotonic()
    if usage.get("deferred_reason") != SHADOW_CAP:
        _screen_candidates(run_id, screening_graph, pending, profile, outcomes)
    report["screening_ms"] = report.get("screening_ms", 0) + round((monotonic() - screening_started) * 1000)
    if usage.get("deferred_reason") == SHADOW_CAP or any(
            row["stage"] == "screening_deferred" and row.get("reason") == SHADOW_CAP for row in outcomes.values()):
        report["state"] = "budget_exhausted"
    elif any(row["stage"] in ("title_deferred", "screening_deferred") for row in outcomes.values()):
        report["state"] = "pending_screening"
    else:
        report["state"] = "complete"
    return report


def _check_origin_access(workspace, conn):
    # The paid call is billed to the index workspace. Take the origin workspace's row lock
    # in the reservation transaction so an admin block and a new reservation serialize.
    conn.execute("SELECT set_config('rolewatch.workspace_id', %s, true)", (str(workspace),))
    access = conn.execute("SELECT blocked_at FROM rolewatch_control.workspaces WHERE id=%s FOR SHARE",
                          (workspace,)).fetchone()
    conn.execute("SELECT set_config('rolewatch.workspace_id', %s, true)", (str(store.current_workspace_id()),))
    if access is None or access["blocked_at"] is not None:
        raise store.WorkspaceBlocked


def shadow_tick(title_filter, screening_graph):
    """Process one completed full search without occupying a collection or assessment slot."""
    if match_mode() != "shadow":
        return
    try:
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
    except DatabaseError as error:
        event("index_shadow_persistence_failed", level="warn", reason=failure_reason(error))


def _run_next_shadow(conn, title_filter, screening_graph):
    conn.execute("""UPDATE index_matches m SET report='{"state":"skipped"}'::jsonb FROM runs r
        WHERE (r.workspace_id,r.id)=(m.workspace_id,m.run_id) AND m.report IS NULL
          AND (r.state IN ('cancelled','failed')
               OR (r.state IN ('complete','partial') AND NOT m.discovery ?& ARRAY['latency_ms','found','decided']))""")
    if total_budget_stopped(conn, INDEX_WORKSPACE_ID, INDEX_SHADOW_BUDGET):
        return
    run = conn.execute(f"""SELECT m.workspace_id,m.run_id,m.discovery,m.discovery_screening,m.report FROM index_matches m
        JOIN runs r ON (r.workspace_id,r.id)=(m.workspace_id,m.run_id)
        JOIN rolewatch_control.workspaces w ON w.id=m.workspace_id
        WHERE (m.report IS NULL OR m.report->>'state'='pending_screening')
          AND (m.retry_day IS NULL OR m.retry_day<={store.SCREENING_DAY})
          AND r.state IN ('complete','partial') AND w.blocked_at IS NULL
        ORDER BY m.created_at LIMIT 1""").fetchone()
    if not run:
        return
    workspace, run_id = run["workspace_id"], run["run_id"]
    guard = graph.screening_call_guard.set(None)
    try:
        with (store.bind_workspace(workspace), bind_provider_claim_check(partial(_check_origin_access, workspace)),
              provider_budget(INDEX_SHADOW_BUDGET, INDEX_SHADOW_TOTAL_USD, total=True),
              context(workspace_id=str(workspace), run_id=str(run_id))):
            discovery = run["discovery"] | {"screening": run["discovery_screening"]}
            report = shadow_run(workspace, run_id, discovery, title_filter, screening_graph, run["report"])
    except (CancelledError, store.WorkspaceBlocked):
        return
    except PaidUsageLimit as error:
        if error.reason == SHADOW_CAP:
            state = "budget_exhausted"
        elif error.work_deferred or error.reason == f"{SHADOW_CAP}_pending":
            state = "pending_screening"
        else:
            state = "failed"
        report = {"route": SCREENING_ROUTE, "state": state, "reason": error.reason}
    except DatabaseError:
        raise
    except Exception as error:
        event("index_shadow_failed", level="warn", reason=failure_reason(error))
        report = {"route": SCREENING_ROUTE, "state": "failed", "reason": failure_reason(error)}
    finally:
        graph.screening_call_guard.reset(guard)
    ranked = report.pop("ranked_openings", None)
    exhausted = report["state"] == "budget_exhausted"
    with conn.transaction():
        if exhausted:
            stop_total_budget(conn, INDEX_WORKSPACE_ID, INDEX_SHADOW_BUDGET)
        conn.execute(f"""UPDATE index_matches SET report=%s,ranked_openings=COALESCE(%s,ranked_openings),
                         retry_day=CASE WHEN %s THEN {store.SCREENING_DAY} + 1 END
                         WHERE (workspace_id,run_id)=(%s,%s)""",
                     (Jsonb(report), ranked, report["state"] == "pending_screening", workspace, run_id))
    if exhausted:
        event("index_shadow_budget_exhausted", level="warn", reason=SHADOW_CAP,
              workspace_id=str(workspace), run_id=str(run_id))
