"""Persist discovery leads and verify them against employer sources."""
from collections import defaultdict
from concurrent.futures import CancelledError
from time import monotonic
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from . import screening_runs
from .boards import DETAIL_BOARDS, ats_identity_key, ats_lead, canonical_ats_url, is_jobgether_repost_board, posting_key
from .boards.common import host_of
from .collector import PartialBoardRead, collect, collect_boards
from .config import DISCOVERY_MAX_INSPECTIONS
from .criteria import WORK_BRIEF_FIELDS, criteria_from
from .exa_client import ContentsError, ContentsResponseTooLarge, ExaError, get_live_pages
from .paid_usage import PaidUsageLimit
from .store import (APPLICATION_STAGES, RETRYABLE_ASSESSMENT_STATES, TRACKED_BOARD_RECHECK, UNWATCHED_BOARD_RECHECK,
                    check_run_cancelled, db, digest, ingest_posting, lead_suppression, lock_board_for_write,
                    profile_data, record_absences, record_presence, record_requisition_absences, remember_identities,
                    unwatched_board_recheck_candidates, web_source_id)
from .telemetry import ERROR_DETAIL_LIMIT, OPENAI_QUOTA_ERROR, failure_reason, source_failure_category
from .web_postings import verify_pages

LEADS_PER_BATCH = 10
OPEN_WEB_RECHECK = "Open web recheck"
_PAGE_INSPECTIONS = "agent:pages"


def _save_leads(conn, run_id, query, leads, *, from_agent=False):
    for lead in leads:
        board, requisition = ats_lead(lead["url"]) or (None, None)
        suppressed = lead_suppression(conn, lead["url"], board["name"] if board else "")
        state = "excluded" if suppressed else "pending"
        if not suppressed and not board and lead.get("hn_id") is not None:
            state = "candidate"
        if from_agent and not suppressed:
            native = ats_identity_key(posting_key(board["kind"], board["url"], requisition)) if board else None
            # Stop at a qualifying URL match before scanning jobs for a native alias.
            known = conn.execute("""SELECT 1 FROM (
                SELECT id FROM jobs WHERE duplicate_of IS NULL
                    AND url_key=url_digest(%(url)s) AND url=%(url)s
                UNION ALL
                SELECT job_id FROM discovery_leads
                    WHERE url_key=url_digest(%(url)s) AND url=%(url)s
                UNION ALL
                SELECT id FROM jobs WHERE duplicate_of IS NULL AND %(native)s::text IS NOT NULL
                    AND identity_keys @> ARRAY[%(native)s]::text[]
            ) candidate
            JOIN LATERAL (
                SELECT 1 FROM jobs j LEFT JOIN assessments a ON a.version=j.current_version
                WHERE j.id=candidate.id AND j.duplicate_of IS NULL
                  AND (j.status<>'Not applied yet' OR (a.state<>ALL(%(retryable)s) AND EXISTS (
                    SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board)))
                LIMIT 1
            ) known ON true LIMIT 1""",
                {"url": lead["url"], "native": native, "retryable": list(RETRYABLE_ASSESSMENT_STATES)}).fetchone()
            if known:
                state = "known"
            elif not board or lead.get("needs_offer_match"):
                state = "candidate"
        conn.execute(
            """INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state,hn_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (workspace_id,run_id,url_key) DO UPDATE
               SET state='pending', error=NULL, failure_category=NULL
               WHERE excluded.state='pending' AND (discovery_leads.state='candidate'
                 OR (%s AND discovery_leads.state IN ('unverified','board_unavailable')))""",
            (run_id, lead["url"], lead["title"], lead["highlight"], query,
             Jsonb(board) if board else None, requisition, state, lead.get("hn_id"),
             lead.get("verified_web", False)),
        )


def save_discovery(conn, run_id, step, leads, *, from_agent=False):
    check_run_cancelled(conn, run_id, lock=True)
    step_id = step["step_id"]
    query = step_id if from_agent or step_id.startswith("preferred:") else step["name"]
    _save_leads(conn, run_id, query, leads, from_agent=from_agent)
    screening_runs.save_run_step(conn, run_id, **step)
    screening_runs.refresh_discovery_seen(conn, run_id)


