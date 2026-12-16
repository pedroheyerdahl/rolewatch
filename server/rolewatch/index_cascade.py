"""Find a run's openings in the shared index and hand new candidates to screening."""
import os
from itertools import batched

from openai import APIError
from psycopg.types.json import Jsonb

from . import graph, index_match, index_store, screening_runs, stops, store, title_triage
from .criteria import stage_brief
from .paid_usage import PaidUsageLimit
from .telemetry import OPENAI_QUOTA_ERROR, failure_reason

SAVE_BATCH_SIZE = 25


class ProfileChanged(RuntimeError):
    pass


def _assessment_version(posting, snapshot, conn):
    material = store.screening_posting(store.normalize_screening_posting(posting), conn=conn)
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
    result = title_triage.select_titles(titles, title_triage.ordered_brief(brief), saved["cache"] if saved else None)
    with store.db() as conn:
        conn.execute("""INSERT INTO index_match_title_triage(cache) VALUES (%s)
                        ON CONFLICT (workspace_id) DO UPDATE SET cache=EXCLUDED.cache""",
                     (Jsonb(result.cache),))
    return result


def _reusable_assessments(candidates, snapshot):
    """Find a current assessment and its link to this particular opening, if already linked."""
    if not candidates:
        return {}
    ids = [row["id"] for row in candidates]
    with store.db() as conn:
        # The version names the Workday page state, as the save path computes it.
        versions = [_assessment_version(row["posting"], snapshot, conn) for row in candidates]
        return {row["id"]: row for row in conn.execute("""
            SELECT c.id,a.job_id,j.identity_keys,x.opening_id IS NOT NULL AS linked,x.ranked
            FROM unnest(%s::bigint[],%s::text[]) c(id,version)
            JOIN assessments a ON a.version=c.version
            JOIN jobs j ON (j.workspace_id,j.id,j.current_version)=(a.workspace_id,a.job_id,a.version)
            LEFT JOIN index_job_openings x ON (x.workspace_id,x.job_id,x.opening_id)=(j.workspace_id,j.id,c.id)
            WHERE a.state IN ('complete','review','queued','running')
              AND j.duplicate_of IS NULL AND j.status='Not applied yet'
        """, (ids, versions))}


def _rank_candidates(run, criteria, settings):
    try:
        return index_match.match(run["workspace_id"], criteria, settings, limit=candidate_limit()), None
    except (APIError, PaidUsageLimit, TimeoutError) as error:
        reason = failure_reason(error)
        if not isinstance(error, PaidUsageLimit):
            stops.record_ranking_failure(run, reason)
        return [], reason


def live_run(run, *, collection_failed=False):
    profile, settings = workspace_settings()
    criteria = store.criteria_from(profile)
    candidates, rank_error = _rank_candidates(run, criteria, settings)
    ranked = {row["id"] for row in candidates}
    with store.db() as conn:
        subscribed, watched, reposts = index_store.watched_ads(conn)
    with store.db(control=True) as conn:
        candidates.extend(index_store.match_postings(conn, [(id, version) for id, version in watched.items() if id not in ranked]))
        # Prioritize closure checks on candidates missing from the daily Workday file. Screening never waits for them.
        index_store.request_closure_checks(conn, [row["id"] for row in candidates])
    snapshot = store.screening_profile(profile)
    triage_brief = stage_brief(criteria, "title_triage")
    reusable = _reusable_assessments(candidates, snapshot)
    due = [row["posting"]["title"] for row in candidates if row["id"] not in reusable]
    triage = _triage(due, triage_brief)
    skipped = triage.skipped if triage else set()
    refs = [(row["id"], row["version"]) for row in candidates]
    saved = 0
    # Each batch holds only its own openings, so crawls and other accounts' searches wait seconds, not the whole save.
    for batch_refs in batched(refs, SAVE_BATCH_SIZE):
        with store.db(control=True) as index, store.db() as conn:
            store.check_run_cancelled(conn, run["id"], lock=True)
            batch = index_store.match_postings(index, batch_refs, lock=True)
            if not batch:
                continue
            saved += len(batch)
            repaired = index_store.repair_split_links(
                conn, [row["id"] for row in batch], [store.posting_id(row["posting"]) for row in batch],
            )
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
                opening_id = row["id"]
                if opening_id not in ranked and opening_id not in current_watches:
                    continue
                known = reusable.get(opening_id)
                # A previously linked identity can be counted as seen without refreshing the job.
                if (known and known["job_id"] not in repaired and known["linked"]
                        and set(row["identity_keys"]).issubset(known["identity_keys"] or ())):
                    if opening_id in ranked and not known["ranked"]:
                        links.append((known["job_id"], opening_id, True))
                    matched_jobs.append(known["job_id"])
                    continue
                allow_new = known is not None or row["posting"]["title"] not in skipped
                if not allow_new and opening_id not in current_watches:
                    continue
                current_reposts = [(ad, urls) for ad, urls, source, read in reposts.get(opening_id, ())
                                   if (opening_id, source, read) in complete_reads]
                job_id, inserted = store.ingest_posting(
                    conn, row, profile, run["id"], reposts=current_reposts, claimed=matched_jobs,
                    allow_new=allow_new,
                )
                if job_id:
                    links.append((job_id, opening_id, opening_id in ranked))
                    matched_jobs.append(job_id)
                    queued += inserted
            if links:
                with conn.cursor() as cursor:
                    cursor.executemany("""INSERT INTO index_job_openings AS x(job_id,opening_id,ranked) VALUES (%s,%s,%s)
                                          ON CONFLICT (workspace_id,job_id,opening_id) DO UPDATE SET ranked=true
                                          WHERE EXCLUDED.ranked AND NOT x.ranked""", links)
            if run["requested"] and matched_jobs:
                screening_runs.prioritize_matched_assessments(conn, run["id"], matched_jobs)
            if matched_jobs or repaired:
                screening_runs.record_run_progress(conn, run["id"], seen=len(matched_jobs), new_versions=queued,
                                                   inbox_changed=bool(links or repaired))

    issue = ((triage.issue if triage else None) or ("posting_changed" if saved != len(candidates) else None)
             or ("watched_board_unread" if collection_failed else None))
    state = "error" if rank_error and not saved else "partial" if issue or rank_error else "ok"
    with store.db() as conn:
        store.check_run_cancelled(conn, run["id"], lock=True)
        # Cancellation locks the run before changing the inbox revision.
        if OPENAI_QUOTA_ERROR not in (rank_error, issue):
            screening_runs.resume_billing_screening(conn)
        if subscribed and index_store.retire_watched_sightings(conn):
            screening_runs.mark_inbox_changed(conn)
        screening_runs.save_run_step(conn, run["id"], "index_match", "Index matching", state=state,
                                     seen=saved, category=issue, error=rank_error)
