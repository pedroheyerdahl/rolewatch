"""Find a run's openings in the shared index and hand new candidates to screening."""
import os
from itertools import batched

from openai import APIError
from psycopg.types.json import Jsonb

from . import (graph, index_match, index_store, index_version, index_work, job_store, screening_runs, stops, store, title_triage,
               workspace_store)
from .criteria import criteria_from, stage_brief
from .paid_usage import PaidUsageLimit
from .telemetry import failure_reason

SAVE_BATCH_SIZE = 25


class ProfileChanged(RuntimeError):
    pass


def _assessment_version(posting, snapshot, conn):
    material = job_store.screening_posting(posting, conn=conn)
    return job_store.assessment_version(material, snapshot, job_store.POLICY)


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
        profile = workspace_store.profile_data(conn)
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
    """The undecided jobs of these openings whose current assessment already read the posting as it is now."""
    postings = {row["id"]: row["posting"] for row in candidates}
    if not postings:
        return {}
    with store.db() as conn:
        jobs = conn.execute("""
            SELECT j.opening_id,j.id AS job_id,j.ranked,j.current_version,j.company,j.posting->>'key' AS key,
                   j.posting->>'index_board_version' AS board_version
            FROM jobs j JOIN assessments a ON (a.workspace_id,a.version)=(j.workspace_id,j.current_version)
            WHERE j.opening_id=ANY(%s) AND a.state IN ('complete','queued','running') AND j.status='Not applied yet'
        """, (list(postings),)).fetchall()
        # The version names the Workday page state, as the save path computes it.
        return {job["opening_id"]: job for job in jobs if job["current_version"] == _assessment_version(
            job_store.as_job(postings[job["opening_id"]], job["key"]), snapshot, conn)}


def _rank_candidates(run, criteria, settings):
    try:
        postings, ranking_cut = index_match.match(run["workspace_id"], criteria, settings, limit=candidate_limit())
        return postings, "timeout" if ranking_cut else None
    except (APIError, PaidUsageLimit, TimeoutError) as error:
        reason = failure_reason(error)
        if not isinstance(error, PaidUsageLimit):
            stops.record_ranking_failure(run, reason)
        return [], reason


def live_run(run):
    profile, settings = workspace_settings()
    criteria = criteria_from(profile)
    candidates, rank_error = _rank_candidates(run, criteria, settings)
    ranked = {row["id"] for row in candidates if row["ranked"]}
    with store.db(control=True) as conn:
        # Prioritize closure checks on candidates missing from the daily Workday file. Screening never waits for them.
        index_store.request_closure_checks(conn, [row["id"] for row in candidates])
    snapshot = job_store.screening_profile(profile)
    triage_brief = stage_brief(criteria, "title_triage")
    reusable = _reusable_assessments(candidates, snapshot)
    due = [row["posting"]["title"] for row in candidates if row["id"] not in reusable]
    triage = _triage(due, triage_brief)
    skipped = triage.skipped if triage else set()
    refs = [(row["id"], row["version_id"]) for row in candidates]
    hydrated = 0
    matched_any = False
    # Each batch holds only its own openings, so crawls and other accounts' searches wait seconds, not the whole save.
    for batch_refs in batched(refs, SAVE_BATCH_SIZE):
        with store.db(control=True) as index, store.db() as conn:
            store.check_run_cancelled(conn, run["id"], lock=True)
            batch = index_work.match_postings(index, batch_refs, lock=True)
            if not batch:
                continue
            hydrated += len(batch)
            profile = workspace_store.profile_data(conn, lock=True)
            if (job_store.screening_profile(profile) != snapshot
                    or stage_brief(criteria_from(profile), "title_triage") != triage_brief):
                raise ProfileChanged
            newly_ranked, matched_jobs, queued, saved_jobs = [], [], 0, False
            for row in batch:
                known, ranks = reusable.get(row["id"]), row["id"] in ranked
                # Assessment identity can stay the same when a new board version or a company rename changes the card.
                if known and (known["company"], known["board_version"]) == (
                        row["posting"]["company"], row["posting"][index_version.INDEX_BOARD_VERSION]):
                    matched_jobs.append(known["job_id"])
                    if ranks and not known["ranked"]:
                        newly_ranked.append(known["job_id"])
                    continue
                if not known and row["posting"]["title"] in skipped:
                    continue
                job_id, inserted = job_store.ingest_posting(conn, row, profile, run["id"], ranked=ranks)
                if job_id:
                    matched_jobs.append(job_id)
                    queued += inserted
                    saved_jobs = True
            if newly_ranked:
                conn.execute("UPDATE jobs SET ranked=true WHERE id=ANY(%s)", (newly_ranked,))
            if run["requested"] and matched_jobs:
                screening_runs.prioritize_matched_assessments(conn, matched_jobs)
            if matched_jobs:
                matched_any = True
                screening_runs.record_run_progress(conn, run["id"], seen=len(matched_jobs), new_versions=queued,
                                                   inbox_changed=saved_jobs or bool(newly_ranked))

    issue = (triage.issue if triage else None) or ("posting_changed" if hydrated != len(candidates) else None)
    state = "error" if rank_error and not matched_any else "partial" if issue or rank_error else "ok"
    with store.db() as conn:
        store.check_run_cancelled(conn, run["id"], lock=True)
        screening_runs.save_run_step(conn, run["id"], "index_match", "Index matching", state=state,
                                     seen=hydrated, category=issue or ("timeout" if rank_error == "timeout" else None),
                                     error=rank_error)