def remaining_inspections(conn, run_id, limit):
    step = conn.execute("SELECT payload FROM run_steps WHERE run_id=%s AND step_id=%s",
                        (run_id, _PAGE_INSPECTIONS)).fetchone()
    return max(0, limit - step["payload"].get("inspected", 0)) if step else limit


def _queue_board_rechecks(conn, run_id, query, leads):
    if leads:
        with conn.cursor() as cursor:
            cursor.executemany("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state)
                VALUES (%s,%s,%s,'',%s,%s,%s,'pending') ON CONFLICT (workspace_id,run_id,url_key) DO NOTHING""",
                [(run_id, url, title, query, Jsonb(board), req) for url, (title, board, req) in leads.items()])
        screening_runs.refresh_discovery_seen(conn, run_id)


def prepare_tracked_board_rechecks(run_id):
    """Queue exact reads and return tracked requisition keys for the watched board refresh."""
    with db() as conn:
        check_run_cancelled(conn, run_id, lock=True)
        jobs = conn.execute("""SELECT id,url,title,company,identity_keys FROM jobs
            WHERE duplicate_of IS NULL AND status=ANY(%s)""", (list(APPLICATION_STAGES),)).fetchall()
        if not jobs:
            return {}
        boards = {row["url"]: row["watched"] for row in conn.execute("SELECT url,watched FROM sources")}
        openings = {}
        for job in jobs:
            if not (lead := ats_lead(job["url"])):
                continue
            board, req = lead
            board["name"] = job["company"]
            openings[job["id"], board["url"], req] = (job["url"], job["title"], board)

        # A verified replacement can stay open after the saved requisition closes.
        for row in conn.execute("""SELECT DISTINCT ON (l.job_id,l.board->>'url',l.requisition)
                l.job_id,l.url,l.board,l.requisition,j.title
            FROM discovery_leads l JOIN jobs j ON j.id=l.job_id JOIN runs r ON r.id=l.run_id
            WHERE l.job_id=ANY(%s) AND l.board IS NOT NULL AND l.requisition IS NOT NULL
              AND l.state IN ('verified','known')
            ORDER BY l.job_id,l.board->>'url',l.requisition,r.created_at DESC,l.url""",
            ([job["id"] for job in jobs],)):
            openings.setdefault((row["job_id"], row["board"]["url"], row["requisition"]),
                                (row["url"], row["title"], row["board"]))

        leads, job_ids, source_ids = {}, [], []
        watched_keys = defaultdict(set)
        identities = defaultdict(set)
        for (job_id, board_url, req), (url, title, board) in openings.items():
            watched = boards.get(board_url)
            if watched is False:
                continue
            source_id = digest(board_url)[:20]
            job_ids.append(job_id)
            source_ids.append(source_id)
            key = posting_key(board["kind"], board_url, req)
            identities[job_id].add(ats_identity_key(key))
            if watched:
                watched_keys[source_id].add(key)
            else:
                leads[url] = (title, board, req)
        # Earlier releases could save replacement requisitions only in discovery history.
        for job in jobs:
            if missing := identities[job["id"]].difference(job["identity_keys"] or ()):
                remember_identities(conn, job["id"], sorted(missing))
        if job_ids:
            # Attach the exact saved listing before either collection path can confirm its absence.
            conn.execute("""INSERT INTO job_sources(job_id,source_id,on_board)
                            SELECT job_id,source_id,false FROM unnest(%s::text[],%s::text[]) AS links(job_id,source_id)
                            ON CONFLICT (workspace_id,job_id,source_id) DO NOTHING""", (job_ids, source_ids))
        _queue_board_rechecks(conn, run_id, TRACKED_BOARD_RECHECK, leads)
        return watched_keys


def queue_board_rechecks(run_id):
    with db() as conn:
        check_run_cancelled(conn, run_id, lock=True)
        rows = unwatched_board_recheck_candidates(conn, run_id)
        # Use each board's saved requisition, including when the job now links elsewhere.
        leads = {}
        for row in rows:
            url, board = row["url"], row["board"]
            if url in leads or digest(board["url"])[:20] != row["source_id"]:
                continue
            if lead_suppression(conn, url, row["company"]):
                continue
            leads[url] = (row["title"], board, row["requisition"])
            if len(leads) == 10:
                break
        _queue_board_rechecks(conn, run_id, UNWATCHED_BOARD_RECHECK, leads)


def verify_web_leads(run_id, stop_failure=None, *, urls=None, deadline=None,
                     inspection_limit=DISCOVERY_MAX_INSPECTIONS, company_step_id=None):
    with db() as conn:
        if not company_step_id:
            stop_failure = conn.execute("""SELECT error,category FROM run_steps
                WHERE run_id=%s AND stop ORDER BY position LIMIT 1""", (run_id,)).fetchone()
        step_id = company_step_id or _PAGE_INSPECTIONS
        steps = {step["step_id"]: step for step in conn.execute("""SELECT step_id,name,state,seen,error,category,stop,payload
            FROM run_steps WHERE run_id=%s AND step_id IN (%s, 'agent:rechecks')""", (run_id, step_id))}
        if company_step_id:
            urls = steps[step_id]["payload"]["urls"]
        web_leads = conn.execute(
            """SELECT * FROM discovery_leads WHERE run_id=%s AND state='pending' AND board IS NULL
                AND (%s::text[] IS NULL AND query NOT LIKE 'preferred:%%' OR url=ANY(%s::text[]))""", (run_id, urls, urls),
        ).fetchall()
        if not web_leads:
            return stop_failure
        criteria = criteria_from(profile_data(conn))
        site_searches = [row["search"] for row in conn.execute("""SELECT search FROM run_steps,
            jsonb_array_elements(payload->'searches') AS search
            WHERE run_id=%s AND step_id LIKE 'agent:step:%%' AND search ? 'source_url'
            ORDER BY position""", (run_id,))]
    page_step = steps.get(step_id, {"step_id": _PAGE_INSPECTIONS, "name": "Employer verification", "payload": {}})
    rechecks = steps.get("agent:rechecks") if not company_step_id else None
    return _verify_web_leads(run_id, criteria, web_leads, stop_failure, inspection_limit, deadline,
                             page_step, site_searches, rechecks, preferred=bool(company_step_id))


def verify_board_leads(run_id, *, urls=None):
    with db() as conn:
        leads = conn.execute(
            """SELECT * FROM discovery_leads WHERE run_id=%s AND state='pending' AND board IS NOT NULL
                AND (%s::text[] IS NULL OR url=ANY(%s::text[]))""", (run_id, urls, urls),
        ).fetchall()
        if not leads:
            return
        sources = {row["url"]: row for row in conn.execute("SELECT id,name,kind,url,watched FROM sources")}
        refreshed = {row["step_id"] for row in conn.execute("""SELECT step_id FROM run_steps
            WHERE run_id=%s AND state='ok' AND step_id=ANY(%s)""",
            (run_id, [source["id"] for source in sources.values()]))}
        redirects = conn.execute("""SELECT target, origin FROM run_steps,
            jsonb_each(payload->'ats_redirects') AS destinations(target, origins),
            jsonb_array_elements_text(origins) AS origin
            WHERE run_id=%s ORDER BY position""", (run_id,)).fetchall()
    by_board, ats_redirects = defaultdict(list), defaultdict(list)
    for lead in leads:
        by_board[lead["board"]["url"]].append(lead)
    for redirect in redirects:
        ats_redirects[redirect["target"]].append(redirect["origin"])
    _verify_boards(run_id, sources, by_board, ats_redirects, refreshed)


def _verify_boards(run_id, sources, by_board, ats_redirects, refreshed):
    def check_cancelled():
        with db() as conn:
            check_run_cancelled(conn, run_id)

    checks = []
    for board_url, leads in by_board.items():
        if is_jobgether_repost_board(board_url):
            with db() as conn:
                check_run_cancelled(conn, run_id, lock=True)
                conn.execute("""UPDATE discovery_leads SET state='excluded',error='Jobgether repost requires an employer posting.'
                                WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                             (run_id, [lead["url"] for lead in leads]))
            continue
        board = sources.get(board_url) or {**leads[0]["board"], "id": digest(board_url)[:20]}
        if not board.get("watched", True):
            with db() as conn:
                check_run_cancelled(conn, run_id, lock=True)
                _record_removed_board(conn, run_id, leads)
            continue
        if board["id"] in refreshed:
            leads = _reuse_refreshed_openings(run_id, board, leads, ats_redirects)
            if not leads:
                continue
            by_board[board_url] = leads
        kwargs = {"exact_urls": [lead["url"] for lead in leads]} if board["kind"] in DETAIL_BOARDS else {}
        checks.append((board, kwargs))
    for board, _, postings, failure in collect_boards(checks, collect, check_cancelled=check_cancelled):
        if failure is not None and not isinstance(failure, (PartialBoardRead, ValueError, OSError)):
            raise failure
        _record_board_results(run_id, board, by_board[board["url"]], postings,
                              failure=failure, ats_redirects=ats_redirects)


