"""Run live index matching and the rank and eligibility shadow audit."""
import os
from concurrent.futures import CancelledError
from functools import partial
from itertools import batched
from time import monotonic

from psycopg import Error as DatabaseError
from psycopg.types.json import Jsonb

from . import graph, index_match, index_store, screening_runs, store
from .config import INDEX_WORKSPACE_ID
from .criteria import stage_brief
from .paid_usage import PaidUsageLimit, bind_provider_claim_check
from .telemetry import OPENAI_QUOTA_ERROR, event, failure_reason

SHADOW_WORKER_LOCK = 111942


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


def queue_shadow(run_id):
    try:
        with store.db() as conn:
            conn.execute("INSERT INTO index_matches(run_id) VALUES (%s) ON CONFLICT DO NOTHING", (run_id,))
    except DatabaseError as error:
        event("index_shadow_queue_failed", level="warn", reason=failure_reason(error), run_id=str(run_id))


def _profile():
    with store.db() as conn:
        profile = store.profile_data(conn)
        blocked = [row["name"] for row in conn.execute("SELECT name FROM employer_exclusions")]
    return profile, graph.settings({"profile": {**profile, "blocked_employers": blocked}})


def _triage(titles, profile, title_filter):
    if not titles or not title_triage_enabled():
        return set(), set(), {}
    brief = {field: sorted(values, key=str.casefold)
             for field, values in stage_brief(store.criteria_from(profile), "title_triage").items()}
    if not any(brief.values()):
        return set(), set(), {}
    with store.db() as conn:
        saved = conn.execute("SELECT cache FROM index_match_title_triage").fetchone()
    source = {"title_triage": saved["cache"] if saved else None}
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
    brief = stage_brief(store.criteria_from(profile), "index_match")
    evidence = {}
    index_match.match(run["workspace_id"], brief, settings, evidence=evidence, limit=candidate_limit())
    candidates = evidence["postings"]
    # A candidate a daily dataset file left out is checked first by the next Workday run. Screening never waits for it.
    with store.db(control=True) as index:
        index_store.request_closure_checks(index, [row["id"] for row in candidates])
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


def audit(workspace, labels, *, rank=True):
    """Use the current workspace brief to evaluate labeled openings against the shared index."""
    with store.bind_workspace(workspace):
        profile, settings = _profile()
    brief = stage_brief(store.criteria_from(profile), "index_match")
    started = monotonic()
    evidence = {}
    watched = labels["positive"] | labels["dismissed"]
    if rank:
        index_match.match(workspace, brief, settings, evidence=evidence, limit=max(index_match.SHADOW_CUTS),
                          watched=watched)
    else:
        evidence["check_drops"] = index_match.check_labels(watched, settings)
    return {
        **evidence, "positive": sorted(labels["positive"]), "dismissed": sorted(labels["dismissed"]),
        "latency_ms": round((monotonic() - started) * 1000),
    }


def _check_origin_access(workspace, conn):
    # The paid call is billed to the index workspace. Take the origin workspace's row lock
    # in the reservation transaction so an admin block and a new reservation serialize.
    conn.execute("SELECT set_config('rolewatch.workspace_id', %s, true)", (str(workspace),))
    access = conn.execute("SELECT blocked_at FROM rolewatch_control.workspaces WHERE id=%s FOR SHARE",
                          (workspace,)).fetchone()
    conn.execute("SELECT set_config('rolewatch.workspace_id', %s, true)", (str(store.current_workspace_id()),))
    if access is None or access["blocked_at"] is not None:
        raise store.WorkspaceBlocked


def shadow_tick():
    """Process one completed full search without occupying a collection or assessment slot."""
    if match_mode() != "shadow":
        return
    try:
        with store.db(control=True) as conn:
            conn.autocommit = True
            try:
                if conn.execute("SELECT pg_try_advisory_lock(%s) AS locked", (SHADOW_WORKER_LOCK,)).fetchone()["locked"]:
                    try:
                        _run_next_shadow(conn)
                    finally:
                        conn.execute("SELECT pg_advisory_unlock(%s)", (SHADOW_WORKER_LOCK,))
            finally:
                conn.autocommit = False
    except DatabaseError as error:
        event("index_shadow_persistence_failed", level="warn", reason=failure_reason(error))


def _run_next_shadow(conn):
    conn.execute("""UPDATE index_matches m SET report='{"state":"skipped"}'::jsonb FROM runs r
        WHERE (r.workspace_id,r.id)=(m.workspace_id,m.run_id) AND m.report IS NULL AND r.state IN ('cancelled','failed')""")
    run = conn.execute("""SELECT m.workspace_id,m.run_id FROM index_matches m
        JOIN runs r ON (r.workspace_id,r.id)=(m.workspace_id,m.run_id)
        JOIN rolewatch_control.workspaces w ON w.id=m.workspace_id
        WHERE m.report IS NULL AND r.state IN ('complete','partial') AND w.blocked_at IS NULL
        ORDER BY m.created_at LIMIT 1""").fetchone()
    if not run:
        return
    workspace, run_id = run["workspace_id"], run["run_id"]
    try:
        with store.bind_workspace(workspace), store.db() as scoped:
            labels = index_store.matching_labels(scoped)
        with store.bind_workspace(INDEX_WORKSPACE_ID), bind_provider_claim_check(partial(_check_origin_access, workspace)):
            report = {"state": "complete", **audit(workspace, labels)}
    except (CancelledError, store.WorkspaceBlocked):
        return
    except DatabaseError:
        raise
    except Exception as error:
        reason = error.reason if isinstance(error, PaidUsageLimit) else failure_reason(error)
        event("index_shadow_failed", level="warn", reason=reason, workspace_id=str(workspace), run_id=str(run_id))
        report = {"state": "failed", "reason": reason}
    conn.execute("UPDATE index_matches SET report=%s WHERE (workspace_id,run_id)=(%s,%s)",
                 (Jsonb(report), workspace, run_id))
