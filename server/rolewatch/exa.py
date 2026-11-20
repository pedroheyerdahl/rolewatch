"""Bounded web discovery. Only exact public ATS matches enter screening."""
import json
import os
import re
from collections import defaultdict
from urllib.error import HTTPError, URLError
from urllib.parse import urlunsplit
from urllib.request import Request

from psycopg.types.json import Jsonb

from .collector import OPENER, collect, https_parts, validate_source
from .criteria import configured_queries
from .store import (assessment_mode, db, digest, employer_suppression, lead_suppression,
                    posting_id, profile_data, record_presence, version_posting, watch_board)

SCOPE = ". Active employer job postings for remote work from Brazil, Latin America or worldwide."
RESULTS_PER_QUERY = 20
# Public posting hosts: kind, board API endpoint, path of one opening.
_OPENING = r"/([^/]+)/([a-zA-Z0-9_-]+)"
_BOARDS = {
    "jobs.ashbyhq.com": ("ashby", "https://api.ashbyhq.com/posting-api/job-board/{}", _OPENING),
    "jobs.lever.co": ("lever", "https://api.lever.co/v0/postings/{}", _OPENING),
    "jobs.eu.lever.co": ("lever", "https://api.eu.lever.co/v0/postings/{}", _OPENING),
    "job-boards.greenhouse.io": ("greenhouse", "https://boards-api.greenhouse.io/v1/boards/{}/jobs", r"/([^/]+)/jobs/(\d+)"),
    "apply.workable.com": ("workable", "https://apply.workable.com/api/v1/widget/accounts/{}", r"/([^/]+)/j/([A-Za-z0-9]+)"),
}
_BOARDS["boards.greenhouse.io"] = _BOARDS["job-boards.greenhouse.io"]


class SearchError(RuntimeError):
    def __init__(self, message: str, *, stop=False):
        super().__init__(message)
        self.stop = stop


def _parts(url):
    if not isinstance(url, str) or len(url) > 2048 or re.search(r"\s|[\\\x00-\x1f]", url):
        return None
    try:
        parts = https_parts(url)
    except ValueError:
        return None
    return parts if parts.netloc.lower() == parts.hostname and "." in parts.hostname else None


def _opening_path(parts):
    return re.sub(r"/(?:apply|application)$", "", parts.path.rstrip("/"))


def ats_lead(url: str):
    """Derive a board and exact requisition from a supported public job URL."""
    parts = _parts(url)
    if not parts or parts.hostname not in _BOARDS:
        return None
    kind, endpoint, pattern = _BOARDS[parts.hostname]
    match = re.fullmatch(pattern, _opening_path(parts))
    if not match:
        return None
    slug, requisition = match.groups()
    try:
        board_url = validate_source(kind, endpoint.format(slug))
    except ValueError:
        return None
    return {"name": slug, "kind": kind, "url": board_url}, requisition.lower()


def watch(conn, url: str):
    """Watch the board behind a public job URL, if it is one we can collect."""
    lead = ats_lead(url)
    if lead:
        watch_board(conn, **lead[0])


def search(query: str, since: str | None = None) -> tuple[list[dict], float | None]:
    """Search the posting hosts we can verify, for pages published since the last search."""
    key = os.getenv("EXA_API_KEY", "").strip()
    if not key:
        raise SearchError("Set EXA_API_KEY in .env and recreate the worker.", stop=True)
    payload = {"query": query, "type": "auto", "numResults": RESULTS_PER_QUERY, "userLocation": "BR",
               "includeDomains": list(_BOARDS), "contents": {"highlights": True}}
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
        if not parts or not ats_lead(item["url"]):
            continue
        # One URL per opening: drop tracking parameters and the apply suffix.
        host = "job-boards.greenhouse.io" if parts.hostname == "boards.greenhouse.io" else parts.hostname
        url = urlunsplit(("https", host, _opening_path(parts), "", ""))
        highlights = item.get("highlights")
        excerpt = next((value for value in highlights if isinstance(value, str) and value.strip()), "") if isinstance(highlights, list) else ""
        leads.setdefault(url, {"url": url, "title": str(item.get("title") or url)[:300],
                               "highlight": excerpt[:650]})
    cost = result.get("costDollars")
    total = cost.get("total") if isinstance(cost, dict) else None
    return list(leads.values()), total if isinstance(total, (float, int)) else None


def discovery_run(run):
    """Search the web for the criteria, then verify each ATS lead against its employer board."""
    if not os.getenv("EXA_API_KEY", "").strip():
        return
    receipts = list(run["sources"])
    finished = {receipt["id"] for receipt in receipts}
    plan = run.get("search_plan")
    if plan is None:
        with db() as conn:
            plan = configured_queries(profile_data(conn))
            conn.execute("UPDATE runs SET search_plan=%s WHERE id=%s", (Jsonb(plan), run["id"]))
    if not any(receipt.get("stop") for receipt in receipts):
        for label, query, *_ in plan:
            query_id = "exa:" + label
            if query_id in finished:
                continue
            receipt = {"id": query_id, "name": label, "query": query, "state": "ok", "seen": 0, "error": None}
            with db() as conn:
                # Repeat searches return the same pages, so ask only for what was published since this
                # query last succeeded. A new or changed query has no cutoff.
                # shortcut: two days of overlap cover Exa's indexing delay, widen if new postings are missed.
                since = conn.execute(
                    """SELECT to_char(max(r.created_at) - interval '2 days', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS at
                       FROM runs r, jsonb_array_elements(r.sources) x
                       WHERE r.id<>%s AND x->>'query'=%s AND x->>'state'='ok'""", (run["id"], query),
                ).fetchone()["at"]
            try:
                leads, cost = search(query + SCOPE, since)
                receipt.update(seen=len(leads), cost_usd=cost)
            except SearchError as exc:
                receipt.update(state="error", error=str(exc), stop=exc.stop)
                leads = []
            receipts.append(receipt)
            with db() as conn:
                for lead in leads:
                    board, requisition = ats_lead(lead["url"])
                    suppressed = lead_suppression(conn, lead["url"], board["name"])
                    conn.execute(
                        """INSERT INTO discovery_leads(run_id,url,title,highlight,query,board,requisition,state)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                        (run["id"], lead["url"], lead["title"], lead["highlight"], label,
                         Jsonb(board), requisition, "excluded" if suppressed else "pending"),
                    )
                conn.execute(
                    """UPDATE runs SET sources=%s,
                       seen=(SELECT COALESCE(sum((x->>'seen')::int),0) FROM jsonb_array_elements(%s::jsonb) x
                             WHERE x->>'id' NOT LIKE 'exa:%%')+
                            (SELECT count(*) FROM discovery_leads WHERE run_id=%s)
                       WHERE id=%s""",
                    (Jsonb(receipts), Jsonb(receipts), run["id"], run["id"]),
                )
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
            postings = collect(board)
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
                    suppression = employer_suppression(conn, posting)
                    if suppression in ("known", "excluded"):
                        state = suppression
                    else:
                        job_id = posting_id(posting)
                        count += version_posting(conn, posting, profile, assessment_mode("live"), run["id"])
                        record_presence(conn, board["id"], [job_id])
                        state = "known" if suppression == "tracked" else "verified"
                else:
                    state = "not_listed"
                conn.execute(
                    """UPDATE discovery_leads SET state=%s,job_id=%s WHERE run_id=%s AND url=%s""",
                    (state, job_id, run["id"], lead["url"]),
                )
            conn.execute("UPDATE runs SET new_versions=new_versions+%s WHERE id=%s", (count, run["id"]))