def _reuse_refreshed_openings(run_id, board, leads, ats_redirects):
    # Redirects still need normal ingestion to reconcile the original web posting.
    candidates = [lead for lead in leads if not ats_redirects.get(lead["url"])]
    if not candidates:
        return leads
    with db() as conn:
        if not lock_board_for_write(conn, run_id, board["id"]):
            _record_removed_board(conn, run_id, leads)
            return []
        present = conn.execute("""SELECT j.id,j.url
            FROM job_sources js JOIN jobs j ON j.id=js.job_id
            JOIN runs r ON r.id=%s
            WHERE js.source_id=%s AND js.on_board AND j.duplicate_of IS NULL
              AND js.last_seen_at >= COALESCE(r.collection_started_at,r.created_at)
              AND (j.url=ANY(%s) OR lower(COALESCE(j.posting#>>'{raw,id}',j.posting#>>'{raw,shortcode}'))=ANY(%s))
            """, (run_id, board["id"], [lead["url"] for lead in candidates],
                  [lead["requisition"] for lead in candidates])).fetchall()
        verified = {}
        for job in present:
            if (origin := ats_lead(job["url"])) and origin[0]["url"] == board["url"]:
                verified[origin[1]] = job["id"]
        reused = {lead["url"]: verified[lead["requisition"]] for lead in candidates if lead["requisition"] in verified}
        for url, job_id in reused.items():
            conn.execute("""UPDATE discovery_leads SET state='verified',job_id=%s,error=NULL,failure_category=NULL
                            WHERE run_id=%s AND url=%s AND state='pending'""", (job_id, run_id, url))
    return [lead for lead in leads if lead["url"] not in reused]


