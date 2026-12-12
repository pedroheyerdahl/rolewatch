"""Find a run's openings in the shared index and hand new candidates to screening."""
import os
from itertools import batched

from openai import APIError
from psycopg.types.json import Jsonb

from . import graph, index_match, index_store, screening_runs, store, title_triage
from .criteria import stage_brief
from .paid_usage import PaidUsageLimit
from .telemetry import failure_reason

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
        blocked = [row["key"] for row in conn.execute("SELECT key FROM employer_exclusions")]
    return profile, graph.settings({"profile": {**profile, "blocked_employers": blocked}})


def _triage(titles, brief):
    if not titles or not title_triage_enabled() or not any(brief.values()):
        return None
    with store.db() as conn:
        saved = conn.execute("SELECT cache FROM index_match_title_triage").fetchone()
    result = title_triage.Triage(title_triage.ordered_brief(brief), saved["cache"] if saved else None).select(titles)
    with store.db() as conn:
        conn.execute("""INSERT INTO index_match_title_triage(cache) VALUES (%s)
                        ON CONFLICT (workspace_id) DO UPDATE SET cache=EXCLUDED.cache""",
                     (Jsonb(result.cache),))
    return result


def live_run(run, *, collection_failed=False):
    profile, settings = workspace_settings()
    criteria = store.criteria_from(profile)
    rank_error = None
    try:
        candidates = index_match.match(run["workspace_id"], criteria, settings, limit=candidate_limit())
    except (APIError, PaidUsageLimit, TimeoutError) as error:
        candidates = []
        rank_error = failure_reason(error)
    ranked = {row["id"] for row in candidates}
    with store.db() as conn:
        subscribed, watched, reposts = index_store.watched_ads(conn)
    with store.db(control=True) as conn:
        candidates.extend(index_store.match_postings(conn, [(id, version) for id, version in watched.items() if id not in ranked]))
        # Prioritize closure checks on candidates missing from the daily Workday file. Screening never waits for them.
        index_store.request_closure_checks(conn, [row["id"] for row in candidates])
    snapshot = store.screening_profile(profile)
    triage_brief = stage_brief(criteria, "title_triage")
    versions = {row["id"]: _assessment_version(row["posting"], snapshot) for row in candidates}
    with store.db() as conn:
        reusable = {row["version"]: row for row in conn.execute("""
            SELECT a.version,a.job_id,j.identity_keys,
                   ARRAY(SELECT x.opening_id FROM index_job_openings x
                         WHERE (x.workspace_id,x.job_id)=(j.workspace_id,j.id)) AS openings,
                   ARRAY(SELECT x.opening_id FROM index_job_openings x
                         WHERE (x.workspace_id,x.job_id)=(j.workspace_id,j.id) AND x.ranked) AS ranked
            FROM assessments a JOIN jobs j ON (j.workspace_id,j.id,j.current_version)=(a.workspace_id,a.job_id,a.version)
            WHERE a.version=ANY(%s) AND a.state IN ('complete','review','queued','running')
              AND j.duplicate_of IS NULL AND j.status='Not applied yet'
        """, (list(versions.values()),))}
    due = [row for row in candidates if versions[row["id"]] not in reusable]
    triage = _triage([row["posting"]["title"] for row in due], triage_brief)
    skipped = triage.skipped if triage else set()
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
                subscribed_ids = [row["id"] for row in batch if row["id"] in watched]
                watches = index_store.lock_watched_openings(conn, subscribed_ids) if subscribed_ids else []
                current_watches = {ad["opening_id"] for ad in watches}
                complete_reads = {(ad["opening_id"], ad["source_id"], ad["complete_read"]) for ad in watches}
                profile = store.profile_data(conn, lock=True)
                if (store.screening_profile(profile) != snapshot
                        or stage_brief(store.criteria_from(profile), "title_triage") != triage_brief):
                    raise ProfileChanged
                links, matched_jobs, queued = [], [], 0
                for row in batch:
                    if row["id"] not in ranked and row["id"] not in current_watches:
                        continue
                    posting = row["posting"]
                    aliases = set(row["identity_keys"])
                    known = reusable.get(versions[row["id"]])
                    # A previously linked identity can be counted as seen without refreshing the job.
                    if (known and known["job_id"] not in repaired and row["id"] in known["openings"]
                            and aliases.issubset(known["identity_keys"] or ())):
                        store.record_run_posting(conn, run["id"], known["job_id"], "reused")
                        if row["id"] in ranked and row["id"] not in known["ranked"]:
                            links.append((known["job_id"], row["id"], True))
                        matched_jobs.append(known["job_id"])
                        continue
                    if row["id"] not in current_watches and known is None and posting["title"] in skipped:
                        continue
                    current_reposts = [(ad, urls) for ad, urls, source, read in reposts.get(row["id"], ())
                                       if (row["id"], source, read) in complete_reads]
                    job_id, inserted, _ = store.ingest_posting(conn, posting, profile, run["id"], aliases=aliases, opening_id=row["id"],
                                                               reposts=current_reposts,
                                                               allow_new=known is not None or posting["title"] not in skipped,
                                                               claimed=matched_jobs)
                    if job_id:
                        links.append((job_id, row["id"], row["id"] in ranked))
                        matched_jobs.append(job_id)
                        queued += inserted
                if links:
                    with conn.cursor() as cursor:
                        cursor.executemany("""INSERT INTO index_job_openings AS x(job_id,opening_id,ranked) VALUES (%s,%s,%s)
                                              ON CONFLICT (workspace_id,job_id,opening_id) DO UPDATE SET ranked=true
                                              WHERE EXCLUDED.ranked AND NOT x.ranked""", links)
                if matched_jobs or repaired:
                    screening_runs.record_run_progress(conn, run["id"], seen=len(matched_jobs), new_versions=queued,
                                                       inbox_changed=bool(links or repaired))

    issue = ((triage.issue if triage else None) or ("posting_changed" if saved != len(candidates) else None)
             or ("watched_board_unread" if collection_failed else None))
    state = "error" if rank_error and not saved else "partial" if issue or rank_error else "ok"
    with store.db() as conn:
        store.check_run_cancelled(conn, run["id"], lock=True)
        if subscribed and index_store.retire_watched_sightings(conn):
            screening_runs.mark_inbox_changed(conn)
        screening_runs.save_run_step(conn, run["id"], "index_match", "Index matching", state=state,
                                     seen=saved, category=issue, error=rank_error)
