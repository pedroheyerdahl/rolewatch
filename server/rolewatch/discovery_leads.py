"""Persist discovery leads and verify them against employer sources."""
from collections import defaultdict
from concurrent.futures import CancelledError
from time import monotonic
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from .collector import (DETAIL_BOARDS, PartialBoardRead, ats_lead, canonical_ats_url, collect,
                        collect_boards, posting_key)
from .config import DISCOVERY_MAX_INSPECTIONS
from .criteria import WORK_BRIEF_FIELDS, criteria_from
from .exa_client import ContentsError, ExaError, get_live_pages
from .paid_usage import PaidUsageLimit
from .store import (APPLICATION_STAGES, RETRYABLE_ASSESSMENT_STATES, TRACKED_BOARD_RECHECK,
                    check_run_cancelled, db, digest, ingest_posting, lead_suppression, posting_id,
                    profile_data, record_presence, web_source_id)
from .telemetry import failure_reason, source_failure_category
from .web_postings import verify_pages

_PAGE_INSPECTIONS = "agent:pages"


def _save_leads(conn, run_id, query, leads, *, from_agent=False):
    for lead in leads:
        board, requisition = ats_lead(lead["url"]) or (None, None)
        suppressed = lead_suppression(conn, lead["url"], board["name"] if board else "")
        state = "excluded" if suppressed else "pending"
        if not suppressed and not board and lead.get("hn_id") is not None:
            state = "candidate"
        if from_agent and not suppressed:
            native = "ats:" + posting_key(board["kind"], board["url"], requisition).casefold() if board else None
            known = conn.execute("""SELECT 1 FROM jobs j
                LEFT JOIN assessments a ON a.version=j.current_version
                WHERE j.duplicate_of IS NULL
                AND (j.url=%s OR j.identity_keys @> ARRAY[%s]::text[] OR EXISTS (
                    SELECT FROM discovery_leads prior WHERE prior.url=%s AND prior.job_id=j.id))
                AND (j.status<>'Not applied yet' OR (a.state<>ALL(%s) AND EXISTS (
                    SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board))) LIMIT 1""",
                (lead["url"], native, lead["url"], list(RETRYABLE_ASSESSMENT_STATES))).fetchone()
            if known:
                state = "known"
            elif not board or lead.get("needs_offer_match"):
                state = "candidate"
        conn.execute(
            """INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state,hn_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (run_id,url) DO UPDATE
               SET state='pending', error=NULL, failure_category=NULL
               WHERE excluded.state='pending' AND (discovery_leads.state='candidate'
                 OR (%s AND discovery_leads.state IN ('unverified','board_unavailable')))""",
            (run_id, lead["url"], lead["title"], lead["highlight"], query,
             Jsonb(board) if board else None, requisition, state, lead.get("hn_id"),
             lead.get("verified_web", False)),
        )


def _update_seen(conn, run_id):
    conn.execute(
        """UPDATE runs SET
           seen=(SELECT COALESCE(sum((x->>'seen')::int),0) FROM jsonb_array_elements(sources) x
                 WHERE x->>'id' NOT LIKE 'agent:%%' AND x->>'id' NOT LIKE 'exa:%%' AND x->>'id' NOT LIKE 'preferred:%%'
                   AND x->>'id' NOT IN ('hn:jobs','jobgether:jobs'))+
                (SELECT count(*) FROM discovery_leads WHERE run_id=%s)
           WHERE id=%s""", (run_id, run_id),
    )


def save_discovery(conn, run_id, receipts, receipt, leads, *, from_agent=False):
    check_run_cancelled(conn, run_id, lock=True)
    receipts.append(receipt)
    query = receipt["id"] if from_agent or receipt["id"].startswith("preferred:") else receipt["name"]
    _save_leads(conn, run_id, query, leads, from_agent=from_agent)
    conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb(receipts), run_id))
    _update_seen(conn, run_id)


def remaining_inspections(receipts, limit):
    return max(0, limit - sum(receipt.get("inspected", 0) for receipt in receipts
                              if not receipt["id"].startswith("preferred:")))


