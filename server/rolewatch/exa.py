"""Discover openings across the web and verify each against its posting before screening."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from itertools import batched
import os
from urllib.parse import urlsplit, urlunsplit

from psycopg.types.json import Jsonb

from .collector import (DETAIL_BOARDS, PUBLIC_JOB_DOMAINS, PartialBoardRead, _fetch_json, _opening_path,
                        _parts, ats_lead, collect, greenhouse_embed_url, posting_key)
from .exa_client import ContentsError, ExaError as SearchError, get_live_pages, post
from .web_postings import employer_brand, first_party_employers, public_url, verify_pages
from .store import (assessment_mode, db, digest, enqueue_run, ingest_posting, lead_suppression,
                    posting_id, profile_data, record_presence)
from .telemetry import failure_reason, source_failure_category

RESULTS_PER_QUERY = 25
_HN_API = "https://hacker-news.firebaseio.com/v0"


def _canonical_ats_url(parts):
    host = "job-boards.greenhouse.io" if parts.hostname == "boards.greenhouse.io" else parts.hostname
    return greenhouse_embed_url(parts) or urlunsplit(("https", host, _opening_path(parts), "", ""))


def search(query: str, *, open_web=False, limit=RESULTS_PER_QUERY,
           residence=None) -> list[dict]:
    """Run a board-scoped or employer-blind Exa search."""
    payload = {"query": query, "type": "auto", "numResults": limit,
               "contents": {"highlights": True}}
    if not open_web:
        payload["includeDomains"] = PUBLIC_JOB_DOMAINS
        if residence:
            payload["userLocation"] = residence
    result = post("search", payload)
    leads = {}
    for item in result["results"][:payload["numResults"]]:
        parts = _parts(item.get("url")) if isinstance(item, dict) else None
        lead = ats_lead(item["url"]) if parts else None
        if lead:
            url = _canonical_ats_url(parts)
            source, req = lead
            key = posting_key(source["kind"], source["url"], req)
        elif open_web and parts and (url := public_url(item["url"])):
            key = url
        else:
            continue
        if key in leads:
            continue
        highlights = item.get("highlights")
        excerpt = next((value for value in highlights if isinstance(value, str) and value.strip()), "") if isinstance(highlights, list) else ""
        leads[key] = {"url": url, "title": str(item.get("title") or url)[:300], "highlight": excerpt[:650]}
    return list(leads.values())


def hacker_news(previous_ids):
    ids = _fetch_json(_HN_API + "/jobstories.json")
    if not isinstance(ids, list) or not all(type(item) is int and item > 0 for item in ids):
        raise ValueError("Invalid Hacker News jobs feed")
    fresh = [item for item in dict.fromkeys(ids) if item not in previous_ids]
    with ThreadPoolExecutor(max_workers=4) as pool:
        stories = list(pool.map(lambda item: _fetch_json(f"{_HN_API}/item/{item}.json"), fresh))
    web_employers = (first_party_employers() if os.getenv("EXA_API_KEY", "").strip()
                     and os.getenv("ROLEWATCH_MODEL", "").strip() else {})
    leads = []
    for story in stories:
        if (isinstance(story, dict) and story.get("type") == "job" and not story.get("dead")
                and not story.get("deleted") and (url := public_url(story.get("url")))
                and (ats_lead(url) or urlsplit(url).hostname.removeprefix("www.") in web_employers)):
            leads.append({"url": url, "title": str(story.get("title") or "")[:300],
                          "highlight": "", "hn_id": story["id"]})
    return ids, len(fresh), leads


def jobgether_employer_leads(offer):
    """Search for employer pages and leave title and employer matching to the agent."""
    title, company = offer["title"], offer["company"]
    hits = search(f"{title} at {company} exact employer job posting", open_web=True, limit=6)
    leads = []
    for hit in hits:
        host = urlsplit(hit["url"]).hostname or ""
        native = ats_lead(hit["url"])
        if host == "jobgether.com" or host.endswith(".jobgether.com") or (
                native and employer_brand(native[0]["name"]) == "jobgether"):
            continue
        highlight = f'Jobgether lead: {title} at {company}. Search excerpt: {hit.get("highlight", "")}'
        leads.append({**hit, "highlight": highlight[:650], "needs_offer_match": True})
    return leads


def _save_discovery(conn, run_id, receipts, receipt, leads, *, from_agent=False):
    receipts.append(receipt)
    for lead in leads:
        board, requisition = ats_lead(lead["url"]) or (None, None)
        suppressed = lead_suppression(conn, lead["url"], board["name"] if board else "")
        state = "excluded" if suppressed else "pending"
        if from_agent and not suppressed:
            native = "ats:" + posting_key(board["kind"], board["url"], requisition).casefold() if board else None
            known = conn.execute("""SELECT 1 FROM jobs j WHERE j.duplicate_of IS NULL
                AND (j.url=%s OR j.identity_keys @> ARRAY[%s]::text[] OR EXISTS (
                    SELECT FROM discovery_leads prior WHERE prior.url=%s AND prior.job_id=j.id))
                AND (j.status<>'Not applied yet' OR EXISTS (
                    SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board))
                UNION ALL SELECT 1 FROM known_jobs WHERE id=%s LIMIT 1""",
                (lead["url"], native, lead["url"],
                 posting_id({"key": native[4:]}) if native else None)).fetchone()
            if known:
                state = "known"
            elif not board or lead.get("needs_offer_match"):
                state = "candidate"
        conn.execute(
            """INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state,hn_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (run_id,url) DO UPDATE SET state='pending'
               WHERE discovery_leads.state='candidate' AND excluded.state='pending'""",
            (run_id, lead["url"], lead["title"], lead["highlight"], receipt["id"] if from_agent else receipt["name"],
             Jsonb(board) if board else None, requisition, state, lead.get("hn_id")),
        )
    conn.execute(
        """UPDATE runs SET sources=%s,
           seen=(SELECT COALESCE(sum((x->>'seen')::int),0) FROM jsonb_array_elements(%s::jsonb) x
                 WHERE x->>'id' NOT LIKE 'agent:%%' AND x->>'id' NOT LIKE 'exa:%%'
                   AND x->>'id' NOT IN ('hn:jobs','jobgether:jobs','links:manual'))+
                (SELECT count(*) FROM discovery_leads WHERE run_id=%s)
           WHERE id=%s""",
        (Jsonb(receipts), Jsonb(receipts), run_id, run_id),
    )


def enqueue_link_run(conn, urls):
    """Queue public opening links for the worker's existing verification pipeline."""
    leads = {}
    for original in urls:
        url = public_url(original)
        if not url:
            raise ValueError(f"Invalid public URL: {original}")
        if ats_lead(url):
            url = _canonical_ats_url(urlsplit(url))
        leads[url] = {"url": url, "title": url[:300], "highlight": ""}
    if not leads:
        raise ValueError("Provide at least one posting URL")
    run_id = enqueue_run(conn, "links")
    receipt = {"id": "links:manual", "name": "Posting links", "state": "ok", "seen": len(leads), "error": None}
    _save_discovery(conn, run_id, [], receipt, leads.values())
    return run_id


