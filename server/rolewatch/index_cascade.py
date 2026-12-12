"""Find a run's openings in the shared index and hand new candidates to screening."""
import os
from itertools import batched

from psycopg.types.json import Jsonb

from . import graph, index_match, index_store, screening_runs, store, title_triage
from .boards import ats_lead, board_identity
from .criteria import stage_brief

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


def live_run(run):
    profile, settings = workspace_settings()
    brief = stage_brief(store.criteria_from(profile), "index_match")
    evidence = {}
    index_match.match(run["workspace_id"], brief, settings, evidence=evidence, limit=candidate_limit())
    candidates = evidence["postings"]
    ranked = {row["id"] for row in candidates}
    with store.db() as conn:
        watched = index_store.watched_refs(conn)
        sources = index_store.watched_sources(conn)
    with store.db(control=True) as conn:
        candidates.extend(index_store.match_postings(conn, [ref for ref in watched if ref[0] not in ranked]))
        listings = index_store.watched_listings(conn, sources) if watched else {}
    # A candidate a daily dataset file left out is checked first by the next Workday run. Screening never waits for it.
    with store.db(control=True) as index:
        index_store.request_closure_checks(index, [row["id"] for row in candidates])
    watched_ids = {opening for opening, _ in watched}
    snapshot = store.screening_profile(profile)
    triage_brief = stage_brief(store.criteria_from(profile), "title_triage")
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
                        if row["id"] in ranked and row["id"] not in known["ranked"]:
                            links.append((known["job_id"], row["id"], True))
                        seen += 1
                        continue
                    if row["id"] not in watched_ids and known is None and posting["title"] in skipped:
                        continue
                    lead = ats_lead(posting["url"]) if row["id"] in watched_ids else None
                    board = board_identity(lead[0]["kind"], lead[0]["url"]) if lead else None
                    job_id, inserted, _ = store.ingest_posting(conn, posting, profile, run["id"], aliases=aliases, opening_id=row["id"],
                                                               listed_urls=listings.get(board),
                                                               allow_new=known is not None or posting["title"] not in skipped)
                    if job_id:
                        links.append((job_id, row["id"], row["id"] in ranked))
                        seen += 1
                        queued += inserted
                if links:
                    with conn.cursor() as cursor:
                        cursor.executemany("""INSERT INTO index_job_openings AS x(job_id,opening_id,ranked) VALUES (%s,%s,%s)
                                              ON CONFLICT (workspace_id,job_id,opening_id) DO UPDATE SET ranked=true
                                              WHERE EXCLUDED.ranked AND NOT x.ranked""", links)
                if seen:
                    screening_runs.record_run_progress(conn, run["id"], seen=seen, new_versions=queued, inbox_changed=bool(links))

    issue = triage.issue if triage else None
    if not issue and saved != len(candidates):
        issue = "posting_changed"
    with store.db() as conn:
        store.check_run_cancelled(conn, run["id"], lock=True)
        screening_runs.save_run_step(conn, run["id"], "index_match", "Index matching", state="partial" if issue else "ok",
                                     seen=saved, category=issue)
