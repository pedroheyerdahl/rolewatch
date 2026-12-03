"""Persist discovery leads and verify them against employer sources."""
from collections import defaultdict
from concurrent.futures import CancelledError
from time import monotonic
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from . import exa
from .collector import (DETAIL_BOARDS, PartialBoardRead, ats_lead, canonical_ats_url, collect,
                        collect_boards, posting_key)
from .config import DISCOVERY_MAX_INSPECTIONS
from .criteria import criteria_from
from .exa_client import ContentsError, ExaError, get_live_pages
from .store import (check_run_cancelled, db, digest, ingest_posting, lead_suppression, posting_id, profile_data,
                    record_presence)
from .telemetry import failure_reason, source_failure_category
from .web_postings import employer_brand, registrable_domain, verify_pages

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
            known = conn.execute("""SELECT 1 FROM jobs j WHERE j.duplicate_of IS NULL
                AND (j.url=%s OR j.identity_keys @> ARRAY[%s]::text[] OR EXISTS (
                    SELECT FROM discovery_leads prior WHERE prior.url=%s AND prior.job_id=j.id))
                AND (j.status<>'Not applied yet' OR EXISTS (
                    SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board)) LIMIT 1""",
                (lead["url"], native, lead["url"])).fetchone()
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
                 WHERE x->>'id' NOT LIKE 'agent:%%' AND x->>'id' NOT LIKE 'exa:%%'
                   AND x->>'id' NOT IN ('hn:jobs','jobgether:jobs'))+
                (SELECT count(*) FROM discovery_leads WHERE run_id=%s)
           WHERE id=%s""", (run_id, run_id),
    )


def save_discovery(conn, run_id, receipts, receipt, leads, *, from_agent=False):
    check_run_cancelled(conn, run_id, lock=True)
    receipts.append(receipt)
    _save_leads(conn, run_id, receipt["id"] if from_agent else receipt["name"], leads, from_agent=from_agent)
    conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb(receipts), run_id))
    _update_seen(conn, run_id)


def remaining_inspections(receipts, limit):
    return max(0, limit - sum(receipt.get("inspected", 0) for receipt in receipts))


def verify_leads(run_id, stop_failure=None, *, urls=None, include_boards=True,
                 receipts=None, inspection_limit=DISCOVERY_MAX_INSPECTIONS, deadline=None):
    with db() as conn:
        web_leads = conn.execute(
            """SELECT * FROM discovery_leads WHERE run_id=%s AND state='pending' AND board IS NULL
                AND (%s::text[] IS NULL OR url=ANY(%s::text[]))""", (run_id, urls, urls),
        ).fetchall()
        if receipts is None and (web_leads or include_boards):
            receipts = conn.execute("SELECT sources FROM runs WHERE id=%s", (run_id,)).fetchone()["sources"]
        criteria = criteria_from(profile_data(conn)) if web_leads else None
    stopped = _verify_web_leads(run_id, criteria, web_leads, stop_failure,
                                receipts, inspection_limit, deadline) if web_leads else None
    if include_boards:
        with db() as conn:
            board_leads = conn.execute(
                """SELECT * FROM discovery_leads WHERE run_id=%s AND state='pending' AND board IS NOT NULL
                    AND (%s::text[] IS NULL OR url=ANY(%s::text[]))""",
                (run_id, urls, urls),
            ).fetchall()
            sources = {row["url"]: row for row in conn.execute(
                "SELECT id,name,kind,url,watched FROM sources",
            )} if board_leads else {}
        by_board = defaultdict(list)
        for lead in board_leads:
            by_board[lead["board"]["url"]].append(lead)
        if by_board:
            ats_redirects = next((r.get("ats_redirects", {}) for r in receipts if r["id"] == _PAGE_INSPECTIONS), {})
            _verify_boards(run_id, sources, by_board, ats_redirects)
    return stopped


def _verify_boards(run_id, sources, by_board, ats_redirects):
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
        kwargs = {"exact_urls": [lead["url"] for lead in leads]} if board["kind"] in DETAIL_BOARDS else {}
        checks.append((board, kwargs))
    for board, _, postings, failure in collect_boards(checks, collect, check_cancelled=check_cancelled):
        if failure is not None and not isinstance(failure, (PartialBoardRead, ValueError, OSError)):
            raise failure
        _record_board_results(run_id, board, by_board[board["url"]], postings,
                              failure=failure, ats_redirects=ats_redirects)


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
        redirect_sources = ["web:" + digest(origin)[:20] for origin in redirects]
        job_id, queued, state = ingest_posting(conn, posting, profile, run_id,
                                               listed_urls=listed_urls, redirect_sources=redirect_sources)
        if job_id:
            record_presence(conn, source_id, [job_id])
            if redirect_sources:
                conn.execute("UPDATE job_sources SET on_board=false WHERE job_id=%s AND source_id=ANY(%s)",
                             (job_id, redirect_sources))
        if state == "tracked":
            state = "known"
    conn.execute("""UPDATE discovery_leads SET state=%s,job_id=%s,error=%s
                    WHERE run_id=%s AND url=%s""",
                 (state, job_id, error, run_id, url))
    return queued


def _verify_web_leads(run_id, criteria, leads, stop_failure, receipts, inspection_limit, deadline):
    page_receipt = next((r for r in receipts if r["id"] == _PAGE_INSPECTIONS), None)
    site_searches = [search for receipt in receipts for search in receipt.get("searches", [])
                     if search.get("source_url")]
    brief = {key: criteria[key] for key in ("titles", "skills", "avoid", "residence", "preferred_employers")}
    references = {}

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
        if not batch:
            continue
        crawl_failure = None

        def reserve_inspections(count):
            count = min(count, remaining_inspections(receipts, inspection_limit))
            if not count or crawl_failure or (deadline is not None and monotonic() >= deadline):
                return 0
            # Debit the run before the provider call so retries share the same budget.
            employer_receipt()["inspected"] += count
            with db() as conn:
                check_run_cancelled(conn, run_id, lock=True)
                conn.execute("UPDATE runs SET sources=%s WHERE id=%s", (Jsonb(receipts), run_id))
            return count

        def fetch_links(targets):
            nonlocal crawl_failure
            if not (count := reserve_inspections(len(targets))):
                return {}
            try:
                return get_live_pages(targets[:count])
            except ExaError as exc:
                crawl_failure = exc
                return {}

        def confirm_publisher(company, homepage):
            nonlocal crawl_failure
            key = employer_brand(company)
            if key not in references and reserve_inspections(1):
                try:
                    references[key] = exa.publisher_sources(company)
                except ExaError as exc:
                    crawl_failure = exc
            return references.get(key, {}).get(registrable_domain(homepage))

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
                            presence = "web:" + digest(url)[:20]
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
            findings = verify_pages(live, confirm_publisher=confirm_publisher, fetch=fetch_links,
                                    evidence=evidence, brief=brief)
            crawl_failure = crawl_failure or findings.reader_error
        except CancelledError:
            raise
        except Exception as exc:
            if _record_web_failure(run_id, exc, batch, leads[start + 10:], stop_failure=stop_failure):
                return str(exc)[:200]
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
            if crawl_failure:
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
                presence = "web:" + digest(url)[:20]
                closed = url in findings.closures
                target = findings.redirects.get(url, url)
                if closed:
                    record_presence(conn, presence, [], complete=True)
                    if target != url and target in findings.closures:
                        record_presence(conn, "web:" + digest(target)[:20], [], complete=True)
                    state, reason = "not_listed", findings.closures[url]
                elif not posting and (target in publisher_pages or target in findings.postings or target in findings.boards):
                    state, reason = "resolved", None
                elif crawl_failure and not posting:
                    continue
                else:
                    state = "unverified"
                    reason = ("Page did not establish a live opening with an independently confirmed employer website."
                              if url in pages else "Fresh page content was unavailable.") if not posting else None
                redirects = posting["raw"].get("redirects", ()) if posting else ()
                queued += _record_result(conn, run_id, profile, url, posting, presence, state,
                                         error=reason, redirects=redirects)
                handled.add(url)
            conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (queued, run_id))
            if findings.postings.keys() - original or board_urls:
                _update_seen(conn, run_id)
        if crawl_failure and _record_web_failure(run_id, crawl_failure, batch, leads[start + 10:]):
            return str(crawl_failure)[:200]


def _record_web_failure(run_id, exc, batch, remaining, *, stop_failure=None):
    stop = isinstance(exc, ExaError) and exc.stop
    failed = [*batch, *remaining] if stop else batch
    category = stop_failure.get("category", "failed") if stop_failure else source_failure_category(failure_reason(exc))
    with db() as conn:
        check_run_cancelled(conn, run_id, lock=True)
        conn.execute("""UPDATE discovery_leads SET state='board_unavailable',error=%s,failure_category=%s
                        WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                     (str(exc)[:200], category, run_id, [lead["url"] for lead in failed]))
    return stop