def _record_removed_board(conn, run_id, leads):
    conn.execute("""UPDATE discovery_leads SET state='unverified',error='This board was removed from watched companies.'
                    WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                 (run_id, [lead["url"] for lead in leads]))


BOARD_LEAD_BATCH_SIZE = 25


def _record_board_results(run_id, board, leads, postings, *, failure, ats_redirects):
    posted = {}
    # Successful per-requisition reads say nothing about other openings on the board.
    listed_urls = ({posting["url"] for posting in postings}
                   if failure is None and board["kind"] not in DETAIL_BOARDS else None)
    for posting in postings:
        # Use both the documented raw requisition ID and its public ATS URL.
        raw_id = posting["raw"].get("id") or posting["raw"].get("shortcode")
        if raw_id is not None:
            posted[str(raw_id).lower()] = posting
        public = ats_lead(posting["url"])
        if public and public[0]["url"] == board["url"]:
            posted[public[1]] = posting
    missing = {lead["requisition"] for lead in leads} - posted.keys()
    confirmed = missing if failure is None else set()
    if isinstance(failure, PartialBoardRead):
        confirmed = missing & failure.closed_requisitions
    unavailable = missing - confirmed
    live = [lead for lead in leads if lead["requisition"] in posted]
    for offset in range(0, len(live), BOARD_LEAD_BATCH_SIZE):
        with db() as conn:
            if not lock_board_for_write(conn, run_id, board["id"], allow_unregistered=True):
                _record_removed_board(conn, run_id, leads)
                return
            profile = profile_data(conn, lock=True)
            count = sum(
                _record_result(conn, run_id, profile, lead["url"], posted[lead["requisition"]],
                               board["id"], "verified", listed_urls=listed_urls,
                               redirects=ats_redirects.get(lead["url"], ()))
                for lead in live[offset:offset + BOARD_LEAD_BATCH_SIZE]
            )
            screening_runs.record_run_progress(conn, run_id, new_versions=count, inbox_changed=True)

    if not missing:
        return
    # Keep absent leads pending until listed replacements have been saved.
    with db() as conn:
        if not lock_board_for_write(conn, run_id, board["id"], allow_unregistered=True):
            _record_removed_board(conn, run_id, leads)
            return
        if confirmed:
            closed = record_requisition_absences(conn, board, confirmed)
            for lead in leads:
                if lead["requisition"] in confirmed:
                    _record_result(conn, run_id, None, lead["url"], None, board["id"], "not_listed",
                                   error="The opening was not listed on the employer board.")
            if closed:
                screening_runs.mark_inbox_changed(conn)
        if unavailable:
            conn.execute("""UPDATE discovery_leads SET state='board_unavailable',error=%s,failure_category=%s
                            WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                         (str(failure)[:ERROR_DETAIL_LIMIT], source_failure_category(failure_reason(failure)), run_id,
                          [lead["url"] for lead in leads if lead["requisition"] in unavailable]))


