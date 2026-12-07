"""Search public employer feeds and transfer the selected result into a verified account."""
import re
from datetime import datetime, timedelta, timezone
from threading import Lock
from time import monotonic
from uuid import uuid4

from psycopg.types.json import Jsonb

from . import collector, screening_runs
from .boards import ats_lead, posting_employment
from .config import provider_call_limit
from .countries import COUNTRIES
from .criteria import criteria_from, quoted_pay_below_minimum, search_setup_error
from .store import (current_workspace_id, digest, enqueue_run, ingest_posting, profile_data, record_presence, save_profile)

# These are first-party careers feeds. A visitor never supplies a source URL.
BOARDS = (
    ("Canonical", "canonical"), ("Cloudflare", "cloudflare"), ("Datadog", "datadog"),
    ("GitLab", "gitlab"), ("Grafana Labs", "grafanalabs"), ("Stripe", "stripe"),
    ("Vercel", "vercel"), ("Wikimedia Foundation", "wikimedia"),
)
_lock = Lock()
_catalogue = ()
_refresh_after = 0.0
_preview_freshness = timedelta(minutes=5)
_country_codes = {name.casefold(): code for code, name in COUNTRIES["names"].items()}


def public_openings():
    global _catalogue, _refresh_after
    freshness = _preview_freshness.total_seconds()
    if monotonic() >= _refresh_after:
        if _lock.acquire(blocking=False):
            try:
                if monotonic() >= _refresh_after:
                    boards = [{"kind": "greenhouse", "name": name,
                               "url": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"}
                              for name, slug in BOARDS]
                    catalogue = []
                    for _, _, postings, _ in collector.collect_boards(
                        [(board, {}) for board in boards], lambda source: collector.collect(source, timeout=4),
                    ):
                        seen_at = datetime.now(timezone.utc).isoformat()
                        catalogue.extend({**posting, "_onboarding_seen_at": seen_at} for posting in postings)
                    _catalogue = tuple(catalogue)
                    _refresh_after = monotonic() + (freshness if _catalogue else 30)
            finally:
                _lock.release()
        elif monotonic() >= _refresh_after + freshness:
            raise RuntimeError("Employer boards are refreshing. Try again shortly.")
    if not _catalogue:
        raise RuntimeError("Employer boards couldn’t load. Try again shortly.")
    return _catalogue


def _words(value):
    return frozenset(re.findall(r"[^\W_]+", value.casefold()))


def _title_rank(title, targets):
    words = _words(title)
    ranks = [len(target) for target in targets if target and target <= words]
    return max(ranks, default=0)


def _canonical_location(posting, criteria):
    if posting["company"] != "Canonical":
        return 0
    # Canonical publishes these region labels as explicit choices in its board's location field.
    regions = COUNTRIES["regions"]
    remote_regions = {
        "americas": set(regions["AMERICAS"]),
        "emea": set(regions["EUROPE"]) | set(regions["AFRICA"]) | set(regions["WESTERN_ASIA"]),
        "apac": set(regions["ASIA"]) | set(regions["OCEANIA"]),
        "worldwide": COUNTRIES["names"],
    }
    selected = criteria["work_arrangements"]
    locations = []
    for label in posting["location"].casefold().split(";"):
        mode, _, place = label.strip().partition(" - ")
        if mode == "home based" and place in remote_regions:
            locations.append(2 if (not selected or "remote" in selected) and criteria["residence"] in remote_regions[place] else -1)
        elif mode == "office based" and selected == ["remote"]:
            locations.append(-1)
        else:
            locations.append(0)
    return max(locations, default=0)


def _remote_location(posting, criteria):
    # An exact "Remote, country" label identifies the remote hiring area, unlike a worksite.
    remote_allowed = not criteria["work_arrangements"] or "remote" in criteria["work_arrangements"]
    choices = []
    for label in posting.get("location_evidence", posting["location"]).split(" | "):
        prefix, separator, place = label.strip().casefold().partition(", ")
        if prefix != "remote" or not separator or (place != "worldwide" and place not in _country_codes):
            choices.append(0)
        else:
            fits = remote_allowed and (place == "worldwide" or _country_codes[place] == criteria["residence"])
            choices.append(2 if fits else -1)
    return max(choices, default=0)


def _fits_explicit_preferences(posting, criteria):
    employment = posting_employment(posting.get("raw") or {})
    if employment and criteria["employment_types"] and not set(employment["types"]).intersection(criteria["employment_types"]):
        return False
    workplace = posting.get("workplace")
    if workplace in ("remote", "hybrid", "onsite") and criteria["work_arrangements"] and workplace not in criteria["work_arrangements"]:
        return False
    cap = posting.get("salary_cap")
    minimum = criteria["salary_minimum"]
    if cap and minimum and cap["currency"] == criteria["pay_currency"] and quoted_pay_below_minimum(cap["annual_maximum"], minimum, posting["salary"]):
        return False
    # Free-form advertised places are evidence for screening, not country exclusions.
    return True


def search_openings(criteria, postings, *, profile_skills=()):
    targets = [_words(title) for title in criteria["titles"]]
    work = _words(" ".join(criteria["skills"]))
    experience = tuple(_words(skill) for skill in profile_skills if skill.strip())
    ranked = []
    for posting in postings:
        rank = _title_rank(posting["title"], targets)
        source_location = _canonical_location(posting, criteria) if rank else -1
        if rank and not source_location:
            source_location = _remote_location(posting, criteria)
        if rank and source_location >= 0 and _fits_explicit_preferences(posting, criteria):
            description = _words(posting.get("description", "")) if work or experience else frozenset()
            work_rank = len(work & description)
            experience_rank = sum(bool(skill and skill <= description) for skill in experience)
            ranked.append(((source_location, rank, work_rank, experience_rank), posting))
    ranked.sort(key=lambda result: result[0], reverse=True)
    distinct = {posting["key"]: posting for _, posting in reversed(ranked)}
    return list(reversed(distinct.values()))[:8]


def card(posting, criteria, *, profile_skills=()):
    title_words = _words(posting["title"])
    matching_titles = ((len(words), title) for title in criteria["titles"]
                       if (words := _words(title)) and words <= title_words)
    description = _words(posting.get("description", ""))
    matching_skills = [skill for skill in profile_skills if (words := _words(skill)) and words <= description]
    return {
        **{field: posting.get(field) for field in ("title", "company", "location", "salary")},
        "matched_title": max(matching_titles, key=lambda item: item[0], default=(0, None))[1],
        "matched_skills": matching_skills[:3],
    }


def save_results(conn, criteria, postings, profile_draft=None):
    identifier = uuid4()
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('rolewatch:onboarding-search'))")
    active = conn.execute("SELECT count(*) AS total FROM rolewatch_control.onboarding_searches "
                          "WHERE created_at>=now()-interval '1 hour'").fetchone()["total"]
    if active >= 250:
        return None
    snapshot = [
        {**posting, "_onboarding_seen_at": posting.get("_onboarding_seen_at", datetime.now(timezone.utc).isoformat()),
         "raw": {key: value for key, value in (posting.get("raw") or {}).items() if key != "content"}}
        for posting in postings
    ]
    conn.execute("""INSERT INTO rolewatch_control.onboarding_searches(id,criteria,postings,profile_draft)
                    VALUES (%s,%s,%s,%s)""", (identifier, Jsonb(criteria), Jsonb(snapshot),
                                              Jsonb(profile_draft) if profile_draft else None))
    return identifier


