"""Discover openings across the web and verify each against its posting before screening."""
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from urllib.parse import urlsplit, urlunsplit

from psycopg.types.json import Jsonb

from . import jobgether
from .collector import (DETAIL_BOARDS, PUBLIC_JOB_DOMAINS, _BOARDS, _fetch_json, _opening_path,
                        _parts, ats_lead, collect, greenhouse_embed_url, posting_key)
from .criteria import criteria_from
from .exa_client import ContentsError, ExaError as SearchError, get_live_pages, post
from .web_postings import domain_matches_employer, page_closed, public_url, verify_pages
from .store import (assessment_mode, db, digest, enqueue_run, ingest_posting, lead_suppression,
                    posting_id, profile_data, record_presence)

RESULTS_PER_QUERY = 25
JOBGETHER_LOOKUPS = 24
_SEARCH_DOMAINS = [*_BOARDS, *PUBLIC_JOB_DOMAINS]
_HN_API = "https://hacker-news.firebaseio.com/v0"


def _canonical_ats_url(parts):
    host = "job-boards.greenhouse.io" if parts.hostname == "boards.greenhouse.io" else parts.hostname
    return greenhouse_embed_url(parts) or urlunsplit(("https", host, _opening_path(parts), "", ""))


def search(query: str, *, open_web=False, limit=RESULTS_PER_QUERY) -> tuple[list[dict], float | None, dict]:
    """Run a board-scoped or employer-blind Exa search."""
    payload = {"query": query, "type": "auto", "numResults": limit,
               "contents": {"highlights": True}}
    if not open_web:
        payload.update(includeDomains=_SEARCH_DOMAINS, userLocation="BR")
    result = post("search", payload)
    leads = {}
    rejected = duplicates = 0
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
            rejected += 1
            continue
        if key in leads:
            duplicates += 1
            continue
        highlights = item.get("highlights")
        excerpt = next((value for value in highlights if isinstance(value, str) and value.strip()), "") if isinstance(highlights, list) else ""
        leads[key] = {"url": url, "title": str(item.get("title") or url)[:300], "highlight": excerpt[:650]}
    cost = result.get("costDollars")
    total = cost.get("total") if isinstance(cost, dict) else None
    counts = {"raw_results": len(result["results"]), "rejected_results": rejected, "duplicate_results": duplicates}
    return list(leads.values()), total if isinstance(total, (float, int)) else None, counts


def hacker_news(previous_ids):
    ids = _fetch_json(_HN_API + "/jobstories.json")
    if not isinstance(ids, list) or not all(type(item) is int and item > 0 for item in ids):
        raise ValueError("Invalid Hacker News jobs feed")
    fresh = [item for item in dict.fromkeys(ids) if item not in previous_ids]
    with ThreadPoolExecutor(max_workers=4) as pool:
        stories = list(pool.map(lambda item: _fetch_json(f"{_HN_API}/item/{item}.json"), fresh))
    leads = []
    for story in stories:
        if (isinstance(story, dict) and story.get("type") == "job" and not story.get("dead")
                and not story.get("deleted") and ats_lead(story.get("url"))):
            leads.append({"url": story["url"], "title": str(story.get("title") or "")[:300],
                          "highlight": "", "hn_id": story["id"]})
    return ids, len(fresh), leads


def _jobgether_employer_link(offer, leads):
    for lead in leads:
        url = lead["url"]
        if not jobgether.contains_phrase(lead["title"], offer["title"]):
            continue
        native = ats_lead(url)
        if native:
            board, _ = native
            if board["name"].casefold() == "jobgether":
                continue
            same_brand = (jobgether.words(board["name"]).replace(" ", "")
                          == jobgether.words(offer["company"]).replace(" ", ""))
            if same_brand or jobgether.contains_phrase(lead["title"], offer["company"]):
                return lead
        elif domain_matches_employer(url, offer["company"]) and jobgether.words(offer["company"]) != "jobgether":
            return lead
    return None