def _record_result(conn, run_id, profile, url, posting, source_id, state, *,
                   error=None, listed_urls=None, redirects=()):
    """Persist a verified lead and its presence in the same transaction."""
    job_id, queued = None, False
    if posting:
        redirect_sources = [web_source_id(origin) for origin in redirects]
        job_id, queued, state = ingest_posting(conn, posting, profile, run_id,
                                               listed_urls=listed_urls, redirect_sources=redirect_sources)
        if job_id:
            record_presence(conn, source_id, [job_id])
            if redirect_sources:
                conn.execute("""UPDATE job_sources SET on_board=false,last_check_present=NULL
                                WHERE job_id=%s AND source_id=ANY(%s)""",
                             (job_id, redirect_sources))
        if state == "tracked":
            state = "known"
        elif state == "unverified":
            error = "The posting's publisher does not match the saved opening."
    conn.execute("""UPDATE discovery_leads SET state=%s,job_id=%s,error=%s
                    WHERE run_id=%s AND url=%s""",
                 (state, job_id, error, run_id, url))
    return queued


def _read_web_pages(run_id, urls, deadline):
    """Keep completed reads if a split fails. The caller checks the run before the first request."""
    pending = [urls]
    pages = {}
    overflow = None
    while pending:
        if overflow is not None:
            if deadline is not None and monotonic() >= deadline:
                return pages, overflow
            with db() as conn:
                check_run_cancelled(conn, run_id)
        batch = pending.pop()
        try:
            pages.update(get_live_pages(batch, step="page_fetch"))
        except ContentsResponseTooLarge as exc:
            overflow = exc
            if len(batch) > 1:
                midpoint = len(batch) // 2
                pending.extend((batch[midpoint:], batch[:midpoint]))
        except ExaError as exc:
            return pages, exc
    return pages, None if pages else overflow