def verify_leads(run_id, stop_failure=None, *, urls=None, include_boards=True):
    with db() as conn:
        profile = profile_data(conn)
        pending = conn.execute(
            """SELECT * FROM discovery_leads WHERE run_id=%s AND state='pending'
                AND (%s::text[] IS NULL OR url=ANY(%s::text[]))""", (run_id, urls, urls),
        ).fetchall()
        sources = {row["url"]: row for row in conn.execute("SELECT * FROM sources")}
    by_board = defaultdict(list)
    web_leads = []
    for lead in pending:
        if lead["board"] is None:
            web_leads.append(lead)
        else:
            by_board[lead["board"]["url"]].append(lead)
    stopped = _verify_web_leads(run_id, profile, web_leads, stop_failure)
    if include_boards and by_board:
        _verify_boards(run_id, profile, sources, by_board)
    return stopped


def _verify_boards(run_id, profile, sources, by_board):
    with ThreadPoolExecutor(max_workers=4) as pool:
        for batch in batched(by_board.items(), 4):
            # Keep only one batch of full board responses in memory.
            requests = {}
            for board_url, leads in batch:
                board = sources.get(board_url) or {**leads[0]["board"], "id": digest(board_url)[:20]}
                if not board.get("watched", True):
                    with db() as conn:
                        _record_removed_board(conn, run_id, leads)
                    continue
                kwargs = {"exact_urls": [lead["url"] for lead in leads]} if board["kind"] in DETAIL_BOARDS else {}
                requests[pool.submit(copy_context().run, collect, board, **kwargs)] = (board, leads)
            for request, (board, leads) in requests.items():
                failure = None
                try:
                    postings = request.result()
                except PartialBoardRead as exc:
                    postings, failure = exc.postings, exc
                except (ValueError, OSError) as exc:
                    postings, failure = (), exc
                _record_board_results(run_id, profile, board, leads, postings, failure=failure)