def _jobgether_discovery(run_id, receipts):
    with db() as conn:
        brief = criteria_from(profile_data(conn))
    offers, errors = jobgether.candidates(brief)
    receipt = {"id": "jobgether:jobs", "name": "Jobgether", "state": "ok",
               "seen": len(offers), "inspected": 0, "linked": 0, "cost_usd": 0, "error": None}
    leads = {}
    deadline = monotonic() + 75
    for offer in offers[:JOBGETHER_LOOKUPS]:
        if monotonic() >= deadline:
            break
        receipt["inspected"] += 1
        try:
            hits, cost, _ = search(f'{offer["title"]} at {offer["company"]} exact employer job posting',
                                   open_web=True, limit=6)
        except SearchError as error:
            errors.append(str(error))
            if error.stop:
                receipt["stop"] = True
                break
            continue
        receipt["cost_usd"] += cost or 0
        if lead := _jobgether_employer_link(offer, hits):
            leads.setdefault(lead["url"], lead)
    receipt["linked"] = len(leads)
    if errors:
        receipt.update(state="error", error="; ".join(dict.fromkeys(errors))[:250])
    with db() as conn:
        _save_discovery(conn, run_id, receipts, receipt, leads.values())


def _save_discovery(conn, run_id, receipts, receipt, leads, *, candidates=False):
    receipts.append(receipt)
    for lead in leads:
        board, requisition = ats_lead(lead["url"]) or (None, None)
        suppressed = lead_suppression(conn, lead["url"], board["name"] if board else "")
        state = "excluded" if suppressed else "pending"
        if candidates and not suppressed:
            native = "ats:" + posting_key(board["kind"], board["url"], requisition).casefold() if board else None
            known = conn.execute("""SELECT 1 FROM jobs j WHERE j.duplicate_of IS NULL
                AND (j.url=%s OR j.identity_keys @> ARRAY[%s]::text[] OR EXISTS (
                    SELECT FROM discovery_leads prior WHERE prior.url=%s AND prior.job_id=j.id))
                AND (j.status<>'Not applied yet' OR EXISTS (
                    SELECT FROM job_sources s WHERE s.job_id=j.id AND s.on_board))
                UNION ALL SELECT 1 FROM known_jobs WHERE id=%s LIMIT 1""",
                (lead["url"], native, lead["url"],
                 posting_id({"key": native[4:]}) if native else None)).fetchone()
            state = "known" if known else "candidate"
        conn.execute(
            """INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state,hn_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (run_id, lead["url"], lead["title"], lead["highlight"], receipt["id"] if candidates else receipt["name"],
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


def discovery_run(run):
    """Collect public leads, then verify them against the exact employer requisition."""
    receipts = list(run["sources"])
    finished = {receipt["id"] for receipt in receipts}
    if "hn:jobs" not in finished:
        receipt = {"id": "hn:jobs", "name": "Hacker News Jobs", "state": "ok", "seen": 0, "error": None}
        with db() as conn:
            previous = conn.execute(
                """SELECT r.id, x->'items' AS items FROM runs r, jsonb_array_elements(r.sources) x
                   WHERE r.id<>%s AND x->>'id'='hn:jobs' AND x->>'state'='ok'
                   ORDER BY r.created_at DESC LIMIT 1""", (run["id"],),
            ).fetchone()
            # Re-check stories whose employer board failed last time, not just brand-new posts.
            unresolved = {row["hn_id"] for row in conn.execute(
                """SELECT hn_id FROM discovery_leads WHERE run_id=%s AND hn_id IS NOT NULL
                   AND state IN ('board_unavailable','pending')""", (previous["id"],),
            )} if previous else set()
        try:
            seen_ids = set(previous["items"]) - unresolved if previous else set()
            items, checked, leads = hacker_news(seen_ids)
            receipt.update(items=items, seen=checked, linked=len(leads))
        except (ValueError, OSError) as exc:
            receipt.update(state="error", error=str(exc)[:250])
            leads = []
        with db() as conn:
            _save_discovery(conn, run["id"], receipts, receipt, leads)
    use_exa = bool(os.getenv("EXA_API_KEY", "").strip())
    if use_exa and "jobgether:jobs" not in finished:
        _jobgether_discovery(run["id"], receipts)
    with db() as conn:
        if use_exa:
            # Recheck previously verified pages even when their search rank drops.
            # A failed crawl never closes a job; only an explicit closed posting does.
            rechecks = conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,state)
                            SELECT %s, l.url, max(j.title), '', 'Open web recheck', 'pending'
                            FROM discovery_leads l
                            JOIN runs attempt ON attempt.id=l.run_id
                            LEFT JOIN jobs j ON l.board IS NULL AND j.id=l.job_id
                              AND j.status='Not applied yet' AND j.duplicate_of IS NULL AND EXISTS
                                (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.source_id LIKE 'web:%%' AND s.on_board)
                            WHERE l.state IN ('verified','not_listed','unverified','board_unavailable')
                            AND NOT EXISTS (SELECT FROM discovery_leads current
                                WHERE current.run_id=%s AND current.query='Open web recheck')
                            GROUP BY l.url
                            HAVING count(j.id)>0 AND max(attempt.created_at)<=now()-interval '7 days'
                            ORDER BY max(attempt.created_at), l.url LIMIT 10
                            ON CONFLICT DO NOTHING""", (run["id"], run["id"])).rowcount
            if rechecks:
                conn.execute("UPDATE runs SET seen=seen+%s WHERE id=%s", (rechecks, run["id"]))
    # Resume interrupted inspections and process independent source refreshes.
    stop_error = next((r["error"] for r in receipts if r.get("stop")), None)
    stopped = verify_leads(run["id"], stop_error)
    if use_exa and not stopped:
        from .discovery import run_search_agent

        run_search_agent(run["id"], receipts)