def reserve_preview_attempt(conn, operation, client_key):
    window, maximum = ("day", 3) if operation == "resume" else ("hour", 12)
    key = client_key if re.fullmatch(r"[0-9a-f]{64}", client_key) else "unknown"
    return conn.execute("""INSERT INTO rolewatch_control.onboarding_attempts AS usage
                           (window_start, operation, client_key, attempts)
                           VALUES (date_trunc(%s, now(), 'UTC'), %s, %s, 1)
                           ON CONFLICT (window_start, operation, client_key)
                           DO UPDATE SET attempts=usage.attempts+1
                           WHERE usage.attempts<%s RETURNING attempts""",
                        (window, operation, key, maximum)).fetchone() is not None


def expire_previews(conn):
    conn.execute("DELETE FROM rolewatch_control.onboarding_searches WHERE created_at < now()-interval '1 day'")
    conn.execute("DELETE FROM rolewatch_control.onboarding_attempts WHERE window_start < now()-interval '1 day'")


def reserve_resume_preview(conn):
    shared_limit = provider_call_limit("openai")
    if shared_limit is None:
        return False
    maximum = min(20, max(1, shared_limit // 10))
    conn.execute("SELECT pg_advisory_xact_lock(111919)")
    day = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date AS day").fetchone()["day"]
    paid = conn.execute("SELECT COALESCE(sum(calls),0) AS total FROM rolewatch_control.provider_usage "
                        "WHERE provider='openai' AND day=%s", (day,)).fetchone()["total"]
    maximum = min(maximum, shared_limit - paid)
    if maximum <= 0:
        return False
    return conn.execute("""INSERT INTO rolewatch_control.onboarding_resume_usage AS usage(day,calls)
                           VALUES (%s,1)
                           ON CONFLICT (day) DO UPDATE SET calls=usage.calls+1
                           WHERE usage.calls<%s RETURNING calls""", (day, maximum)).fetchone() is not None


def recheck_preview_postings(postings, created_at):
    cutoff = datetime.now(timezone.utc) - _preview_freshness
    boards = {}
    sightings = []
    for index, raw in enumerate(postings):
        if not (lead := ats_lead(raw["url"])):
            continue
        board, requisition = lead
        posting = {key: value for key, value in raw.items() if key != "_onboarding_seen_at"}
        seen_at = datetime.fromisoformat(raw["_onboarding_seen_at"]) if raw.get("_onboarding_seen_at") else created_at - _preview_freshness
        sightings.append((index, posting, board, requisition, seen_at))
        if seen_at <= cutoff:
            boards[board["url"]] = board
    checks = {}
    for board, _, current, failure in collector.collect_boards(
        [(board, {}) for board in boards.values()], lambda source: collector.collect(source, timeout=3),
    ):
        checks[board["url"]] = ({posting["key"]: posting for posting in current}, failure, datetime.now(timezone.utc))
    for index, posting, board, requisition, seen_at in sightings:
        rechecked = False
        closed_at = None
        if board["url"] in checks:
            current, failure, checked_at = checks[board["url"]]
            if latest := current.get(posting["key"]):
                posting, seen_at, rechecked = latest, checked_at, True
            elif failure is None or requisition in getattr(failure, "closed_requisitions", ()):
                closed_at = checked_at
        yield index, posting, board, requisition, seen_at, rechecked, closed_at


def claim_snapshot(conn, identifier):
    conn.execute("SELECT set_config('rolewatch.preview_id', %s, true)", (str(identifier),))
    result = conn.execute("""SELECT postings,claimed_by,opening_id,created_at
                             FROM rolewatch_control.onboarding_searches
                             WHERE id=%s AND created_at>=now()-interval '1 day'""",
                          (identifier,)).fetchone()
    if not result or result["claimed_by"] not in (None, current_workspace_id()):
        return None
    return result


def claim_results(conn, identifier, sightings, *, import_profile=True):
    workspace = current_workspace_id()
    conn.execute("SELECT set_config('rolewatch.preview_id', %s, true)", (str(identifier),))
    result = conn.execute("""SELECT criteria,claimed_by,opening_id,profile_draft
                             FROM rolewatch_control.onboarding_searches
                             WHERE id=%s AND created_at>=now()-interval '1 day' FOR UPDATE""",
                          (identifier,)).fetchone()
    if not result or result["claimed_by"] not in (None, workspace):
        return None
    if result["claimed_by"]:
        return {"opening_id": result["opening_id"]}
    profile = profile_data(conn, lock=True)
    saved = profile
    current = criteria_from(profile)
    if import_profile and search_setup_error(current):
        profile = {**profile, "criteria": {**current, **result["criteria"]}}
    if import_profile and result["profile_draft"] and not any(profile.get(field) for field in (
        "facts", "languages", "work_history", "education", "certifications", "resume",
    )):
        profile = {**profile, **result["profile_draft"]}
    if profile is not saved:
        save_profile(conn, profile)
    first = None
    if sightings:
        run_id = enqueue_run(conn, "search")
        seen_count = new_versions = 0
        for index, posting, board, requisition, seen_at, rechecked, closed_at in sightings:
            if index and closed_at:
                continue
            job_id, queued, _ = ingest_posting(conn, posting, profile, run_id)
            if job_id:
                if index == 0:
                    first = job_id
                seen_count += 1
                new_versions += queued
                source_id = digest(board["url"])[:20]
                record_presence(conn, source_id, [job_id], seen_at=seen_at, rechecked=rechecked)
                if closed_at:
                    conn.execute("""UPDATE job_sources SET on_board=false,last_check_present=false
                                    WHERE job_id=%s AND source_id=%s AND last_seen_at<=%s""",
                                 (job_id, source_id, closed_at))
                conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state,job_id)
                                VALUES (%s,%s,%s,'','onboarding:boards',%s,%s,%s,%s)
                                ON CONFLICT (workspace_id,run_id,url_key) DO NOTHING""",
                             (run_id, posting["url"], posting["title"], Jsonb(board), requisition,
                              "not_listed" if closed_at else "verified", job_id))
        conn.execute("UPDATE runs SET collection_started_at=now() WHERE id=%s", (run_id,))
        screening_runs.save_run_step(conn, run_id, "onboarding:boards", "Employer boards", seen=seen_count)
        screening_runs.record_run_progress(conn, run_id, seen=seen_count, new_versions=new_versions,
                                           inbox_changed=bool(seen_count))
        screening_runs.settle_run(conn, run_id, collected=True)
    if first and import_profile:
        conn.execute("UPDATE profile SET data=jsonb_set(data,'{onboarding_hidden}','true')")
    conn.execute("""UPDATE rolewatch_control.onboarding_searches
                    SET claimed_by=%s, opening_id=%s,postings='[]',profile_draft=NULL WHERE id=%s""",
                 (workspace, first, identifier))
    return {"opening_id": first}