def _verify_web_leads(run_id, criteria, leads, stop_failure, inspection_limit, deadline,
                      page_step, site_searches, rechecks, *, preferred):
    brief = {key: criteria[key] for key in (*WORK_BRIEF_FIELDS, "residence")}
    payload = page_step["payload"]
    if preferred:
        brief["preferred_employer"] = payload["company"]

    # Hold slots for the whole initial selection. Debit them as each batch is sent so unsent pages can resume.
    initial = [lead["url"] for lead in leads if preferred or lead["query"] != OPEN_WEB_RECHECK]
    planned = set(initial[:max(0, inspection_limit - payload.get("inspected", 0))])
    handled = set()
    for start in range(0, len(leads), LEADS_PER_BATCH):
        batch = [lead for lead in leads[start:start + LEADS_PER_BATCH] if lead["url"] not in handled]
        remaining = leads[start + LEADS_PER_BATCH:]
        crawl_failure = None

        def reserve_inspections(targets, recheck_urls=(), *, hold=0):
            if not (targets or recheck_urls) or crawl_failure or (deadline is not None and monotonic() >= deadline):
                return []
            allowed = []
            with db() as conn:
                check_run_cancelled(conn, run_id, lock=True)
                # Scheduled initial reads use their own allocation. Linked pages use the normal budget.
                for step, urls, limit in [(page_step, targets, inspection_limit - hold),
                                          (rechecks, recheck_urls, rechecks["seen"] if rechecks else 0)]:
                    if not urls or step is None:
                        continue
                    count = step["payload"].get("inspected", 0)
                    batch_urls = urls[:max(0, limit - count)]
                    if batch_urls:
                        step["payload"]["inspected"] = count + len(batch_urls)
                        screening_runs.save_run_step(conn, run_id, **step)
                        allowed.extend(batch_urls)
            return allowed

        if not stop_failure:
            periodic = [] if preferred else [lead["url"] for lead in batch if lead["query"] == OPEN_WEB_RECHECK]
            targets = [lead["url"] for lead in batch if lead["url"] in planned]
            planned.difference_update(targets)
            allowed = set(reserve_inspections(targets, periodic))
            remaining = [lead for lead in batch if lead["url"] not in allowed] + remaining
            batch = [lead for lead in batch if lead["url"] in allowed]
        if not batch:
            continue

        def fetch_links(targets):
            nonlocal crawl_failure
            targets = reserve_inspections(targets, hold=len(planned))
            if not targets:
                return {}
            recovered, crawl_failure = _read_web_pages(run_id, targets, deadline)
            return recovered

        try:
            if stop_failure:
                raise ContentsError(stop_failure["error"], stop=True)
            with db() as conn:
                check_run_cancelled(conn, run_id)
            pages, crawl_failure = _read_web_pages(run_id, [lead["url"] for lead in batch], deadline)
            if crawl_failure and not pages:
                raise crawl_failure
            missing = {url for url, page in pages.items() if page is None}
            if missing:
                _record_missing_pages(run_id, [lead["url"] for lead in batch if lead["url"] in missing])
                batch = [lead for lead in batch if lead["url"] not in missing]
                if not batch:
                    continue
            live = {url: page for url, page in pages.items() if page is not None}
            hosts = {host_of(url) for url in live}
            evidence = [search["source_url"] for search in site_searches if search["domains"][0] in hosts]
            with db() as conn:
                check_run_cancelled(conn, run_id)
            findings = verify_pages(live, fetch=fetch_links, evidence=evidence, brief=brief)
            crawl_failure = crawl_failure or findings.reader_error
        except CancelledError:
            raise
        except Exception as exc:
            failure = _record_web_failure(run_id, exc, batch, remaining, page_step,
                                          preferred=preferred, stop_failure=stop_failure)
            if failure:
                return failure
            continue

        handled.update(_record_web_findings(
            run_id, [lead["url"] for lead in batch], pages, findings, page_step, crawl_failure,
        ))
        planned.difference_update(handled)
        if crawl_failure:
            failure = _record_web_failure(run_id, crawl_failure, batch, remaining, page_step,
                                          preferred=preferred)
            if failure:
                return failure


def _record_missing_pages(run_id, urls):
    # An exact HTTP absence is conclusive even if the model fails on another page.
    with db() as conn:
        check_run_cancelled(conn, run_id, lock=True)
        closed = 0
        for url in urls:
            presence = web_source_id(url)
            closed += record_absences(conn, presence)
            _record_result(conn, run_id, None, url, None, presence, "not_listed",
                           error="The posting returned HTTP 404 or 410.")
        if closed:
            screening_runs.mark_inbox_changed(conn)