def verify_leads(run_id, stop_error=None, *, urls=None):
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
    stopped = _verify_web_leads(run_id, profile, web_leads, stop_error)
    for board_url, leads in by_board.items():
        board = sources.get(board_url) or {**leads[0]["board"], "id": digest(board_url)[:20]}
        try:
            postings = (collect(board, exact_urls=[lead["url"] for lead in leads])
                        if board["kind"] in DETAIL_BOARDS else collect(board))
        except (ValueError, OSError) as exc:
            with db() as conn:
                conn.execute(
                    """UPDATE discovery_leads SET state='board_unavailable',error=%s
                       WHERE run_id=%s AND board->>'url'=%s AND state='pending'""",
                    (str(exc)[:200], run_id, board_url),
                )
            continue
        posted = {}
        # A verified copy supplies working links when the original is missing from this fetch.
        listed_urls = {posting["url"] for posting in postings}
        for posting in postings:
            # Use both the documented raw requisition ID and its public ATS URL.
            raw_id = posting["raw"].get("id") or posting["raw"].get("shortcode")
            if raw_id is not None:
                posted[str(raw_id).lower()] = posting
            public = ats_lead(posting["url"])
            if public and public[0]["url"] == board_url:
                posted[public[1]] = posting
        with db() as conn:
            missing = {lead["requisition"] for lead in leads} - posted.keys()
            if missing:
                _record_board_absences(conn, board, missing)
            count = 0
            for lead in leads:
                requisition = lead["requisition"]
                posting = posted.get(requisition)
                error = None
                if posting is None:
                    error = "The opening was not listed on the employer board."
                count += _record_result(conn, run_id, profile, lead, posting, board["id"], "not_listed",
                                        error=error, listed_urls=listed_urls)
            conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (count, run_id))

    return stopped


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


def _verify_web_leads(run_id, profile, leads, stop_error=None):
    # Commit each batch atomically so a restarted run only revisits pending leads.
    for start in range(0, len(leads), 10):
        batch = leads[start:start + 10]
        try:
            if stop_error:
                raise ContentsError(stop_error, stop=True)
            pages = get_live_pages([lead["url"] for lead in batch])
            verified = verify_pages({url: page for url, page in pages.items() if not page_closed(page[0])})
        except Exception as exc:
            stop = isinstance(exc, ContentsError) and exc.stop
            failed = leads[start:] if stop else batch
            with db() as conn:
                conn.execute("""UPDATE discovery_leads SET state='board_unavailable', error=%s
                                WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                             (str(exc)[:200], run_id, [lead["url"] for lead in failed]))
            if stop:
                return str(exc)[:200]
            continue
        with db() as conn:
            queued = 0
            for lead in batch:
                url = lead["url"]
                page = pages.get(url)
                closed = bool(page and page_closed(page[0]))
                posting = verified.get(url)
                presence = "web:" + digest(url)[:20]
                if closed:
                    record_presence(conn, presence, [], complete=True)
                state = "not_listed" if closed else "unverified"
                reason = "The employer page says the opening is closed." if closed else None
                if not closed and not posting:
                    reason = ("Page did not establish a specific employer opening with application evidence."
                              if page else "Fresh page content was unavailable.")
                queued += _record_result(conn, run_id, profile, lead, posting, presence, state, error=reason)
            conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (queued, run_id))
