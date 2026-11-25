"""Discover openings across the web and verify each against its posting before screening."""
import json
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError
from urllib.parse import urlunsplit
from urllib.request import Request

from psycopg.types.json import Jsonb

from .collector import (DETAIL_BOARDS, OPENER, PUBLIC_JOB_DOMAINS, _BOARDS, _fetch_json, _opening_path,
                        _parts, _COUNTRIES, ats_lead, collect, posting_key)
from .criteria import configured_queries, criteria_from, open_web_queries
from .exa_contents import ContentsError, get_live_pages
from .web_postings import page_closed, public_url, verify_page
from .store import assessment_mode, db, digest, ingest_posting, lead_suppression, profile_data, record_presence

# Exa caps a single search at 100 results; take the most we can so discovery misses fewer open postings.
RESULTS_PER_QUERY = 100
WEB_RESULTS_PER_QUERY = 25
_SEARCH_DOMAINS = [*_BOARDS, *PUBLIC_JOB_DOMAINS]
_HN_API = "https://hacker-news.firebaseio.com/v0"


class SearchError(RuntimeError):
    def __init__(self, message: str, *, stop=False):
        super().__init__(message)
        self.stop = stop


def search(query: str, since: str | None = None, *, open_web=False) -> tuple[list[dict], float | None]:
    """Run a board-scoped or employer-blind Exa search."""
    key = os.getenv("EXA_API_KEY", "").strip()
    if not key:
        raise SearchError("Set EXA_API_KEY in .env and recreate the worker.", stop=True)
    payload = {"query": query, "type": "auto", "numResults": WEB_RESULTS_PER_QUERY if open_web else RESULTS_PER_QUERY,
               "contents": {"highlights": True}}
    if not open_web:
        payload.update(includeDomains=_SEARCH_DOMAINS, userLocation="BR")
    if since:
        payload["startPublishedDate"] = since
    request = Request(
        "https://api.exa.ai/search",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "x-api-key": key},
        method="POST",
    )
    try:
        with OPENER.open(request, timeout=25) as response:
            body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise SearchError("Exa response exceeded the size limit.")
        result = json.loads(body)
    except HTTPError as error:
        raise SearchError(f"Exa returned HTTP {error.code}. Check the key, credits, or rate limit.",
                          stop=error.code in (401, 402, 403, 429)) from None
    except (URLError, OSError, ValueError):
        raise SearchError("Exa did not return a readable search response.") from None
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        raise SearchError("Exa did not return a result list.")
    leads = {}
    for item in result["results"][:payload["numResults"]]:
        parts = _parts(item.get("url")) if isinstance(item, dict) else None
        lead = ats_lead(item["url"]) if parts else None
        if lead:
            host = "job-boards.greenhouse.io" if parts.hostname == "boards.greenhouse.io" else parts.hostname
            url = urlunsplit(("https", host, _opening_path(parts), "", ""))
            source, req = lead
            key = posting_key(source["kind"], source["url"], req)
        elif open_web and parts and (url := public_url(item["url"])):
            key = url
        else:
            continue
        highlights = item.get("highlights")
        excerpt = next((value for value in highlights if isinstance(value, str) and value.strip()), "") if isinstance(highlights, list) else ""
        leads.setdefault(key, {"url": url, "title": str(item.get("title") or url)[:300],
                               "highlight": excerpt[:650]})
    cost = result.get("costDollars")
    total = cost.get("total") if isinstance(cost, dict) else None
    return list(leads.values()), total if isinstance(total, (float, int)) else None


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


