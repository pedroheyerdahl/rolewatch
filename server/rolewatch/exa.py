"""Bounded web discovery. Only exact public ATS matches enter screening."""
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
from .criteria import configured_queries, criteria_from
from .store import assessment_mode, db, digest, ingest_posting, lead_suppression, profile_data, record_presence

# Exa caps a single search at 100 results; take the most we can so discovery misses fewer open postings.
RESULTS_PER_QUERY = 100
_SEARCH_DOMAINS = [*_BOARDS, *PUBLIC_JOB_DOMAINS]
_HN_API = "https://hacker-news.firebaseio.com/v0"


class SearchError(RuntimeError):
    def __init__(self, message: str, *, stop=False):
        super().__init__(message)
        self.stop = stop


def search(query: str, since: str | None = None) -> tuple[list[dict], float | None]:
    """Search the posting hosts we can verify, for pages published since the last search."""
    key = os.getenv("EXA_API_KEY", "").strip()
    if not key:
        raise SearchError("Set EXA_API_KEY in .env and recreate the worker.", stop=True)
    payload = {"query": query, "type": "auto", "numResults": RESULTS_PER_QUERY, "userLocation": "BR",
               "includeDomains": _SEARCH_DOMAINS, "contents": {"highlights": True}}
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
    for item in result["results"][:RESULTS_PER_QUERY]:
        parts = _parts(item.get("url")) if isinstance(item, dict) else None
        lead = ats_lead(item["url"]) if parts else None
        if not lead:
            continue
        # One URL per opening: drop tracking parameters and the apply suffix.
        host = "job-boards.greenhouse.io" if parts.hostname == "boards.greenhouse.io" else parts.hostname
        url = urlunsplit(("https", host, _opening_path(parts), "", ""))
        highlights = item.get("highlights")
        excerpt = next((value for value in highlights if isinstance(value, str) and value.strip()), "") if isinstance(highlights, list) else ""
        source, req = lead
        key = posting_key(source["kind"], source["url"], req)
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
            board, requisition = ats_lead(lead["url"])
            suppressed = lead_suppression(conn, lead["url"], board["name"])
            conn.execute(
                """INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state,hn_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (run_id, lead["url"], lead["title"], lead["highlight"], receipt["name"],
                 Jsonb(board), requisition, "excluded" if suppressed else "pending", lead.get("hn_id")),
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
            plan = configured_queries(profile_data(conn))
            conn.execute("UPDATE runs SET search_plan=%s WHERE id=%s", (Jsonb(plan), run["id"]))
    if use_exa and not any(receipt.get("stop") for receipt in receipts):
        for label, query, *_ in plan:
            query_id = "exa:" + label
            if query_id in finished:
                continue
            if "Remote from " not in query:
                with db() as conn:
                    country = criteria_from(profile_data(conn))["residence"]
                query += ". Remote from " + _COUNTRIES["names"][country] + " or worldwide."
            receipt = {"id": query_id, "name": label, "query": query, "domains": _SEARCH_DOMAINS,
                       "state": "ok", "seen": 0, "error": None}
            with db() as conn:
                # Repeat searches return the same pages, so ask only for what was published since this
                # query last succeeded. A changed query or host scope has no cutoff.
                # shortcut: two days of overlap cover Exa's indexing delay, widen if new postings are missed.
                since = conn.execute(
                    """SELECT to_char(max(r.created_at) - interval '2 days', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS at
                       FROM runs r, jsonb_array_elements(r.sources) x
                       WHERE r.id<>%s AND x->>'query'=%s AND x->'domains'=%s AND x->>'state'='ok'""",
                    (run["id"], query, Jsonb(_SEARCH_DOMAINS)),
                ).fetchone()["at"]
            try:
                leads, cost = search(query, since)
                receipt.update(seen=len(leads), cost_usd=cost)
            except SearchError as exc:
                receipt.update(state="error", error=str(exc), stop=exc.stop)
                leads = []
            _save_discovery(run["id"], receipts, receipt, leads)
            if receipt.get("stop"):
                break

    with db() as conn:
        profile = profile_data(conn)
        pending = conn.execute(
            "SELECT * FROM discovery_leads WHERE run_id=%s AND state='pending'", (run["id"],),
        ).fetchall()
        sources = {row["url"]: row for row in conn.execute("SELECT * FROM sources")}
    by_board = defaultdict(list)
    for lead in pending:
        by_board[lead["board"]["url"]].append(lead)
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
