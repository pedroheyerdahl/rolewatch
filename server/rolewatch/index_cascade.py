"""Find a run's openings in the shared index and hand new candidates to screening."""
import os
from itertools import batched

from psycopg.types.json import Jsonb

from . import graph, index_match, index_store, screening_runs, store
from .criteria import stage_brief
from .telemetry import OPENAI_QUOTA_ERROR

SAVE_BATCH_SIZE = 25


class ProfileChanged(RuntimeError):
    pass


def _assessment_version(posting, snapshot):
    material = store.screening_posting(store.normalize_screening_posting(posting))
    return store.assessment_version(material, snapshot, store.POLICY)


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


def workspace_settings():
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
    profile, settings = workspace_settings()
    brief = stage_brief(store.criteria_from(profile), "index_match")
    evidence = {}
    index_match.match(run["workspace_id"], brief, settings, evidence=evidence, limit=candidate_limit())
    candidates = evidence["postings"]
    # A candidate a daily dataset file left out is checked first by the next Workday run. Screening never waits for it.
    with store.db(control=True) as index:
        index_store.request_closure_checks(index, [row["id"] for row in candidates])
    snapshot = store.screening_profile(profile)
    triage_brief = stage_brief(store.criteria_from(profile), "title_triage")
    versions = {row["id"]: _assessment_version(row["posting"], snapshot) for row in candidates}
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
    saved = 0
    # Each batch holds only its own openings, so crawls and other accounts' searches wait seconds, not the whole save.
    for batch_refs in batched(refs, SAVE_BATCH_SIZE):
        with store.db(control=True) as index, store.db() as conn:
            store.check_run_cancelled(conn, run["id"], lock=True)
            batch = index_store.match_postings(index, batch_refs, lock=True)
            saved += len(batch)
            repaired = index_store.repair_split_links(
                conn, [row["id"] for row in batch], [store.posting_id(row["posting"]) for row in batch],
            )
            if batch:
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
                    # A job a watched board showed during this run is newer than the index's copy, whichever of the
                    # opening's postings represents it: link it and keep its aliases, never its text. A job this run
                    # saved from the index before a resume is not, and a job another open opening owns after a split
                    # is not this opening's.
                    if (read_now := conn.execute(f"""
                            SELECT j.id FROM run_postings r JOIN jobs j ON (j.workspace_id,j.id)=(r.workspace_id,r.job_id)
                            JOIN runs run ON (run.workspace_id,run.id)=(r.workspace_id,r.run_id)
                            WHERE r.run_id=%(run)s AND j.duplicate_of IS NULL AND EXISTS (
                                SELECT FROM job_sources s JOIN sources w ON (w.workspace_id,w.id)=(s.workspace_id,s.source_id)
                                WHERE (s.workspace_id,s.job_id)=(j.workspace_id,j.id) AND w.watched
                                  AND s.last_seen_at >= run.collection_started_at)
                              AND (j.posting->>'key'=%(key)s OR j.identity_keys && %(keys)s)
                              AND NOT ({store.INDEX_IDENTITY_CONFLICT})
                            ORDER BY j.posting->>'key'=%(key)s DESC, j.id LIMIT 1""",
                            {"run": run["id"], "key": posting["key"], "keys": sorted(aliases),
                             "opening": row["id"]}).fetchone()) is not None:
                        job_id = read_now["id"]
                        store.remember_identities(conn, job_id, sorted(aliases))
                        links.append((job_id, row["id"]))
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
    if not issue and saved != len(candidates):
        issue = "posting_changed"
    with store.db() as conn:
        store.check_run_cancelled(conn, run["id"], lock=True)
        screening_runs.save_run_step(conn, run["id"], "index_match", "Index matching", state="partial" if issue else "ok",
                                     seen=saved, category=issue)