def _save_discovery(run_id, receipts, receipt, leads):
    receipts.append(receipt)
    with db() as conn:
        for lead in leads:
            board, requisition = ats_lead(lead["url"]) or (None, None)
            suppressed = lead_suppression(conn, lead["url"], board["name"] if board else "")
            conn.execute(
                """INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state,hn_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (run_id, lead["url"], lead["title"], lead["highlight"], receipt["name"],
                 Jsonb(board) if board else None, requisition, "excluded" if suppressed else "pending", lead.get("hn_id")),
            )
        conn.execute(
            """UPDATE runs SET sources=%s,
               seen=(SELECT COALESCE(sum((x->>'seen')::int),0) FROM jsonb_array_elements(%s::jsonb) x
                     WHERE x->>'id' NOT LIKE 'exa:%%' AND x->>'id'<>'hn:jobs')+
                    (SELECT count(*) FROM discovery_leads WHERE run_id=%s)
               WHERE id=%s""",
            (Jsonb(receipts), Jsonb(receipts), run_id, run_id),
        )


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
        _save_discovery(run["id"], receipts, receipt, leads)
    plan = run.get("search_plan")
    use_exa = bool(os.getenv("EXA_API_KEY", "").strip())
    if plan is None and use_exa:
        with db() as conn:
            profile = profile_data(conn)
            plan = configured_queries(profile) + [(label, query, "web") for label, query in open_web_queries(profile)]
            conn.execute("UPDATE runs SET search_plan=%s WHERE id=%s", (Jsonb(plan), run["id"]))
    if use_exa and not any(receipt.get("stop") for receipt in receipts):
        for label, query, *scope in plan:
            open_web = scope == ["web"]
            query_id = "exa:" + label
            if query_id in finished:
                continue
            if not open_web and "Remote from " not in query:
                with db() as conn:
                    country = criteria_from(profile_data(conn))["residence"]
                query += ". Remote from " + _COUNTRIES["names"][country] + " or worldwide."
            receipt = {"id": query_id, "name": label, "query": query, "domains": [] if open_web else _SEARCH_DOMAINS,
                       "state": "ok", "seen": 0, "error": None}
            since = None
            if not open_web:
                # Repeat searches return the same pages, so ask only for what was published since this
                # query last succeeded. A changed query or host scope has no cutoff.
                # shortcut: two days of overlap cover Exa's indexing delay, widen if new postings are missed.
                with db() as conn:
                    since = conn.execute(
                        """SELECT to_char(max(r.created_at) - interval '2 days', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS at
                           FROM runs r, jsonb_array_elements(r.sources) x
                           WHERE r.id<>%s AND x->>'query'=%s AND x->'domains'=%s AND x->>'state'='ok'""",
                        (run["id"], query, Jsonb(_SEARCH_DOMAINS)),
                    ).fetchone()["at"]
            try:
                # Employer pages often have no publication timestamp. Verify freshness on the page.
                leads, cost = search(query, open_web=True) if open_web else search(query, since)
                receipt.update(seen=len(leads), cost_usd=cost)
            except SearchError as exc:
                receipt.update(state="error", error=str(exc), stop=exc.stop)
                leads = []
            _save_discovery(run["id"], receipts, receipt, leads)
            if receipt.get("stop"):
                break

    with db() as conn:
        profile = profile_data(conn)
        if use_exa and any(tuple(entry[2:]) == ("web",) for entry in (plan or [])):
            # Recheck previously verified pages even when their search rank drops.
            # A failed crawl never closes a job; only an explicit closed posting does.
            rechecks = conn.execute("""INSERT INTO discovery_leads(run_id,url,title,highlight,query,state)
                            SELECT %s, prior.url, j.title, '', 'Open web recheck', 'pending'
                            FROM (SELECT l.url, l.job_id FROM discovery_leads l
                                  WHERE l.board IS NULL AND l.job_id IS NOT NULL GROUP BY l.url,l.job_id) prior
                            JOIN jobs j ON j.id=prior.job_id
                            WHERE j.status='Not applied yet' AND j.duplicate_of IS NULL AND EXISTS
                                (SELECT FROM job_sources s WHERE s.job_id=j.id AND s.source_id LIKE 'web:%%' AND s.on_board)
                              AND NOT EXISTS (SELECT FROM discovery_leads l JOIN runs r ON r.id=l.run_id
                                  WHERE l.url=prior.url AND r.created_at>now()-interval '7 days')
                              AND NOT EXISTS (SELECT FROM discovery_leads l WHERE l.run_id=%s AND l.query='Open web recheck')
                            ORDER BY prior.url LIMIT 10 ON CONFLICT DO NOTHING""", (run["id"], run["id"])).rowcount
            if rechecks:
                conn.execute("UPDATE runs SET seen=seen+%s WHERE id=%s", (rechecks, run["id"]))
        pending = conn.execute(
            "SELECT * FROM discovery_leads WHERE run_id=%s AND state='pending'", (run["id"],),
        ).fetchall()
        sources = {row["url"]: row for row in conn.execute("SELECT * FROM sources")}
    by_board = defaultdict(list)
    web_leads = []
    for lead in pending:
        if lead["board"] is None:
            web_leads.append(lead)
        else:
            by_board[lead["board"]["url"]].append(lead)
    _verify_web_leads(run["id"], profile, web_leads)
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
                    (str(exc)[:200], run["id"], board_url),
                )
            continue
        posted = {}
        for posting in postings:
            # Use both the documented raw requisition ID and its public ATS URL.
            raw_id = posting["raw"].get("id") or posting["raw"].get("shortcode")
            if raw_id is not None:
                posted[str(raw_id).lower()] = posting
            public = ats_lead(posting["url"])
            if public and public[0]["url"] == board_url:
                posted[public[1]] = posting
        with db() as conn:
            count = 0
            for lead in leads:
                posting = posted.get(lead["requisition"])
                job_id = None
                if posting:
                    job_id, queued, state = ingest_posting(conn, posting, profile, assessment_mode("live"), run["id"])
                    count += queued
                    if job_id:
                        record_presence(conn, board["id"], [job_id])
                    if state == "tracked":
                        state = "known"
                else:
                    state = "not_listed"
                conn.execute(
                    """UPDATE discovery_leads SET state=%s,job_id=%s WHERE run_id=%s AND url=%s""",
                    (state, job_id, run["id"], lead["url"]),
                )
            conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (count, run["id"]))


def _verify_web_leads(run_id, profile, leads):
    # Commit each batch atomically so a restarted run only revisits pending leads.
    for start in range(0, len(leads), 10):
        batch = leads[start:start + 10]
        try:
            pages = get_live_pages([lead["url"] for lead in batch])
        except ContentsError as exc:
            with db() as conn:
                conn.execute("""UPDATE discovery_leads SET state='board_unavailable', error=%s
                                WHERE run_id=%s AND url=ANY(%s) AND state='pending'""",
                             (str(exc)[:200], run_id, [lead["url"] for lead in batch]))
            continue
        with db() as conn:
            queued = 0
            for lead in batch:
                url = lead["url"]
                page = pages.get(url)
                closed = bool(page and page_closed(page[0]))
                posting = verify_page(url, *page) if page and not closed else None
                presence = "web:" + digest(url)[:20]
                job_id = None
                state = "unverified"
                if closed:
                    state = "not_listed"
                    record_presence(conn, presence, [], complete=True)
                elif posting:
                    job_id, added, state = ingest_posting(conn, posting, profile, assessment_mode("live"), run_id)
                    queued += added
                    if job_id:
                        record_presence(conn, presence, [job_id])
                    if state == "tracked":
                        state = "known"
                reason = None
                if state == "unverified":
                    reason = ("Page did not establish a specific employer opening with application evidence."
                              if page else "Fresh page content was unavailable.")
                conn.execute("""UPDATE discovery_leads SET state=%s, job_id=%s, error=%s
                                WHERE run_id=%s AND url=%s""", (state, job_id, reason, run_id, url))
            conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (queued, run_id))