def _queue_board_rechecks(conn, run_id, query, leads):
    if leads:
        with conn.cursor() as cursor:
            cursor.executemany("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state)
                VALUES (%s,%s,%s,'',%s,%s,%s,'pending') ON CONFLICT (run_id,url) DO NOTHING""",
                [(run_id, url, title, query, Jsonb(board), req) for url, (title, board, req) in leads.items()])
        _update_seen(conn, run_id)


def queue_tracked_board_rechecks(run_id):
    with db() as conn:
        check_run_cancelled(conn, run_id, lock=True)
        jobs = conn.execute("""SELECT id,url,title,company FROM jobs
            WHERE duplicate_of IS NULL AND status=ANY(%s)""", (list(APPLICATION_STAGES),)).fetchall()
        if not jobs:
            return
        boards = {row["url"] for row in conn.execute("SELECT url FROM sources")}
        leads, non_native = {}, []
        for job in jobs:
            if not (lead := ats_lead(job["url"])):
                non_native.append(job["id"])
                continue
            board, req = lead
            if board["url"] not in boards:
                board["name"] = job["company"]
                leads[job["url"]] = (job["title"], board, req)

        if non_native:
            # Older records can have an employer URL and a verified board origin.
            for row in conn.execute("""SELECT DISTINCT ON (l.job_id) l.url,l.board,l.requisition,j.title
                FROM discovery_leads l JOIN jobs j ON j.id=l.job_id JOIN runs r ON r.id=l.run_id
                WHERE l.job_id=ANY(%s) AND l.board IS NOT NULL AND l.state IN ('verified','known')
                  AND NOT (l.board->>'url'=ANY(%s))
                ORDER BY l.job_id,r.created_at DESC,l.url""", (non_native, list(boards))):
                leads[row["url"]] = (row["title"], row["board"], row["requisition"])
        _queue_board_rechecks(conn, run_id, TRACKED_BOARD_RECHECK, leads)


def queue_board_rechecks(run_id):
    with db() as conn:
        check_run_cancelled(conn, run_id, lock=True)
        # Materialize aging sources so a small sources table cannot lead to repeated history scans.
        rows = conn.execute("""WITH aging AS MATERIALIZED (
                SELECT j.id,j.url,j.title,j.company,js.source_id,js.last_seen_at,
                       lower(COALESCE(j.posting#>>'{raw,id}',j.posting#>>'{raw,shortcode}')) AS requisition
                FROM job_sources js JOIN jobs j ON j.id=js.job_id
                LEFT JOIN sources s ON s.id=js.source_id
                WHERE js.on_board AND js.source_id NOT LIKE 'web:%%' AND s.id IS NULL
                  AND j.status='Not applied yet' AND j.duplicate_of IS NULL
                  AND js.last_seen_at<=now()-interval '7 days'
                  AND NOT EXISTS (SELECT FROM discovery_leads
                    WHERE run_id=%s AND query='Unwatched board recheck')
            ), origins AS (
                SELECT DISTINCT ON (j.id,j.source_id,l.board->>'url')
                       l.url,l.board,l.requisition,j.title,j.company,j.source_id,j.last_seen_at
                FROM aging j JOIN discovery_leads l ON l.job_id=j.id JOIN runs r ON r.id=l.run_id
                WHERE l.board IS NOT NULL AND l.state IN ('verified','known')
                ORDER BY j.id,j.source_id,l.board->>'url', (l.url=j.url) DESC,
                         (l.requisition=j.requisition) DESC NULLS LAST, r.created_at DESC,l.url
            ), rechecks AS (
                SELECT l.board->>'url' AS board_url,l.requisition,
                       max(COALESCE(r.collection_started_at,r.created_at)) AS attempted_at
                FROM discovery_leads l JOIN runs r ON r.id=l.run_id
                WHERE l.query='Unwatched board recheck' GROUP BY l.board->>'url',l.requisition
            )
            SELECT o.url,o.title,o.company,o.board,o.requisition,o.source_id
            FROM origins o
            LEFT JOIN rechecks a ON a.board_url=o.board->>'url' AND a.requisition=o.requisition
            WHERE GREATEST(o.last_seen_at,a.attempted_at)<=now()-interval '7 days'
              AND NOT EXISTS (SELECT FROM discovery_leads current WHERE current.run_id=%s AND current.url=o.url)
            ORDER BY GREATEST(o.last_seen_at,a.attempted_at),o.url""", (run_id, run_id))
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
        _queue_board_rechecks(conn, run_id, "Unwatched board recheck", leads)

def verify_web_leads(run_id, stop_failure=None, *, urls=None, receipts=None, deadline=None,
                     inspection_limit=DISCOVERY_MAX_INSPECTIONS, company_receipt=None):
    with db() as conn:
        web_leads = conn.execute(
            """SELECT * FROM discovery_leads WHERE run_id=%s AND state='pending' AND board IS NULL
                AND (%s::text[] IS NULL AND query NOT LIKE 'preferred:%%' OR url=ANY(%s::text[]))""", (run_id, urls, urls),
        ).fetchall()
        if not web_leads:
            return None
        if receipts is None:
            receipts = conn.execute("SELECT sources FROM runs WHERE id=%s", (run_id,)).fetchone()["sources"]
        criteria = criteria_from(profile_data(conn))
    return _verify_web_leads(run_id, criteria, web_leads, stop_failure, receipts, inspection_limit, deadline,
                             company_receipt)


def verify_board_leads(run_id, *, urls=None, receipts=None):
    with db() as conn:
        leads = conn.execute(
            """SELECT * FROM discovery_leads WHERE run_id=%s AND state='pending' AND board IS NOT NULL
                AND (%s::text[] IS NULL OR url=ANY(%s::text[]))""", (run_id, urls, urls),
        ).fetchall()
        if not leads:
            return
        sources = {row["url"]: row for row in conn.execute("SELECT id,name,kind,url,watched FROM sources")}
        if receipts is None:
            receipts = conn.execute("SELECT sources FROM runs WHERE id=%s", (run_id,)).fetchone()["sources"]
    by_board, ats_redirects = defaultdict(list), defaultdict(list)
    for lead in leads:
        by_board[lead["board"]["url"]].append(lead)
    for receipt in receipts:
        for target, origins in receipt.get("ats_redirects", {}).items():
            ats_redirects[target].extend(origins)
    refreshed = {receipt["id"] for receipt in receipts if receipt.get("state") == "ok"}
    _verify_boards(run_id, sources, by_board, ats_redirects, refreshed)


def _verify_boards(run_id, sources, by_board, ats_redirects, refreshed):
    def check_cancelled():
        with db() as conn:
            check_run_cancelled(conn, run_id)

    checks = []
    for board_url, leads in by_board.items():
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
        check_run_cancelled(conn, run_id, lock=True)
        saved = conn.execute("SELECT watched FROM sources WHERE id=%s FOR UPDATE", (board["id"],)).fetchone()
        if not saved or not saved["watched"]:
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


def _record_board_results(run_id, board, leads, postings, *, failure, ats_redirects):
    posted = {}
    # Only a complete read can establish that the original link was missing.
    listed_urls = {posting["url"] for posting in postings} if failure is None else None
    for posting in postings:
        # Use both the documented raw requisition ID and its public ATS URL.
        raw_id = posting["raw"].get("id") or posting["raw"].get("shortcode")
        if raw_id is not None:
            posted[str(raw_id).lower()] = posting
        public = ats_lead(posting["url"])
        if public and public[0]["url"] == board["url"]:
            posted[public[1]] = posting
    with db() as conn:
        check_run_cancelled(conn, run_id, lock=True)
        # Serialize this presence update with removal of a watched board during a read.
        watched = conn.execute("SELECT watched FROM sources WHERE id=%s FOR UPDATE", (board["id"],)).fetchone()
        if watched and not watched["watched"]:
            _record_removed_board(conn, run_id, leads)
            return
        profile = profile_data(conn, lock=True)
        missing = {lead["requisition"] for lead in leads} - posted.keys()
        if missing:
            if failure is None:
                _record_board_absences(conn, board, missing)
            else:
                conn.execute("""UPDATE discovery_leads SET state='board_unavailable',error=%s,failure_category=%s
                                WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                             (str(failure)[:200], source_failure_category(failure_reason(failure)), run_id,
                              [lead["url"] for lead in leads if lead["requisition"] in missing]))
        count = 0
        for lead in leads:
            posting = posted.get(lead["requisition"])
            if posting is None and failure is not None:
                continue
            error = None if posting else "The opening was not listed on the employer board."
            count += _record_result(conn, run_id, profile, lead["url"], posting, board["id"], "not_listed",
                                    error=error, listed_urls=listed_urls, redirects=ats_redirects.get(lead["url"], ()))
        conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (count, run_id))


def _record_board_absences(conn, board, missing):
    keys = [posting_key(board["kind"], board["url"], req) for req in missing]
    rows = conn.execute("""SELECT j.id,j.url,
        (j.id=ANY(%s) OR j.identity_keys && %s OR EXISTS (
            SELECT FROM discovery_leads prior WHERE prior.job_id=j.id
            AND prior.board->>'url'=%s AND prior.requisition=ANY(%s))) AS linked
        FROM job_sources s JOIN jobs j ON s.job_id=j.id WHERE s.source_id=%s AND s.on_board""",
        ([posting_id({"key": key}) for key in keys], ["ats:" + key.casefold() for key in keys],
         board["url"], list(missing), board["id"]))
    absent = []
    for job in rows:
        # The current link wins when a live repost replaced the original requisition.
        current = ats_lead(job["url"])
        if current and current[0]["url"] == board["url"]:
            if current[1] in missing:
                absent.append(job["id"])
        elif job["linked"]:
            absent.append(job["id"])
    if absent:
        conn.execute("UPDATE job_sources SET on_board=false WHERE source_id=%s AND job_id=ANY(%s)",
                     (board["id"], absent))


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
                conn.execute("UPDATE job_sources SET on_board=false WHERE job_id=%s AND source_id=ANY(%s)",
                             (job_id, redirect_sources))
        if state == "tracked":
            state = "known"
        elif state == "unverified":
            error = "The posting's publisher does not match the saved opening."
    conn.execute("""UPDATE discovery_leads SET state=%s,job_id=%s,error=%s
                    WHERE run_id=%s AND url=%s""",
                 (state, job_id, error, run_id, url))
    return queued


def _verify_web_leads(run_id, criteria, leads, stop_failure, receipts, inspection_limit, deadline, company_receipt):
    page_receipt = (company_receipt if company_receipt is not None
                    else next((r for r in receipts if r["id"] == _PAGE_INSPECTIONS), None))
    site_searches = [search for receipt in receipts for search in receipt.get("searches", [])
                     if search.get("source_url")]
    brief = {key: criteria[key] for key in (*WORK_BRIEF_FIELDS, "residence")}
    if company_receipt is not None:
        brief["preferred_employer"] = company_receipt["company"]

    def employer_receipt():
        nonlocal page_receipt
        if page_receipt is None:
            page_receipt = {"id": _PAGE_INSPECTIONS, "name": "Employer verification",
                            "state": "ok", "seen": 0, "inspected": 0}
            receipts.append(page_receipt)
        return page_receipt

    # Commit each batch atomically so a restarted run only revisits pending leads.
    handled = set()
    for start in range(0, len(leads), 10):
        batch = [lead for lead in leads[start:start + 10] if lead["url"] not in handled]
        crawl_failure = None

        def reserve_inspections(count):
            available = (inspection_limit - company_receipt.get("inspected", 0) if company_receipt is not None
                         else remaining_inspections(receipts, inspection_limit))
            count = min(count, max(0, available))
            if not count or crawl_failure or (deadline is not None and monotonic() >= deadline):
                return 0
            # Debit the run before the provider call so retries share the same budget.
            receipt = employer_receipt()
            receipt["inspected"] = receipt.get("inspected", 0) + count
            with db() as conn:
                check_run_cancelled(conn, run_id, lock=True)
                conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb(receipts), run_id))
            return count

        if company_receipt is not None and not stop_failure:
            batch = batch[:reserve_inspections(len(batch))]
        if not batch:
            continue

        def fetch_links(targets):
            nonlocal crawl_failure
            if not (count := reserve_inspections(len(targets))):
                return {}
            try:
                return get_live_pages(targets[:count])
            except ExaError as exc:
                crawl_failure = exc
                return {}

        try:
            with db() as conn:
                check_run_cancelled(conn, run_id)
            if stop_failure:
                raise ContentsError(stop_failure["error"], stop=True)
            pages = get_live_pages([lead["url"] for lead in batch])
            missing = {url for url, page in pages.items() if page is None}
            if missing:
                # An exact HTTP absence is conclusive even if the model fails on another page.
                with db() as conn:
                    check_run_cancelled(conn, run_id, lock=True)
                    for lead in batch:
                        if (url := lead["url"]) in missing:
                            presence = web_source_id(url)
                            record_presence(conn, presence, [], complete=True)
                            _record_result(conn, run_id, None, url, None, presence, "not_listed",
                                           error="The posting returned HTTP 404 or 410.")
                batch = [lead for lead in batch if lead["url"] not in missing]
                if not batch:
                    continue
            live = {url: page for url, page in pages.items() if page is not None}
            hosts = {urlsplit(url).hostname.removeprefix("www.") for url in live}
            evidence = [search["source_url"] for search in site_searches if search["domains"][0] in hosts]
            with db() as conn:
                check_run_cancelled(conn, run_id)
            findings = verify_pages(live, fetch=fetch_links, evidence=evidence, brief=brief)
            crawl_failure = crawl_failure or findings.reader_error
        except CancelledError:
            raise
        except Exception as exc:
            if failure := _record_web_failure(run_id, exc, batch, leads[start + 10:], receipts, company_receipt,
                                              stop_failure=stop_failure):
                return failure
            continue

        # The exact ATS requisition is verified later, possibly after a worker restart.
        board_redirects = [(canonical_ats_url(urlsplit(target)), origin)
                           for origin, target in findings.redirects.items() if target in findings.boards]
        with db() as conn:
            check_run_cancelled(conn, run_id, lock=True)
            for target, origin in board_redirects:
                urls = employer_receipt().setdefault("ats_redirects", {}).setdefault(target, [])
                if origin not in urls:
                    urls.append(origin)
            if crawl_failure and not (company_receipt and company_receipt.get("stop")):
                employer_receipt().update(state="partial", error=str(crawl_failure)[:200],
                                          category=source_failure_category(failure_reason(crawl_failure)))
            if board_redirects or crawl_failure:
                conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb(receipts), run_id))
            profile = profile_data(conn, lock=True)
            queued = 0
            original = [lead["url"] for lead in batch]
            board_urls = {canonical_ats_url(urlsplit(url)) for url in findings.boards}
            publisher_pages = {link["from"] for posting in findings.postings.values()
                               for link in posting["raw"]["publisher"]["links"]}
            _save_leads(conn, run_id, "Employer page links", [
                {"url": url, "title": url, "highlight": ""} for url in sorted(board_urls)
            ] + [
                {"url": url, "title": posting["title"], "highlight": "", "verified_web": True}
                for url, posting in findings.postings.items() if url not in original
            ])
            for url in dict.fromkeys([*original, *findings.postings]):
                if url not in original and not conn.execute(
                    "SELECT 1 FROM discovery_leads WHERE run_id=%s AND url=%s AND state='pending'",
                    (run_id, url),
                ).fetchone():
                    continue
                posting = findings.postings.get(url)
                presence = web_source_id(url)
                closed = url in findings.closures
                target = findings.redirects.get(url, url)
                if closed:
                    record_presence(conn, presence, [], complete=True)
                    if target != url and target in findings.closures:
                        record_presence(conn, web_source_id(target), [], complete=True)
                    state, reason = "not_listed", findings.closures[url]
                elif not posting and (target in publisher_pages or target in findings.postings or target in findings.boards):
                    state, reason = "resolved", None
                elif crawl_failure and not posting:
                    continue
                else:
                    state = "unverified"
                    reason = ("Page did not establish a live opening linked from the employer's careers pages."
                              if url in pages else "Fresh page content was unavailable.") if not posting else None
                redirects = posting["raw"].get("redirects", ()) if posting else ()
                queued += _record_result(conn, run_id, profile, url, posting, presence, state,
                                         error=reason, redirects=redirects)
                handled.add(url)
            conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (queued, run_id))
            if findings.postings.keys() - original or board_urls:
                _update_seen(conn, run_id)
        if crawl_failure and (failure := _record_web_failure(
                run_id, crawl_failure, batch, leads[start + 10:], receipts, company_receipt)):
            return failure


def _record_web_failure(run_id, exc, batch, remaining, receipts, company_receipt, *, stop_failure=None):
    stop = isinstance(exc, PaidUsageLimit) or (isinstance(exc, ExaError) and exc.stop)
    failed = [*batch, *remaining] if stop else batch
    category = stop_failure.get("category", "failed") if stop_failure else source_failure_category(failure_reason(exc))
    error = str(exc)[:200]
    failure = {"stop": True, "error": error, "category": category} if stop else None
    with db() as conn:
        check_run_cancelled(conn, run_id, lock=True)
        conn.execute("""UPDATE discovery_leads SET state='board_unavailable',error=%s,failure_category=%s
                        WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                     (error, category, run_id, [lead["url"] for lead in failed]))
        if failure and company_receipt is not None and not company_receipt.get("stop"):
            company_receipt.update(state="partial", **failure)
            conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb(receipts), run_id))
    return failure