def _record_web_findings(run_id, original_urls, pages, findings, page_step, crawl_failure):
    """Commit verified openings, presence, and any follow-up board leads together."""
    handled = set()
    # The exact ATS requisition is verified later, possibly after a worker restart.
    board_urls = {url: canonical_ats_url(urlsplit(url)) for url in findings.boards}
    board_redirects = [(board_urls[target], origin)
                       for origin, target in findings.redirects.items() if target in board_urls]
    with db() as conn:
        check_run_cancelled(conn, run_id, lock=True)
        if board_redirects or crawl_failure:
            for target, origin in board_redirects:
                urls = page_step["payload"].setdefault("ats_redirects", {}).setdefault(target, [])
                if origin not in urls:
                    urls.append(origin)
            if crawl_failure and not page_step.get("stop"):
                page_step.update(state="partial", error=str(crawl_failure)[:ERROR_DETAIL_LIMIT],
                               category=source_failure_category(failure_reason(crawl_failure)))
            screening_runs.save_run_step(conn, run_id, **page_step)
        profile = profile_data(conn, lock=True)
        queued = 0
        new_urls = [url for url in findings.postings if url not in original_urls]
        publisher_pages = {link["from"] for posting in findings.postings.values()
                           for link in posting["raw"]["publisher"]["links"]}
        _save_leads(conn, run_id, "Employer page links", [
            {"url": url, "title": url, "highlight": ""} for url in sorted(set(board_urls.values()))
        ] + [
            {"url": url, "title": findings.postings[url]["title"], "highlight": "", "verified_web": True}
            for url in new_urls
        ])
        pending = set()
        if new_urls:
            pending = {row["url"] for row in conn.execute(
                "SELECT url FROM discovery_leads WHERE run_id=%s AND url=ANY(%s) AND state='pending'",
                (run_id, new_urls),
            )}
        followups = [url for url in new_urls if url in pending]
        for url in dict.fromkeys(original_urls + followups):
            posting = findings.postings.get(url)
            presence = web_source_id(url)
            target = findings.redirects.get(url, url)
            resolved = target in publisher_pages or target in findings.postings or target in findings.boards
            if url in findings.closures:
                record_absences(conn, presence)
                if target != url and target in findings.closures:
                    record_absences(conn, web_source_id(target))
                state, reason = "not_listed", findings.closures[url]
            elif posting:
                state, reason = "verified", None
            elif resolved:
                state, reason = "resolved", None
            elif crawl_failure:
                continue
            else:
                state = "unverified"
                reason = ("Page did not establish a live opening linked from the employer's careers pages."
                          if url in pages else "Fresh page content was unavailable.")
            redirects = posting["raw"].get("redirects", ()) if posting else ()
            queued += _record_result(conn, run_id, profile, url, posting, presence, state,
                                     error=reason, redirects=redirects)
            handled.add(url)
        screening_runs.record_run_progress(conn, run_id, new_versions=queued,
                                           inbox_changed=bool(findings.postings or findings.closures))
        if new_urls or board_urls:
            screening_runs.refresh_discovery_seen(conn, run_id)
    return handled


def _record_web_failure(run_id, exc, batch, remaining, page_step, *, preferred, stop_failure=None):
    reason = failure_reason(exc)
    stop = isinstance(exc, PaidUsageLimit) or reason == OPENAI_QUOTA_ERROR or (isinstance(exc, ExaError) and exc.stop)
    failed = [*batch, *remaining] if stop else batch
    category = stop_failure.get("category", "failed") if stop_failure else source_failure_category(reason)
    error = str(exc)[:ERROR_DETAIL_LIMIT]
    failure = {"stop": True, "error": error, "category": category} if stop else None
    with db() as conn:
        check_run_cancelled(conn, run_id, lock=True)
        conn.execute("""UPDATE discovery_leads SET state='board_unavailable',error=%s,failure_category=%s
                        WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                     (error, category, run_id, [lead["url"] for lead in failed]))
        if failure and (preferred or not stop_failure) and not page_step.get("stop"):
            page_step.update(failure)
            if preferred:
                page_step["state"] = "partial"
            screening_runs.save_run_step(conn, run_id, **page_step)
    return failure