def _record_removed_board(conn, run_id, leads):
    conn.execute("""UPDATE discovery_leads SET state='unverified',error='This board was removed from watched companies.'
                    WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                 (run_id, [lead["url"] for lead in leads]))


def _record_board_results(run_id, profile, board, leads, postings, *, failure):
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
        # Serialize this presence update with removal of a watched board during a read.
        watched = conn.execute("SELECT watched FROM sources WHERE id=%s FOR UPDATE", (board["id"],)).fetchone()
        if watched and not watched["watched"]:
            _record_removed_board(conn, run_id, leads)
            return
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
            count += _record_result(conn, run_id, profile, lead, posting, board["id"], "not_listed",
                                    error=error, listed_urls=listed_urls)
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


def _record_result(conn, run_id, profile, lead, posting, source_id, state, *, error=None, listed_urls=None):
    """Persist a verified lead and its presence in the same transaction."""
    job_id, queued = None, False
    if posting:
        job_id, queued, state = ingest_posting(conn, posting, profile, assessment_mode("live"), run_id,
                                               listed_urls=listed_urls)
        if job_id:
            record_presence(conn, source_id, [job_id])
        if state == "tracked":
            state = "known"
    conn.execute("""UPDATE discovery_leads SET state=%s,job_id=%s,error=%s
                    WHERE run_id=%s AND url=%s""",
                 (state, job_id, error, run_id, lead["url"]))
    return queued


def _verify_web_leads(run_id, profile, leads, stop_failure=None):
    # Commit each batch atomically so a restarted run only revisits pending leads.
    for start in range(0, len(leads), 10):
        batch = leads[start:start + 10]
        try:
            if stop_failure:
                raise ContentsError(stop_failure["error"], stop=True)
            pages = get_live_pages([lead["url"] for lead in batch])
            missing = {url for url, page in pages.items() if page is None}
            if missing:
                # An exact HTTP absence is conclusive even if the model fails on another page.
                with db() as conn:
                    for lead in batch:
                        if (url := lead["url"]) in missing:
                            presence = "web:" + digest(url)[:20]
                            record_presence(conn, presence, [], complete=True)
                            _record_result(conn, run_id, profile, lead, None, presence, "not_listed",
                                           error="The posting returned HTTP 404 or 410.")
                batch = [lead for lead in batch if lead["url"] not in missing]
                if not batch:
                    continue
            verified, closures = verify_pages({url: page for url, page in pages.items() if page is not None})
        except Exception as exc:
            stop = isinstance(exc, ContentsError) and exc.stop
            failed = leads[start:] if stop else batch
            category = stop_failure.get("category", "failed") if stop_failure else source_failure_category(failure_reason(exc))
            with db() as conn:
                conn.execute("""UPDATE discovery_leads SET state='board_unavailable',error=%s,failure_category=%s
                                WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                             (str(exc)[:200], category, run_id, [lead["url"] for lead in failed]))
            if stop:
                return str(exc)[:200]
            continue
        with db() as conn:
            queued = 0
            for lead in batch:
                url = lead["url"]
                page = pages.get(url)
                closed = url in closures
                posting = verified.get(url)
                presence = "web:" + digest(url)[:20]
                if closed:
                    record_presence(conn, presence, [], complete=True)
                state = "not_listed" if closed else "unverified"
                reason = closures[url] if closed else None
                if not closed and not posting:
                    reason = ("Page did not establish a live opening on a trusted employer host with application evidence."
                              if page else "Fresh page content was unavailable.")
                queued += _record_result(conn, run_id, profile, lead, posting, presence, state, error=reason)
            conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (queued, run_id))
